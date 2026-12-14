"""Bar-close breakout strategy and isolated, 1x USDT paper-account arithmetic."""

import copy
import math
import re
import time
from datetime import datetime
from statistics import fmean, median
from zoneinfo import ZoneInfo


INITIAL = 700.0
FEE = 0.001
SLIPPAGE = 0.0005
ROUND_TRIP_COST = 2 * (FEE + SLIPPAGE)
PROFILE_WINDOWS = {"baseline": 20, "cost_breakout": 60, "pullback": 60}
MAX_AGE = 30000
NY = ZoneInfo("America/New_York")


def _interval_ms(value):
    if type(value) is int and value > 0:
        return value
    match = re.fullmatch(r"([1-9][0-9]*)([mhdw])", str(value))
    if not match:
        raise ValueError("无效的 K 线周期。")
    return int(match[1]) * {"m": 60000, "h": 3600000, "d": 86400000, "w": 604800000}[match[2]]


def _initial(market, currency, interval, mode, trade_after, confirm_factors):
    return dict(
        version=1,
        market=market,
        currency=currency,
        interval=interval,
        mode=mode,
        tradeAfter=trade_after,
        confirmFactors=confirm_factors,
        window=[],
        lastTime=None,
        lastEnd=None,
        lastMark=None,
        markTime=None,
        latest=None,
        pending=None,
        position=None,
        cash=INITIAL,
        wins={"long": 0, "short": 0},
        counts={"long": 0, "short": 0},
        fees=0.0,
        slippage=0.0,
        realizedPnl=0.0,
        peak=INITIAL,
        maxDrawdownPct=0.0,
        previousBias=None,
    )


def _checked(bar, size):
    try:
        t, end = bar["t"], bar["end"]
        values = [float(bar[key]) for key in ("o", "h", "l", "c", "v")]
        o, h, l, c, v = values
        if (
            type(t) is not int
            or type(end) is not int
            or not 0 < end - t <= size
            or not all(map(math.isfinite, values))
            or not 0 < l <= min(o, c) <= max(o, c) <= h
            or v < 0
        ):
            raise ValueError
        return dict(t=t, end=end, o=o, h=h, l=l, c=c, v=v)
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("OHLCV 数据无效。") from None


def _assessment(window, bar, confirm_factors):
    latest = dict(t=bar["t"], time=bar["end"], price=bar["c"], direction="neutral", reasons=[])
    if len(window) < 20:
        latest["reasons"] = [f"预热中，已有 {len(window) + 1}/21 根连续收盘线"]
        return latest, None
    close = bar["c"]
    upper = max(b["h"] for b in window)
    lower = min(b["l"] for b in window)
    prior = [b["c"] for b in window]
    fast, slow, previous_slow = fmean(prior[-4:] + [close]), fmean(prior[1:] + [close]), fmean(prior)
    median_volume = median(b["v"] for b in window)
    vol_ok = bar["v"] > 0 and bar["v"] >= median_volume
    # Simple 14-bar mean true range. Its value is frozen at signal generation.
    recent = window[-14:] + [bar]
    atr = fmean(
        max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"])) for a, b in zip(recent, recent[1:])
    )
    latest["factors"] = dict(
        upper20=upper,
        lower20=lower,
        ma5=fast,
        ma20=slow,
        previousMa20=previous_slow,
        volume=bar["v"],
        volumeMedian20=median_volume,
        atr14=atr,
    )
    if close > upper:
        side, trend = "long", fast > slow > previous_slow
        reasons = [f"收盘 {close:.8g} 突破前 20 根最高价 {upper:.8g}"]
    elif close < lower:
        side, trend = "short", fast < slow < previous_slow
        reasons = [f"收盘 {close:.8g} 跌破前 20 根最低价 {lower:.8g}"]
    else:
        latest["reasons"] = [f"收盘 {close:.8g} 位于前 20 根通道 {lower:.8g} 至 {upper:.8g} 内"]
        return latest, atr
    if confirm_factors:
        trend_label = "趋势确认" if trend else "趋势未确认"
        reasons.append(f"{trend_label}：MA5 {fast:.8g}，MA20 {slow:.8g}（前值 {previous_slow:.8g}）")
        vol_label = "量能确认" if vol_ok else "量能未确认"
        reasons.append(f"{vol_label}：成交量 {bar['v']:.8g}，前 20 根中位量 {median_volume:.8g}")
    confirmed = not confirm_factors or (trend and vol_ok)
    latest.update(reasons=reasons, direction=side if confirmed and atr > 0 else "neutral")
    return latest, atr


