"""Offline stop-distance and position-risk comparisons on the same BTC/ETH signals."""
import argparse
import csv
import json
import math
import os
from decimal import Decimal as D
from pathlib import Path

import numpy as np

from . import execution as ex, monthly
from .returns_study import CASES, DECISION, RECENT, TRAIN, archive_loader
from .timing import MINUTE

EXITS = {
    "original": {},
    "tight": dict(stop_atr=2),
    "symmetric": dict(stop_atr=2, stop_mode="symmetric"),
    "early": dict(target_r=D(2)/3),
    "signal": dict(stop_mode="signal"),
    "guard": dict(stop_mode="guard"),
}
# In all cases only the planned loss may reduce the 25% initial margin ceiling.
POLICIES = {"original": ("original", None), "cap3": ("original", D(".03")),
            "cap5": ("original", D(".05"))}
for name in EXITS:
    if name != "original":
        POLICIES[name] = (name, None)
        POLICIES[name+"5"] = (name, D(".05"))


FOLLOWUP = {"afterLoss": "original", "guardAfterLoss": "guard"}
CONFIRM = ("close5", "close15")


def grade(rows):
    cases = [rows[k] for k in DECISION]
    if any("unavailable" in r or r["net"] <= -float(ex.CAPITAL) for r in cases):
        return None
    return math.log1p(min(r["net"] for r in cases)/float(ex.CAPITAL)) - max(r["dd"] for r in cases)/100


def choose(history):
    if not history or not set(history) <= set(TRAIN):
        raise ValueError("仅允许使用开发期年度筛选止损。")
    scores = {}
    for name in POLICIES:
        annual = [grade(h[name]) for h in history.values()]
        if None not in annual:
            scores[name] = math.fsum(annual)
    if not scores:
        raise ValueError("没有数据完整的对照组。")
    return dict(selected=max(scores, key=scores.get), scores=scores)


class Audit:
    """Trace exact entry costs, stop budget and the equity curve used for drawdown."""
    def __init__(self, market):
        self.tracker = monthly.Tracker(market)
        self.extra = []
        self.paths = [np.array([float(ex.CAPITAL)])]
        self.times = [np.array([market.start], dtype=np.int64)]

    def observe(self, trade, side, start, last, values):
        self.tracker.observe(trade, side, start, last, values)
        self.paths.append(values)
        # At entry the opening fee precedes close marks. A gap exits at minute open.
        times = trade["entry"] + np.arange(len(values), dtype=np.int64)*MINUTE
        times[-1] = trade["exit"]
        self.times.append(times)
        risk = trade["plannedRisk"]
        capital = trade["balance"] - trade["net"]
        self.extra.append(dict(reference=float(trade["reference"]), atr=float(trade["atr"]),
                               target=trade["target"], plannedRisk=float(risk),
                               capPct=float(100*trade["riskLimit"]) if trade["riskLimit"] else None,
                               riskPct=float(100*risk/capital), accountPct=float(100*trade["net"]/capital),
                               marginPct=float(10*trade["q"]*trade["price"]/capital)))

    def drawdown(self):
        values = np.concatenate(self.paths)
        times = np.concatenate(self.times)
        drops = 1-values/np.maximum.accumulate(values)
        low = int(drops.argmax())
        high = int(values[:low+1].argmax())
        recovery = np.flatnonzero(values[low+1:] >= values[high])
        return dict(peakTime=int(times[high]), peak=float(values[high]),
                    troughTime=int(times[low]), trough=float(values[low]), pct=float(100*drops[low]),
                    loss=float(values[high]-values[low]),
                    recovery=int(times[low+1+recovery[0]]) if low and len(recovery) else None)


def simulate(market, book, case, policy, *, entry_levels=None, order_policy=None, entry_model=None,
             costs=None, track_flow=False):
    if policy in CONFIRM:
        settings, risk = ex.Management(reinvest=True, stop_mode=policy), None
    else:
        name, risk = POLICIES[FOLLOWUP.get(policy, policy)]
        settings = ex.Management(reinvest=True, **EXITS[name])
    audit = Audit(market)
    try:
        r = ex.replay(market, book, "floor", case, allow_shorts=True, cooldown=60*MINUTE,
                      risk=risk, management=settings, by_side={("ETH", "short"): (72*60, settings)},
                      after_loss_risk=D(".03") if policy in FOLLOWUP else None,
                      trace=audit.observe, entry_levels=entry_levels, order_policy=order_policy,
                      entry_model=entry_model, costs=costs,
                      on_touch=audit.tracker.touch if track_flow else None)
    except ex.MissingMark as exc:
        return dict(unavailable=str(exc))
    path = audit.drawdown()
    if not math.isclose(path["pct"], r["dd"], abs_tol=1e-8):
        raise ValueError("峰谷回撤无法与逐笔权益曲线核对。")
    stats = audit.tracker.finish(r, book if track_flow else None)
    if track_flow:
        r.update(funnel=stats["entryFlow"], activeDays=stats["activeDays"],
                 exposurePct=stats["exposurePct"], longestFlatMinutes=stats["longestFlatMinutes"])
    for t, extra in zip(r["trades"], audit.extra):
        t.update(extra)
    for m in stats["months"]:
        m.pop("positions")
    trades = r["trades"]
    limited = [t for t in trades if t["capPct"] is not None]
    r.update(drawdown=path, months=stats["months"], daily=stats["entriesPerDay"],
             positive=stats["positiveMonths"], negative=stats["negativeMonths"],
             medianMonth=stats["medianPct"], averageMargin=stats["avgMarginPct"],
             worstPct=min((t["accountPct"] for t in trades), default=None),
             worst=min((t["net"] for t in trades), default=None),
             grossLoss=math.fsum(t["net"] for t in trades if t["net"] < 0),
             maxPlanned=max((t["riskPct"] for t in trades), default=None),
             limited=len(limited), overBudget=sum(t["accountPct"] < -t["capPct"]-1e-8 for t in limited))
    return r


