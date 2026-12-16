"""Exploratory BTC recovery after a 15-minute selloff. Offline touch replay only."""
from .timing import FIVE


def selloff(high, low, close, prior):
    """Only completed prices. Also accepts aligned NumPy price arrays."""
    return (high > low) & (100 * close <= 98 * prior) & (4 * (close - low) <= high - low)


def events(samples, five, fast, medium):
    """Reassess after each closed five-minute bar; a recovery order lasts one window.

    Only the current closed BTC bar and its predecessors are inputs. The 15m
    return rolls every 5m, so no unclosed 15m candle or other market is read.
    """
    result = {symbol: [] for symbol in samples}
    if "BTC" not in samples:
        return result
    bars, indicators = five["BTC"], fast["BTC"]
    if len(bars) != len(indicators):
        raise ValueError("BTC 5 分钟行情和指标数量不匹配。")
    for i, (bar, row) in enumerate(zip(bars, indicators)):
        stamp = bar["end"]
        if (bar["closed"] is not True or bar["t"] % FIVE or stamp != bar["t"] + FIVE
                or row["time"] != stamp or (i and bars[i-1]["end"] != bar["t"])):
            raise ValueError("需要连续已收盘的 BTC 5 分钟行情和对应指标。")
        atr = row["atr"]
        if i < 3 or atr is None or atr <= 0:
            continue
        close, low, high = bar["c"], bar["l"], bar["h"]
        prior = bars[i-3]["c"]
        if not selloff(high, low, close, prior):
            continue
        level = close * 1.001
        result["BTC"].append(dict(
            time=stamp, t=stamp-FIVE, validUntil=stamp+FIVE, direction="long", score=1,
            price=close, level=level, atr=atr,
            reasons=[f"BTC 最近 15 分钟从 {prior:.8g} 跌至 {close:.8g}，跌幅 {100*(prior-close)/prior:.2f}%。",
                     f"本根 5 分钟收盘位于高低区间的下方 {100*(close-low)/(high-low):.2f}%。",
                     f"下一根 5 分钟线内首次回升 0.10% 至 {level:.8g} 时尝试做多，逾时失效。",
                     f"5 分钟 ATR14 为 {atr:.8g}。"]))
    return result
