"""Symmetric five-minute pullback signals and an isolated minute-resolution futures replay."""

import math
from collections import deque
from statistics import fmean, median

from .strategy import FEE, INITIAL, ROUND_TRIP_COST, SLIPPAGE, _checked


MINUTE = 60_000
FIVE = 5 * MINUTE
MAX_HOLD = 120 * MINUTE
SIGNS = {"long": 1, "short": -1}


def _candidate(window):
    previous, bar = window[-2:]
    close = bar["c"]
    if close > previous["h"]:
        side, boundary = "long", previous["h"]
    elif close < previous["l"]:
        side, boundary = "short", previous["l"]
    else:
        return None

    d = SIGNS[side]
    closes = [b["c"] for b in window]
    ma20 = fmean(closes[-20:])
    ma60 = fmean(closes[-60:])
    past_ma60 = fmean(closes[-66:-6])
    atr = bar["atr"]
    if d * (ma20 - ma60) <= 0 or d * (ma60 - past_ma60) <= 0 or atr <= 0:
        return None
    touches = []
    for i, label in ((-2, "上根"), (-1, "本根")):
        center = fmean(closes[i-5:i])
        radius = 0.25 * window[i-1]["atr"]
        low, high = window[i]["l"], window[i]["h"]
        if high >= center - radius and low <= center + radius:
            touches.append(f"{label}区间 [{low:.8g}, {high:.8g}] 触及前 MA5 {center:.8g} ± {radius:.8g}")
    if not touches:
        return None

    med_vol = median(b["v"] for b in window[-21:-1])
    vol_ratio = bar["v"] / med_vol if med_vol > 0 else 0.0
    spread = bar["h"] - bar["l"]
    strength = d * (ma20 - ma60) / atr
    if spread > 0:
        close_location = ((close - bar["l"]) if d == 1 else (bar["h"] - close)) / spread
    else:
        close_location = 0.5
    vol_score = int(vol_ratio >= 1.25)
    trend_score = int(strength >= 1)
    close_score = int(close_location >= 0.75)
    reasons = [
        f"MA20 {ma20:.8g}，MA60 {ma60:.8g}，6 根前 MA60 {past_ma60:.8g}",
        "；".join(touches),
        f"收盘 {close:.8g} {'突破上根高点' if d == 1 else '跌破上根低点'} {boundary:.8g}",
        f"量能 +{vol_score}，本量 {bar['v']:.8g}，前 20 根中位量 {med_vol:.8g}，门槛 1.25 倍",
        f"趋势 +{trend_score}，顺势均线价差 {strength:.3f} ATR，门槛 1 ATR（ATR14 {atr:.8g}）",
        f"收盘位置 +{close_score}，顺势位置 {close_location:.1%}，门槛 75%",
    ]
    features = [strength, d * (ma60 - past_ma60) / atr, atr / close,
                vol_ratio, close_location, d * (close - boundary) / atr]
    return dict(t=bar["t"], time=bar["end"], direction=side, price=close, reasons=reasons,
                score=vol_score + trend_score + close_score, atr=atr, features=features)


def signal_candidates(bars):
    """Chronological, UTC-aligned five-minute OHLCV. Gaps restart the 66-bar warmup."""
    window = deque(maxlen=66)
    true_ranges = deque(maxlen=14)
    signals = []
    previous_time = None
    for row in bars:
        if row.get("closed") is not True:
            continue
        bar = _checked(row, FIVE)
        t = bar["t"]
        if t % FIVE or bar["end"] != t + FIVE or (previous_time is not None and t <= previous_time):
            raise ValueError("五分钟线日期必须按 UTC 对齐并严格递增。")
        if previous_time is not None and t != previous_time + FIVE:
            window.clear()
            true_ranges.clear()
        previous_time = t
        previous_close = window[-1]["c"] if window else bar["o"]
        true_ranges.append(max(bar["h"] - bar["l"], abs(bar["h"] - previous_close),
                               abs(bar["l"] - previous_close)))
        bar["atr"] = fmean(true_ranges)
        window.append(bar)
        if len(window) == window.maxlen:
            candidate = _candidate(list(window))
            if candidate:
                signals.append(candidate)
    return signals


def _open(signal, opening, equity):
    d = SIGNS[signal["direction"]]
    entry = opening * (1 + d * SLIPPAGE)
    quantity = equity / ((1 + FEE) * entry)
    risk = max(signal["atr"], 0.005 * opening)
    # Solve d*(exit-entry)-fee*(exit+entry)=0 for the raw market exit quote.
    breakeven = entry * (d + FEE) / ((1 - d * SLIPPAGE) * (d - FEE))
    reward = risk + max(2 * ROUND_TRIP_COST * opening, 2 * d * (breakeven - opening))
    stop, target = opening - d * risk, opening + d * reward
    if min(stop, target) <= 0:
        return None
    return dict(direction=signal["direction"], score=signal["score"], signalTime=signal["time"],
                signalPrice=signal["price"], entryTime=signal["time"], atr=signal["atr"], quantity=quantity,
                entryReference=opening, entryPrice=entry, entryFee=quantity * entry * FEE,
                stopPrice=stop, targetPrice=target)


