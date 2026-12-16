"""Causal long setups and annual, trailing-only selection for offline research."""
from math import isfinite

from . import cycle, refinement
from .dual_gate import MIN_TRADES
from .timing import FIVE, FIFTEEN, MINUTE

LABELS = dict(fast="一小时突破", pulse="低波动突破", quiet="低波动放量",
              volume="放量突破", baseline="第三轮盘中保护")
SHOCKS = ("fee", "delay", "reverse")


def longs(rows, fast, medium, *, delay=FIVE):
    """Build each order from a completed candle and strictly earlier price/volume windows."""
    if type(delay) is not int or delay < FIVE or delay % FIVE or len(rows) != len(fast):
        raise ValueError("参考数据须滞后完整的 5 分钟线，行情与指标须配对。")
    if any(r["time"] % FIFTEEN or (i and r["time"] <= medium[i-1]["time"]) for i, r in enumerate(medium)):
        raise ValueError("15 分钟指标时间错位。")
    trend = {r["time"]: r for r in medium}
    orders = {k: [] for k in LABELS if k != "baseline"}
    for i, bar in enumerate(rows):
        t = bar["end"]
        if (bar["closed"] is not True or t % FIVE or t != bar["t"] + FIVE
                or fast[i]["time"] != t or (i and bar["t"] != rows[i-1]["end"])):
            raise ValueError("需要连续已收盘的 5 分钟线与同时点指标。")
        j = i - delay // FIVE
        if j < 576:  # Both coins need 48h of history for cycle.aligned.
            continue
        price, before = rows[j]["c"], rows[j-12]["c"]
        hour, half_day = price / before - 1, price / rows[j-144]["c"] - 1
        if hour < .02 and half_day < .04:
            continue
        current = trend.get(t - t % FIFTEEN)
        prior = rows[j-12]["end"]
        earlier = trend.get(prior - prior % FIFTEEN)
        if not current:
            continue
        close, ma5, ma20, atr = bar["c"], fast[i]["maFast"], current["maSlow"], current["atr"]
        if any(v is None or not isfinite(v) or v <= 0 for v in (ma5, ma20, atr)):
            continue
        if close <= ma5 or close - ma20 <= 3 * atr:
            continue
        volatility = earlier["atr"] / before if earlier and earlier["atr"] else None
        prior_volume = sum(b["v"] for b in rows[j-299:j-11])
        hourly_volume = sum(b["v"] for b in rows[j-11:j+1])
        multiple = 24 * hourly_volume / prior_volume if prior_volume > 0 else None
        reasons = [f"截至信号前 {delay//MINUTE} 分钟，1 小时涨幅 {hour:+.2%}、12 小时涨幅 {half_day:+.2%}。",
                   f"5 分钟收盘 {close:.8g} 高于 ABU MA5 {ma5:.8g}，比已完成的 15 分钟 MA20 "
                   f"{ma20:.8g} 高 {(close-ma20)/atr:.2f} 倍 ATR14。",
                   f"下一根 5 分钟内首次触及 {bar['h']:.8g} 做多，过期作废。"
                   f"止损距离取 4 倍 ATR14（{atr:.8g}）和入场价 1.2% 中较大值，最多持有 24 小时。"]
        event = dict(time=t, t=bar["t"], level=bar["h"], price=close, atr=atr, score=1, direction="long")
        if hour >= .02:
            fast_why = reasons + ["1 小时内涨幅达到 2% 门槛。"]
            orders["fast"].append(dict(event, reasons=fast_why))
            if volatility is not None and 0 < volatility < .0045:
                orders["pulse"].append(dict(event, reasons=fast_why + [
                    f"涨幅观察开始时，已完成 15 分钟 ATR14 占当时价格的 {volatility:.3%}，低于 0.45%。"]))
        if multiple is not None and multiple >= 2:
            volume_why = reasons + [f"最近 1 小时均量为此前 24 小时均量的 {multiple:.2f} 倍，达到 2 倍门槛。"]
            orders["volume"].append(dict(event, reasons=volume_why))
            if volatility is not None and 0 < volatility < .003:
                orders["quiet"].append(dict(event, reasons=volume_why + [
                    f"放量前，已完成 15 分钟 ATR14 占当时价格的 {volatility:.3%}，低于 0.30%。"]))
    return orders


def books(five, fast, medium, interest, *, delay=FIVE):
    # Empty snapshots allow both symbols' price-only controls, with no OI entries.
    if interest is not None and set(interest) != set(five):
        raise ValueError("多空组需要两币的持仓量历史。")
    volumes = interest if interest is not None else {s: {} for s in five}
    previous = refinement.books(five, fast, medium, volumes, delay=delay)["lock"]
    shorts = {s: [p for p in orders if p["direction"] == "short"] for s, orders in previous.items()}
    new = {s: longs(five[s], fast[s], medium[s], delay=delay) for s in five}
    result = {}
    for name in LABELS:
        if name == "baseline":
            result[name] = previous
            continue
        buy = cycle.aligned({s: new[s][name] for s in five}, five, delay=delay)
        result[name] = {s: sorted(buy[s] + shorts[s], key=lambda p: p["time"]) for s in five}
    return result


def floor(row, stress):
    return min(row["withoutBest"], *(stress[key]["netPnl"] for key in SHOCKS))


def select(year, history):
    years = list(range(year-3, year))
    if any(y not in history or history[y]["year"] != y for y in years):
        raise ValueError("年度筛选缺少前三年完整记录。")
    scores, counts = {}, {}
    for key in LABELS:
        rows = [history[y]["variants"][key] for y in years]
        counts[key] = sum(row["byDirection"]["long"]["trades"] for row in rows)
        scores[key] = sum(floor(row, history[y]["stresses"][key]) for row, y in zip(rows, years)) / 3
    eligible = [k for k in LABELS if counts[k] >= MIN_TRADES]
    if not eligible or not all(map(isfinite, scores.values())):
        raise ValueError("没有足够的多单样本或评分无效。")
    return dict(years=years, scores=scores, counts=counts, selected=max(eligible, key=scores.get))
