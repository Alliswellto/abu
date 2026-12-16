"""Five-minute touch setups using only completed bars and lagged USD-M interest."""
from math import isfinite

from . import contract_replay as engine
from .dual_strategy import MINUTE, SIGNS
from .timing import FIVE, FIFTEEN
from .timing_study import RISK

HOUR = 12 * FIVE
COOLDOWN = 12 * HOUR
# Hours, minimum price move (bp), signed interest threshold (bp).
WINDOWS = ((24, 500, -600), (12, 400, 500), (1, 200, 250))
LABELS = dict(cycle="增仓延续与减仓反转", control="只看价格与均线", build="仅增仓延续", unwind="仅减仓反转")


def _candidates(rows, index, fast, slow, interest, delay):
    """Point-in-time observations. Missing endpoints never borrow later snapshots."""
    bar = rows[index]
    close, stamp = bar["c"], bar["end"]
    ma5, ma20, atr = fast["maFast"], slow["maSlow"], slow["atr"]
    if any(x is None or not isfinite(x) or x <= 0 for x in (ma5, ma20, atr)):
        return
    last = index - delay // FIVE
    for hours, move, limit in WINDOWS:
        first = last - hours * HOUR // FIVE
        if first < 0:
            continue
        price, prior = rows[last]["c"], rows[first]["c"]
        if abs(price - prior) * 10000 < move * prior:
            continue
        change = 1 if price > prior else -1
        side = change if limit > 0 else -change
        if side * (close - ma5) <= 0 or change * (close - ma20) <= 0:
            continue
        level = bar["h" if side > 0 else "l"]
        why = [f"采用 {delay // MINUTE} 分钟前的数据，过去 {hours} 小时价格变化 {price/prior-1:+.2%}。",
               f"5 分钟收盘 {close:.8g}，ABU 5 分钟 MA5 为 {ma5:.8g}，15 分钟 MA20 为 {ma20:.8g}。",
               f"下一根 5 分钟内首次触及{'高' if side > 0 else '低'}点 {level:.8g}，过期作废。",
               f"15 分钟 ATR14 为 {atr:.7g}，止损距离取其 4 倍且至少为入场参考价的 1.2%，最多持有 24 小时。"]
        event = dict(time=stamp, t=bar["t"], level=level, price=close, atr=atr, score=1,
                     direction="long" if side > 0 else "short", reasons=why)
        yield "control", event
        a, b = interest.get(rows[first]["end"]), interest.get(rows[last]["end"])
        if not all(x is not None and isfinite(x) and x > 0 for x in (a, b)):
            continue
        if (1 if limit > 0 else -1) * (b - a) * 10000 < abs(limit) * a:
            continue
        kind = "build" if limit > 0 else "unwind"
        detail = (f"同期未平仓量从 {a:.8g} 变为 {b:.8g}，变化 {b/a-1:+.2%}，"
                  + ("增仓后顺向跟随。" if limit > 0 else "减仓后等待价格反转。"))
        yield kind, dict(event, reasons=[why[0], detail, *why[1:]])


def events(rows, fast, medium, interest, *, delay=FIVE):
    """One signal per symbol and bar in each independent study arm."""
    if type(delay) is not int or delay < FIVE or delay % FIVE or len(rows) != len(fast):
        raise ValueError("持仓量必须至少滞后一根完整 5 分钟线，价格与指标须配对。")
    if any(r["time"] % FIFTEEN or (i and medium[i-1]["time"] >= r["time"])
           for i, r in enumerate(medium)):
        raise ValueError("15 分钟指标须对齐且有序。")
    trend = {r["time"]: r for r in medium}
    groups = {key: [] for key in LABELS}
    for i, (bar, quick) in enumerate(zip(rows, fast)):
        stamp = bar["end"]
        if (bar["closed"] is not True or stamp % FIVE or stamp != bar["t"] + FIVE
                or quick["time"] != stamp or (i and bar["t"] != rows[i-1]["end"])):
            raise ValueError("需要连续的已收盘 5 分钟线和同时点的 ABU 指标。")
        slow = trend.get(stamp - stamp % FIFTEEN)
        if slow is None:
            continue
        selected = {}
        for kind, candidate in _candidates(rows, i, quick, slow, interest, delay):
            # Longest window first. A disagreement suppresses the combined order.
            for book in ((kind,) if kind == "control" else (kind, "cycle")):
                old = selected.setdefault(book, candidate)
                if old and old["direction"] != candidate["direction"]:
                    selected[book] = None
        for book, order in selected.items():
            if order is not None:
                groups[book].append(order)
    return groups


def replay(market, orders, *, fee_rate=engine.FEE_RATE, early_exits=None, short_guard=False, profit_lock=False):
    return engine._replay_prepared(market, orders, timing="cycle", swing=True,
                                   risk_pct=RISK, cooldown_ms=COOLDOWN, fee_rate=fee_rate,
                                   early_exits=early_exits, short_guard=short_guard, profit_lock=profit_lock)


def aligned(orders, five, *, delay=FIVE):
    """Filter candidates before replay. No decision can depend on an actual fill."""
    if set(five) != {"BTC", "ETH"} or set(orders) != set(five) or not all(five.values()):
        raise ValueError("双币同向需要 BTC 和 ETH 的历史行情与信号。")
    if type(delay) is not int or delay < FIVE or delay % FIVE:
        raise ValueError("双币比较须使用滞后的 5 分钟收盘。")

    def change(bars, stamp):
        end = (stamp - bars[0]["end"]) // FIVE
        start = end - 48 * HOUR // FIVE
        if start < 0 or end >= len(bars):
            return None
        a, b = bars[start], bars[end]
        if (a["closed"] is not True or b["closed"] is not True or b["end"] != stamp
                or a["end"] != stamp - 48 * HOUR):
            return None
        return b["c"] / a["c"] - 1

    filtered = {s: [] for s in orders}
    for symbol, points in orders.items():
        for event in points:
            known = event["time"] - delay
            btc, eth = (change(five[s], known) for s in ("BTC", "ETH"))
            sign = SIGNS[event["direction"]]
            if btc is not None and eth is not None and min(sign * btc, sign * eth) > 0:
                reason = (f"以 {delay // MINUTE} 分钟前为终点，48 小时 BTC {btc:+.2%}、ETH {eth:+.2%}，"
                          "两币均与本次入场同向。")
                filtered[symbol].append(dict(event, reasons=[reason] + event["reasons"]))
    return filtered