def evaluate(loader, year, policies, cases):
    market, books = loader(year)
    return {p: {c: simulate(market, books[15 if c in ("late", "allShock") else 5], c, p)
                for c in cases} for p in policies}


def train(loader, output):
    history = {}
    for year in TRAIN:
        results = evaluate(loader, year, (*POLICIES, *FOLLOWUP, *CONFIRM), DECISION)
        history[year] = {p: {case: {k: v for k, v in row.items() if k not in ("trades", "months")}
                             for case, row in cases.items()} for p, cases in results.items()}
    decision = choose(history)
    decision["leaveOut"] = {y: choose({k: d for k, d in history.items() if k != y})["selected"] for y in TRAIN}
    decision["confirmationScores"] = {p: math.fsum(grade(h[p]) for h in history.values())
                                      for p in ("original", *CONFIRM)
                                      if all(grade(h[p]) is not None for h in history.values())}
    decision["history"] = history
    (output/"development.json").write_text(json.dumps(decision, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    return decision


def study(loader, output):
    decision = train(loader, output)
    names = dict.fromkeys(("original", "cap3", "cap5", decision["selected"], "guard", "guard5", *FOLLOWUP))
    recent = evaluate(loader, RECENT, names, CASES)
    (output/"stops.json").write_text(json.dumps(recent, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    export(recent, output)
    return decision["selected"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请配置 ABU_LEGACY_PYTHON。")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    print(study(archive_loader(args.external_dir, args.legacy_python), args.output_dir))


LABELS = {"original": "原策略", "cap3": "单笔预算 3%", "cap5": "单笔预算 5%",
          "guard": "浮盈后收紧", "guard5": "浮盈后收紧 + 5%",
          "afterLoss": "亏损后限 3%", "guardAfterLoss": "浮盈后收紧 + 亏损后限 3%",
          "early": "提前减半", "tight": "2 ATR 止损", "symmetric": "2 ATR 止损和减半",
          "signal": "信号 K 线止损"}
for key in ("early", "tight", "symmetric", "signal"):
    LABELS[key+"5"] = LABELS[key]+" + 5%"


def export(recent, output):
    data = dict(labels=LABELS, cases={k: ex.CASES[k] for k in CASES}, results=recent)
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", r"\u003c")
    template = Path(__file__).with_name("stop_template.html").read_text(encoding="utf-8")
    (output/"stops.html").write_text(template.replace("__REVIEW__", raw), encoding="utf-8")
    with (output/"stop-trades.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["方案", "条件", "开仓 UTC", "平仓 UTC", "币种", "方向", "开仓权益 U",
                         "保证金占比 %", "数量", "入场参考价", "入场成交价", "15 分钟 ATR14", "初始止损",
                         "第一目标", "预算占比 %", "计划止损 U", "计划止损 %", "减仓量", "减仓价", "退出原因",
                         "最后成交价", "滑点与取整 U（已含在价格中）", "手续费 U", "资金费净收入 U", "净额 U", "账户收益率 %"])
        for name, cases in recent.items():
            for case, r in cases.items():
                for t in r.get("trades", []):
                    writer.writerow([LABELS[name], ex.CASES[case], monthly.utc(t["entry"]).isoformat(),
                                     monthly.utc(t["exit"]).isoformat(), t["symbol"],
                                     "多" if t["direction"] == "long" else "空", t["balance"]-t["net"],
                                     *[t[k] for k in ("marginPct", "q", "reference", "price", "atr", "stop",
                                                      "target", "capPct", "plannedRisk", "riskPct", "partQ",
                                                      "partPrice", "reason", "exitPrice", "slip", "fees",
                                                      "funded", "net", "accountPct")]])


if __name__ == "__main__":
    main()