def _candidate_assessment(window, bar, profile):
    """The shared breakout and ATR calculations use the prior 20 bars, even with a 60-bar trend window."""
    if len(window) < 60:
        return dict(
            t=bar["t"],
            time=bar["end"],
            price=bar["c"],
            direction="neutral",
            reasons=[f"预热中，已有 {len(window) + 1}/61 根连续收盘线"],
        ), None
    latest, atr = _assessment(window[-20:], bar, True)
    factors = latest["factors"]
    closes = [b["c"] for b in window]
    previous, close = closes[-1], bar["c"]
    ma60, previous_ma60 = fmean(closes[1:] + [close]), fmean(closes)
    width = (factors["upper20"] - factors["lower20"]) / previous
    threshold = 3 * ROUND_TRIP_COST
    cost_ok = width >= threshold or math.isclose(width, threshold, rel_tol=1e-12)
    factors.update(
        ma60=ma60,
        previousMa60=previous_ma60,
        channelWidthPct=width * 100,
        minChannelWidthPct=threshold * 100,
        previousClose=previous,
    )
    latest["strategyProfile"] = profile
    if profile == "cost_breakout":
        side = latest["direction"]
        aligned = (side == "long" and close > ma60 > previous_ma60) or (
            side == "short" and close < ma60 < previous_ma60
        )
        latest["ruleSource"] = "AbuFactorBuyBreak / AbuFactorBuyPutBreak，叠加成本及 MA60 确认"
        latest["reasons"].append(f"长周期判定，收盘 {close:.8g}，MA60 {ma60:.8g}（前值 {previous_ma60:.8g}）")
        qualifies = aligned and cost_ok
    else:
        # Fixed-window adaptation of the project's double-MA and trend/pullback ideas.
        ma5, ma20 = factors["ma5"], factors["ma20"]
        previous_ma5 = fmean(closes[-5:])
        factors["previousMa5"] = previous_ma5
        if ma20 > ma60 > previous_ma60 and previous <= previous_ma5 and close > ma5:
            side = "long"
        elif ma20 < ma60 < previous_ma60 and previous >= previous_ma5 and close < ma5:
            side = "short"
        else:
            side = "neutral"
        latest["ruleSource"] = "AbuDoubleMaBuy / AbuUpDownTrend，固定周期的顺势回调规则"
        latest["reasons"] = [
            f"趋势均线 MA20 {ma20:.8g}，MA60 {ma60:.8g}（前值 {previous_ma60:.8g}）",
            f"回穿判定，前收 {previous:.8g} 对前 MA5 {previous_ma5:.8g}，本收 {close:.8g} 对 MA5 {ma5:.8g}",
            f"成交量 {bar['v']:.8g}，前 20 根中位量 {factors['volumeMedian20']:.8g}",
        ]
        qualifies = cost_ok and atr > 0 and bar["v"] > 0 and bar["v"] >= factors["volumeMedian20"]
    latest["reasons"].append(
        f"前 20 根通道宽 {width:.4%}，门槛 {threshold:.2%}（往返费用和滑点 {ROUND_TRIP_COST:.2%} 的 3 倍）"
    )
    latest["direction"] = side if qualifies else "neutral"
    if latest["direction"] != "neutral":
        latest["reasons"].append("规则参考 " + latest["ruleSource"])
    return latest, atr


def _exit_reasons(pos, bar, history):
    direction = pos["direction"]
    close = bar["c"]
    reasons = []
    if (direction == "long" and close <= pos["stopPrice"]) or (direction == "short" and close >= pos["stopPrice"]):
        reasons.append(f"收盘 {close:.8g} 触及入场时设定的 2 ATR 止损价 {pos['stopPrice']:.8g}")
    if len(history) >= 10:
        lower, upper = min(b["l"] for b in history[-10:]), max(b["h"] for b in history[-10:])
        if direction == "long" and close < lower:
            reasons.append(f"收盘 {close:.8g} 跌破前 10 根最低价 {lower:.8g}")
        if direction == "short" and close > upper:
            reasons.append(f"收盘 {close:.8g} 突破前 10 根最高价 {upper:.8g}")
    return reasons


def _margin_value(pos, price):
    delta = (price - pos["entryPrice"]) * pos["quantity"]
    return pos["margin"] + (delta if pos["direction"] == "long" else -delta)


def _equity(s):
    pos = s["position"]
    return s["cash"] + (max(0.0, _margin_value(pos, s["lastMark"])) if pos else 0.0)


def _mark(s, price, ts):
    s.update(lastMark=price, markTime=ts)
    equity = _equity(s)
    s["peak"] = max(s["peak"], equity)
    s["maxDrawdownPct"] = max(s["maxDrawdownPct"], 100 * (s["peak"] - equity) / s["peak"])


