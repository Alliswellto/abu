"""Venue-specific candlesticks and a deterministic replay for the selected chart."""
import logging
from http.client import HTTPException
from threading import Lock
from time import monotonic, time

from .candles import candle_intervals, fetch_candles
from . import dual_gate, native_factors, timing
from .dual_strategy import signal_candidates
from .equities import EQUITIES
from .instruments import QuoteUnavailable
from .market import COINS
from .strategy import PROFILE_WINDOWS, analyze

LOG = logging.getLogger(__name__)


def selection(query):
    defaults = dict(symbol="BTC", venue="okx", market="spot", interval="1m", profile="baseline")
    if set(query) - defaults.keys() or any(len(values) != 1 for values in query.values()):
        raise ValueError("行情查询参数无效。")
    symbol, venue, market, interval, profile = (query.get(k, [v])[0] for k, v in defaults.items())
    if (symbol not in COINS and symbol not in EQUITIES and symbol != "BTW"
            or venue not in ("okx", "binance", "gate") or market not in ("spot", "perp")):
        raise ValueError("请选择支持的标的和市场。")
    if symbol in EQUITIES or symbol == "BTW":
        venue, market = "binance" if symbol == "BTW" else "okx", "spot"
    if interval not in candle_intervals(symbol, venue, market):
        raise ValueError("该行情源不支持这个 K 线周期。")
    if profile not in ("dual90", "native", "timing") and profile not in PROFILE_WINDOWS:
        raise ValueError("请选择支持的策略。")
    return symbol, venue, market, interval, profile


def blocked_points(bars, qualification):
    """Audit-only observations. Never add to the eligible or forward streams."""
    study = dual_gate.evidence() if qualification["inScope"] else None
    if not study:
        return []
    points = []
    for event in signal_candidates(bars):
        direction = event["direction"]
        side = qualification[direction]
        policy = study["directions"][direction]["policy"]
        accepted = dual_gate.accepts(event, policy)
        reasons = []
        if not accepted:
            if policy["kind"] == "score":
                reasons.append(f"评分 {event['score']} / 3，低于 {policy['threshold']} 分门槛。")
            else:
                reasons.append("未通过该方向的模型筛选。")
        if not side["passed"]:
            reasons.append(side["reason"])
        if reasons:
            point = {key: event[key] for key in ("t", "time", "direction", "price", "score", "reasons")}
            points.append(dict(point, type="blocked", policyPassed=accepted, blockedReasons=reasons))
    return points


class AnalysisService:
    def __init__(self):
        self._cache = {}
        self._locks = {}
        self._lock = Lock()

    def chart(self, symbol, venue, market, interval, profile="baseline"):
        key = (symbol, venue, market, interval)
        with self._lock:
            lock = self._locks.setdefault(key, Lock())
        with lock:
            expires, packet, charts = self._cache.get(key, (0, None, {}))
            if monotonic() >= expires:
                try:
                    started = int(time() * 1000)
                    packet = dict(fetch_candles(*key), fetchedAt=started)
                except (OSError, HTTPException, ValueError, RuntimeError) as exc:
                    LOG.warning("Could not refresh candles for %s: %s", key, exc)
                    packet = None
                charts = {}
                self._cache[key] = monotonic() + (10 if packet is not None else 3), packet, charts
            if packet is None:
                raise QuoteUnavailable("此标的的 K 线暂时不可用，请稍后重试。")
            if profile not in charts:
                bars = packet["bars"]
                chart = dict(packet, symbol=symbol, venue=venue, market=market, interval=interval, profile=profile,
                             intervals=candle_intervals(symbol, venue, market))
                if profile == "timing":
                    chart.update(timing.chart(bars, key, packet["fetchedAt"]))
                elif profile == "native":
                    chart.update(native_factors.chart(bars, key))
                elif profile == "dual90":
                    chart.update(dual_gate.decision_chart(bars, key))
                    chart["diagnostics"] = blocked_points(bars, chart["qualification"])
                else:
                    result = analyze(bars, interval, market=market, currency=packet["currency"], strategy_profile=profile)
                    evaluation = result["metrics"]
                    if evaluation is not None:
                        closed = [b for b in bars if b["closed"]]
                        evaluation.update(trades=result["trades"], fills=result["fills"])
                        evaluation["from"] = closed[0]["t"] if closed else None
                        evaluation["to"] = closed[-1]["end"] if closed else None
                    chart.update(signals=result["signals"], latest=result["latest"], evaluation=evaluation)
                charts[profile] = chart
            return charts[profile]
