"""Evidence and live signal gates for the versioned BTC perpetual five-minute study."""
import hashlib
import json
import math
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from . import dual_strategy
from .dual_strategy import signal_candidates
from .strategy import FEE, INITIAL, SLIPPAGE

TARGET = 90.0
MIN_TRADES = 30
MAX_DRAWDOWN = 15.0
DIRECTIONS = ("long", "short")
SCOPE = ("BTC", "okx", "perp", "5m")
STUDY = "dual90-2026-10-11"
REPORT_URL = f"/reports/{STUDY}.md"
EVIDENCE = Path(__file__).with_name("reports") / (STUDY + ".json")
Z = 1.6448536269514722  # Standard normal quantile for a one-sided 95% bound.


def summarize(metrics):
    n, w = metrics["trades"], metrics["wins"]
    rate = lower = None
    if n:
        phat = w / n
        rate = 100 * phat
        lower = 100 * max(0, (phat + Z**2/(2*n) - Z*math.sqrt(phat*(1-phat)/n + Z**2/(4*n*n))) / (1 + Z**2/n))
    return dict(metrics, winRate=rate, lower95=lower)


def passed(m):
    return (m["trades"] >= MIN_TRADES and m["winRate"] >= TARGET and m["lower95"] >= TARGET
            and m["netPnl"] > 0 and m["grossProfit"] > m["grossLoss"] and m["maxDrawdownPct"] <= MAX_DRAWDOWN)


def rule_fingerprint():
    source = Path(dual_strategy.__file__).read_bytes() + Path(__file__).read_bytes()
    return hashlib.sha256(source + repr((FEE, SLIPPAGE, INITIAL)).encode()).hexdigest()


def accepts(event, policy):
    if policy["kind"] == "score":
        return event["score"] >= policy["threshold"]
    model = policy["model"]
    score = model["intercept"] + sum(w * (v - mu) / scale for w, v, mu, scale in
                                      zip(model["coef"], event["features"], model["mean"], model["scale"]))
    # Compare on the log-odds scale to avoid overflow for out-of-range features.
    threshold = policy["threshold"]
    return score >= math.log(threshold / (1-threshold))


@lru_cache(maxsize=1)
def evidence():
    try:
        study = json.loads(EVIDENCE.read_text(encoding="utf-8"))
        if (study["study"] != STUDY or study["scope"] != list(SCOPE)
                or study["asOf"] != "2026-10-11" or study["ruleHash"] != rule_fingerprint()):
            return None
        for side in DIRECTIONS:
            row = study["directions"][side]
            for stage in ("selection", "calibration", "validation", "portfolioSide"):
                m = row[stage]
                if (not isinstance(m["trades"], int) or not isinstance(m["wins"], int)
                        or not 0 <= m["wins"] <= m["trades"]):
                    return None
                row[stage] = summarize(m)
            policy = row["policy"]
            if policy["kind"] == "logistic":
                model = policy["model"]
                if (not 0 < policy["threshold"] < 1 or not math.isfinite(model["intercept"])
                        or any(len(model[k]) != 6 or not all(map(math.isfinite, model[k]))
                               for k in ("mean", "scale", "coef")) or min(model["scale"]) <= 0):
                    return None
            elif policy["kind"] != "score" or policy["threshold"] not in (0, 1, 2, 3):
                return None
            _eligible(row, study)
            if not isinstance(row["reason"], str):
                return None
        return study
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _eligible(row, study):
    return (all(passed(row[k]) for k in ("selection", "calibration", "validation", "portfolioSide"))
            and study["shared"]["netPnl"] > 0)


def decision_chart(bars, key):
    in_scope = tuple(key) == SCOPE
    study = evidence() if in_scope else None
    q = dict(zip(("symbol", "venue", "market", "interval"), SCOPE))
    q.update(asOf="2026-10-11", inScope=in_scope, target=TARGET, reportUrl=REPORT_URL)
    active = {}
    for side in DIRECTIONS:
        row = study["directions"][side] if study else None
        if row:
            eligible = _eligible(row, study)
            q[side] = dict(passed=eligible, validation=row["validation"], reason=row["reason"])
            if eligible:
                active[side] = row["policy"]
        else:
            q[side] = dict(passed=False, validation=None,
                           reason="资格评测数据暂不可用。" if in_scope else "此标的、市场或周期尚未验证。")
    signals = []
    completed = [b for b in bars if b.get("closed") is True]
    if active:
        boundary = int(datetime.fromisoformat(study["asOf"]).replace(tzinfo=timezone.utc).timestamp()*1000)
        for event in signal_candidates(completed):
            policy = active.get(event["direction"])
            if event["time"] >= boundary and policy and accepts(event, policy):
                signals.append(dict(event, type="watch"))
    latest = None
    if completed:
        last = completed[-1]
        if signals and signals[-1]["time"] == last["end"]:
            latest = signals[-1]
        else:
            reasons = (["等待符合已验证条件的收盘信号。"] if active else
                       list(dict.fromkeys(q[side]["reason"] for side in DIRECTIONS)))
            latest = dict(t=last["t"], time=last["end"], price=last["c"], direction="neutral", reasons=reasons)
    return dict(qualification=q, signals=signals, latest=latest, evaluation=None)