def _metrics(s):
    if s["currency"] != "USDT":
        return None
    counts, wins = s["counts"], s["wins"]
    total, won = sum(counts.values()), sum(wins.values())
    pos = s["position"]
    equity = _equity(s)
    return dict(
        initial=INITIAL,
        equity=equity,
        cash=s["cash"],
        pnl=equity - INITIAL,
        realizedPnl=s["realizedPnl"],
        unrealizedPnl=equity - INITIAL - s["realizedPnl"] if pos else 0.0,
        tradeCount=total,
        wins=won,
        winRate=100 * won / total if total else None,
        byDirection={
            side: dict(tradeCount=n, wins=wins[side], winRate=100 * wins[side] / n if n else None)
            for side, n in counts.items()
        },
        maxDrawdownPct=s["maxDrawdownPct"],
        fees=s["fees"],
        slippage=s["slippage"],
        exposure=pos["quantity"] * s["lastMark"] if pos else 0.0,
        position=copy.deepcopy(pos),
    )


def _fill(s, intent, mark, ts, events):
    entering = intent["type"] == "entry"
    direction = intent["direction"]
    buying = (direction == "long") == entering
    price = mark * (1 + SLIPPAGE if buying else 1 - SLIPPAGE)
    if entering:
        budget = s["cash"]
        margin = budget / (1 + FEE)
        qty, fee = margin / price, margin * FEE
        offset = 2 * intent["atr"]
        s["position"] = dict(
            direction=direction,
            quantity=qty,
            margin=margin,
            entryPrice=price,
            entryTime=ts,
            signalTime=intent["time"],
            entryFee=fee,
            entryReasons=intent["reasons"],
            stopPrice=price - offset if direction == "long" else price + offset,
        )
        s["cash"] = 0.0
    else:
        pos = s["position"]
        qty = pos["quantity"]
        released = _margin_value(pos, price)
        # Isolated simulated collateral caps losses on a short that gaps through insolvency.
        fee = min(price * qty * FEE, max(0.0, released))
        s["cash"] += max(0.0, released - fee)
        pnl = max(0.0, released - fee) - pos["margin"] - pos["entryFee"]
        s["realizedPnl"] += pnl
        s["counts"][direction] += 1
        s["wins"][direction] += int(pnl > 0)
        events["trades"].append(
            dict(
                direction=direction,
                entryTime=pos["entryTime"],
                exitTime=ts,
                entryPrice=pos["entryPrice"],
                exitPrice=price,
                quantity=qty,
                netPnl=pnl,
                fees=fee + pos["entryFee"],
                entryReasons=pos["entryReasons"],
                reasons=intent["reasons"],
            )
        )
        s["position"] = None
    slip = abs(price - mark) * qty
    events["fills"].append(
        dict(
            type=intent["type"],
            direction=direction,
            price=price,
            quantity=qty,
            time=ts,
            signalTime=intent["time"],
            fee=fee,
            slippage=slip,
            reasons=intent["reasons"],
        )
    )
    s["fees"] += fee
    s["slippage"] += slip
    s["pending"] = None
    _mark(s, mark, ts)


def _insolvent(s, adverse_price, ts, events, *, gap=False):
    pos = s["position"]
    if pos and pos["direction"] == "short":
        # 1x short, exhausting collateral including adverse exit slippage and fee.
        barrier = 2 * pos["entryPrice"] / ((1 + SLIPPAGE) * (1 + FEE))
        if adverse_price >= barrier:
            intent = dict(type="exit", direction="short", time=ts, reasons=["模拟逐仓保证金耗尽"])
            _fill(s, intent, adverse_price if gap else barrier, ts, events)
            return True
    return False


def _events():
    return {"signals": [], "fills": [], "trades": []}


def _result(s, events):
    return dict(state=s, metrics=_metrics(s), latest=s["latest"], **events)


