"""Shared causal setups for the intrabar research view and the offline USDT simulation."""
import json
import logging
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from .dual_strategy import FIVE, MINUTE
from .native_factors import legacy_job
from .strategy import ROUND_TRIP_COST

FIFTEEN = 3 * FIVE
FOUR_HOURS = 240 * MINUTE


def aggregate(bars, period):
    """Group closed UTC five-minute bars, omitting partial leading/trailing groups."""
    if period not in (FIFTEEN, FOUR_HOURS):
        raise ValueError("聚合周期不受支持。")
    if not bars:
        return []
    for i, b in enumerate(bars):
        if (b["t"] % FIVE or b["end"] != b["t"] + FIVE or b["closed"] is not True
                or (i and bars[i-1]["end"] != b["t"])):
            raise ValueError("需要连续的已收盘 5 分钟线。")
    size = period // FIVE
    offset = (-bars[0]["t"] % period) // FIVE
    result = []
    for i in range(offset, len(bars)-size+1, size):
        group = bars[i:i+size]
        result.append(dict(t=group[0]["t"], end=group[-1]["end"], closed=True,
                           o=group[0]["o"], h=max(b["h"] for b in group),
                           l=min(b["l"] for b in group), c=group[-1]["c"], v=sum(b["v"] for b in group)))
    return result


def indicators(series, period, executable, *, timeout=240):
    data = legacy_job("_factor_legacy", dict(series=series, periodMs=period, indicatorsOnly=period != FOUR_HOURS),
                      executable, timeout)
    for key, bars in series.items():
        if [r["time"] for r in data["series"][key]] != [b["end"] for b in bars]:
            raise ValueError("原版因子和行情的时间边界不一致。")
    return data


def setups(five, short_rows, trend_rows):
    """Calculate next-window levels before reading the first tick of that window."""
    trends = {r["time"]: r for r in trend_rows}
    for i in range(19, len(five)):
        bar, row = five[i], short_rows[i]
        t = bar["end"]
        trend_end = t - t % FIFTEEN
        trend, previous = trends.get(trend_end), trends.get(trend_end - 3*FIFTEEN)
        if not trend or not previous:
            continue
        fast, slow, last = trend["maFast"], trend["maSlow"], previous["maSlow"]
        atr, trend_atr = row["atr"], trend["atr"]
        if not all(v is not None and v > 0 for v in (fast, slow, last, atr, trend_atr)):
            continue
        direction = "long" if fast > slow > last else "short" if fast < slow < last else None
        if not direction or atr/bar["c"] < ROUND_TRIP_COST:
            continue
        prior = five[i-19:i+1]
        up = direction == "long"
        level = max(b["h"] for b in prior) if up else min(b["l"] for b in prior)
        reasons = [f"15 分钟 MA5 {fast:.7g}，MA20 从三根前 {last:.7g} 变到 {slow:.7g}。",
                   f"5 分钟 ATR14 为 {atr:.6g}，占收盘价 {100*atr/bar['c']:.2f}%，达到成本筛选线。",
                   f"未来 5 分钟内首次触及前 20 根{'最高' if up else '最低'}价 {level:.8g}。"]
        yield dict(t=t-FIVE, time=t, validUntil=t+FIVE, trendEnd=trend_end, direction=direction, score=1,
                   price=bar["c"], level=level, atr=atr, trendAtr=trend_atr, reasons=reasons)


def touched(point, bar, *, close=False):
    if bar["t"] != point["time"] or bar["end"] != point["validUntil"]:
        return False
    up = point["direction"] == "long"
    value = bar["c"] if close else bar["h" if up else "l"]
    return value >= point["level"] if up else value <= point["level"]


def confirmation(point, bar):
    if bar["closed"] is not True or not touched(point, bar, close=True):
        return None
    return dict(point, t=bar["t"], time=bar["end"], price=bar["c"],
                reasons=point["reasons"] + [f"等到 5 分钟收盘仍满足突破，收盘价 {bar['c']:.8g}。"])


def _disabled(note, in_scope=True):
    return dict(timing=dict(inScope=in_scope, available=False, note=note, plan=None),
                signals=[], diagnostics=[], evaluation=None, latest=None)


@lru_cache(maxsize=4)
def _observations(executable, closed_json):
    five = json.loads(closed_json)
    bars15 = aggregate(five, FIFTEEN)
    with ThreadPoolExecutor(max_workers=2) as pool:
        fast = pool.submit(indicators, {"view":five}, FIVE, executable, timeout=8)
        slow = pool.submit(indicators, {"view":bars15}, FIFTEEN, executable, timeout=8)
        rows = fast.result()["series"]["view"]
        trend = slow.result()["series"]["view"]
    by_start = {b["t"]:b for b in five}
    signals, plan = [], None
    for event in setups(five, rows, trend):
        t = event["time"]
        if t == five[-1]["end"]:
            plan = event
        elif touched(event, by_start[t]):
            signals.append(dict(type="watch", t=t, time=t, direction=event["direction"],
                                price=event["level"], reasons=event["reasons"]))
    last = rows[-1]
    difference = trend[-1]["maFast"] - trend[-1]["maSlow"]
    bias = "偏多" if difference > 0 else "偏空" if difference < 0 else "持平"
    ratio = last["atr"]/five[-1]["c"]
    block = (f"5 分钟波幅占比 {100*ratio:.3f}%，低于假设的往返成本 {100*ROUND_TRIP_COST:.2f}%。"
             if ratio < ROUND_TRIP_COST else "15 分钟均线方向和斜率未同时确认。")
    note = f"15 分钟均线{bias}。{block}" if not plan else "本窗口的触发价由已收盘行情预先计算。"
    return dict(timing=dict(inScope=True, available=True, note=note, plan=plan),
                signals=signals, diagnostics=[], evaluation=None, latest=None)


def chart(bars, key, fetched_at):
    if key[0] not in ("BTC","ETH") or key[1:] != ("okx","perp","5m"):
        return _disabled("盘中研究仅支持 OKX 的 BTC 或 ETH 永续 5 分钟图。", False)
    executable = os.environ.get("ABU_LEGACY_PYTHON")
    if not executable:
        return _disabled("原版 ABU 环境未配置。可在策略实验室查看已归档结果。")
    if len(bars) < 76:
        return _disabled("连续收盘行情不足，暂无法建立 15 分钟趋势。")
    open_bar = bars[-1]
    if (open_bar["closed"] is not False or not open_bar["t"] <= fetched_at < open_bar["end"]
            or open_bar["end"] - open_bar["t"] != FIVE or bars[-2]["end"] != open_bar["t"]):
        return _disabled("当前行情与五分钟窗口不一致，刷新后再核对。")
    try:
        return _observations(executable,json.dumps(bars[:-1],allow_nan=False))
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        logging.getLogger(__name__).warning("ABU intrabar study unavailable for %s: %s", key, exc)
        return _disabled("行情有缺口或原版指标暂不可用，触价标记已停用。")