def _exit_order(pos, bar, end):
    """Gaps fill at the opening quote. Intraminute touch time is known only to the minute."""
    d = SIGNS[pos["direction"]]
    opening, stop, target = bar["o"], pos["stopPrice"], pos["targetPrice"]
    if d * (opening - stop) <= 0:
        return "stop_gap", opening, bar["t"]
    if d * (opening - target) >= 0:
        return "target_gap", opening, bar["t"]
    adverse, favorable = (bar["l"], bar["h"]) if d == 1 else (bar["h"], bar["l"])
    if d * (adverse - stop) <= 0:
        return "stop", stop, bar["end"]
    if d * (favorable - target) >= 0:
        return "target", target, bar["end"]
    if bar["end"] >= pos["entryTime"] + MAX_HOLD:
        return "timeout", bar["c"], bar["end"]
    if bar["end"] == end:
        return "window_end", bar["c"], end
    return None


def _net_mark(pos, quote):
    return SIGNS[pos["direction"]] * (quote - pos["entryPrice"]) * pos["quantity"] - pos["entryFee"]


def _close(pos, reason, raw, timestamp):
    price = raw * (1 - SIGNS[pos["direction"]] * SLIPPAGE)
    exit_fee = price * pos["quantity"] * FEE
    pnl = _net_mark(pos, price) - exit_fee
    return dict(pos, exitTime=timestamp, exitReference=raw, exitPrice=price, exitFee=exit_fee,
                fees=pos["entryFee"] + exit_fee, netPnl=pnl,
                netReturnPct=100 * pnl / (pos["quantity"] * pos["entryPrice"]), exitReason=reason)


def _events_by_time(events, start, end, direction, min_score):
    selected = {}
    for event in events:
        ts = event["time"]
        if not start <= ts < end or (direction != "both" and event["direction"] != direction):
            continue
        if (type(ts) is not int or ts % FIVE or event["t"] != ts - FIVE or event["direction"] not in SIGNS
                or type(event["score"]) is not int or not 0 <= event["score"] <= 3
                or not all(math.isfinite(event[k]) and event[k] > 0 for k in ("atr", "price"))):
            raise ValueError("入场信号的收盘边界、方向、评分、价格或 ATR 无效。")
        if event["score"] >= min_score:
            if ts in selected:
                raise ValueError("同一根收盘线出现重复入场信号。")
            selected[ts] = event
    return selected


def replay(minutes, events, *, start, end, direction, min_score):
    """Replay [start,end) with a 700-USDT 1x account, for long, short, or both.

    A signal closing exactly at start is available for the first open. Each account
    holds at most one position. A signal seen while invested expires. Drawdown uses
    actual fills, entry bar open, and minute closes marked before future exit costs.
    grossLoss/avgLoss are positive loss amounts. A missing denominator yields None.
    """
    if (direction not in (*SIGNS, "both") or type(min_score) is not int or not 0 <= min_score <= 3
            or type(start) is not int or type(end) is not int or end <= start or start % MINUTE or end % MINUTE):
        raise ValueError("回放需要有效的方向、0 至 3 的最低分、连续整分钟区间。")
    selected = _events_by_time(events, start, end, direction, min_score)
    equity = peak = INITIAL
    max_drawdown = 0.0
    trades = []
    position = None
    expected = start

    def mark(value):
        nonlocal peak, max_drawdown
        peak = max(peak, value)
        max_drawdown = max(max_drawdown, 100 * (peak - value) / peak)

    for row in minutes:
        if not start <= row["t"] < end:
            continue
        if row["t"] != expected or row["end"] != expected + MINUTE or row.get("closed") is not True:
            raise ValueError("回放窗口内的分钟线须连续、按序且已收盘。")
        expected += MINUTE
        bar = _checked(row, MINUTE)
        if position is None and equity > 0 and bar["t"] in selected:
            position = _open(selected[bar["t"]], bar["o"], equity)
            if position is not None:
                mark(equity + _net_mark(position, bar["o"]))
        if position is not None:
            order = _exit_order(position, bar, end)
            if order is not None:
                trade = _close(position, *order)
                trades.append(trade)
                equity += trade["netPnl"]
                position = None
                mark(equity)
            else:
                mark(equity + _net_mark(position, bar["c"]))
    if expected != end:
        raise ValueError("回放窗口的分钟数据不完整。")

    wins = [t["netPnl"] for t in trades if t["netPnl"] > 0]
    losses = [-t["netPnl"] for t in trades if t["netPnl"] < 0]
    profit, loss = math.fsum(wins), math.fsum(losses)
    metrics = dict(trades=len(trades), wins=len(wins), netPnl=equity-INITIAL, equity=equity,
                   maxDrawdownPct=max_drawdown, profitFactor=profit/loss if loss else None,
                   grossProfit=profit, grossLoss=loss, avgWin=fmean(wins) if wins else None,
                   avgLoss=fmean(losses) if losses else None, fees=math.fsum(tr["fees"] for tr in trades))
    return {"metrics": metrics, "trades": trades}