def analyze(
    bars,
    interval,
    *,
    market="spot",
    currency="USDT",
    state=None,
    trade_after=None,
    mode="replay",
    now=None,
    confirm_factors=True,
    strategy_profile="baseline",
):
    """Advance over closed OHLCV bars. Each returned event list covers only this call."""
    size = _interval_ms(interval)
    if (
        mode not in ("forward", "replay")
        or market not in ("spot", "perp", "equity")
        or currency not in ("USDT", "USD")
    ):
        raise ValueError("不支持的模拟账户或市场设置。")
    if market == "equity" and currency != "USD":
        raise ValueError("股票行情仅支持美元观察。")
    now = int(time.time() * 1000) if now is None else now
    start = trade_after if trade_after is not None else (now if mode == "forward" else 0)
    s = (
        copy.deepcopy(state)
        if state is not None
        else _initial(market, currency, size, mode, start, confirm_factors)
    )
    if (s["mode"], s["market"], s["currency"], s["interval"]) != (mode, market, currency, size):
        raise ValueError("模拟状态与行情设置不匹配。")
    if type(confirm_factors) is not bool or s.get("confirmFactors", True) != confirm_factors:
        raise ValueError("模拟状态与策略因子设置不匹配。")
    if strategy_profile not in PROFILE_WINDOWS or (not confirm_factors and strategy_profile != "baseline"):
        raise ValueError("不支持的入场策略设置。")
    if state is not None and s.get("strategyProfile", "baseline") != strategy_profile:
        raise ValueError("模拟状态与入场策略不匹配。")
    if strategy_profile != "baseline":
        s["strategyProfile"] = strategy_profile
    window_size = PROFILE_WINDOWS[strategy_profile]
    if trade_after is not None and trade_after > s["tradeAfter"]:
        s["tradeAfter"] = trade_after
        if s["pending"] and s["pending"]["time"] <= trade_after:
            s["pending"] = None
    events = _events()
    rows = [
        _checked(b, size)
        for b in bars
        if b.get("closed") is True and b["end"] <= now and (s["lastTime"] is None or b["t"] > s["lastTime"])
    ]
    for idx, b in enumerate(rows):
        if s["lastTime"] is not None and b["t"] <= s["lastTime"]:
            raise ValueError("K 线时间须严格递增。")
        connected = s["lastEnd"] is None or s["lastEnd"] == b["t"]
        if not connected:
            s["pending"] = None
            previous_day = datetime.fromtimestamp(s["lastTime"] / 1000, NY).date()
            next_day = datetime.fromtimestamp(b["t"] / 1000, NY).date()
            if currency != "USD" or not 1 <= (next_day - previous_day).days <= 7:
                s["window"], s["previousBias"] = [], None
        if mode == "replay":
            _insolvent(s, b["o"], b["t"], events, gap=True)
            if s["pending"]:
                _fill(s, s["pending"], b["o"], b["t"], events)
            _insolvent(s, b["h"], b["end"], events)
            _mark(s, b["c"], b["end"])
        history = s["window"]
        if strategy_profile == "baseline":
            latest, atr = _assessment(history, b, confirm_factors)
        else:
            latest, atr = _candidate_assessment(history, b, strategy_profile)
        direction = latest["direction"]
        pos = s["position"]
        exit_reasons = _exit_reasons(pos, b, history) if pos else []
        if exit_reasons:
            signal = dict(latest, type="exit", direction=pos["direction"], reasons=exit_reasons)
        elif direction != "neutral" and not pos:
            action = "entry" if currency == "USDT" and (market == "perp" or direction == "long") else "watch"
            signal = dict(latest, type=action) if action == "entry" or s["previousBias"] != direction else None
        else:
            signal = None
        eligible = b["end"] > s["tradeAfter"]
        if mode == "forward":
            eligible = eligible and idx == len(rows) - 1 and 0 <= now - b["end"] <= MAX_AGE
            s["pending"] = None
        if signal and (eligible or (currency == "USD" and mode == "replay")):
            events["signals"].append(signal)
            if signal["type"] != "watch" and (pos or s["cash"] > 0):
                s["pending"] = dict(signal, atr=atr, observedAt=now if mode == "forward" else b["end"])
        s.update(
            window=(history + [b])[-window_size:],
            lastTime=b["t"],
            lastEnd=b["end"],
            previousBias=direction,
            latest=signal if signal and eligible else latest,
        )
    return _result(s, events)


def execute_pending(state, price, ts, *, now):
    """Forward-only: fill once at a fresh quote observed at/after the signal, then mark."""
    s = copy.deepcopy(state)
    if s["mode"] != "forward" or s["currency"] != "USDT":
        raise ValueError("仅支持 USDT 前向模拟账户。")
    events = _events()
    p = s["pending"]
    if p and now - p["time"] > MAX_AGE:
        s["pending"] = p = None
    if (
        type(price) not in (int, float)
        or not math.isfinite(price)
        or price <= 0
        or type(ts) is not int
        or not 0 <= now - ts <= MAX_AGE
        or (s["markTime"] is not None and ts <= s["markTime"])
    ):
        return _result(s, events)
    if not _insolvent(s, price, ts, events, gap=True) and p and ts >= max(p["time"], p["observedAt"]):
        _fill(s, p, price, ts, events)
    else:
        _mark(s, price, ts)
    return _result(s, events)
