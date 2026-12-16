"""Offline opportunity-led replays. Count completed positions, never target a trade count."""
import argparse
import json
import os
from decimal import Decimal
from pathlib import Path

import numpy as np

from . import execution as ex, execution_study, shock_entry
from .timing import FIVE, MINUTE

DAY = 1440 * MINUTE
LABELS = dict(previous="上轮只做多", cooldown="仅缩短冷却", mirror="放量突破双向",
              volume="放宽成交量", volatility="放宽波动限制", adaptive="波动自适应",
              intraday="短线放量 6 小时", wide="短线放量 24 小时",
              rebound="急跌反弹", combined="多头突破与急跌反弹")
LABELS.update(flat="多窗口 2/2/2", scaled="多窗口 1/2/4", multi="多窗口 2/2/4")
WINDOWS = (2022, 2023, 2024, 202526, 2020, 2021)
CASES = ("base", "nextOpen", "allShock")


def calendar(trades, start, end):
    """Retrospective UTC entry-day histogram, including inactive days."""
    if start % DAY or end % DAY or end <= start:
        raise ValueError("交易日历要求完整的 UTC 日期。")
    daily = [0] * ((end-start)//DAY)
    for t in trades:
        if not start <= t["entry"] < t["exit"] <= end:
            raise ValueError("开平仓时间不在复核窗口内。")
        daily[(t["entry"]-start)//DAY] += 1
    zero, one = daily.count(0), daily.count(1)
    return dict(daily=daily, average=len(trades)/len(daily), zero=zero, one=one,
                multiple=len(daily)-zero-one, peak=max(daily))


def signals(origin, values, trend, lag, *, recovery_only=False):
    """Completed 5m candles, time-aligned 15m factors and lagged volume windows."""
    high, low, close, volume, ma5, other = values
    ma20, atr = trend
    lags = (0, 10) if recovery_only else (5, 15)
    if origin % (3*FIVE) or lag not in lags or len(close) != 3*len(atr):
        raise ValueError("行情与指标的时间边界不匹配。")
    # i and j are 5m close indices. The 15m index only advances every third close.
    i = np.arange(576 + lag//5, len(close))
    j = i - lag//5
    current, prior = (i+1)//3 - 1, (j-12+1)//3 - 1
    now, start = close[i], close[j-12]
    distance, before = atr[current], atr[prior]
    sums = np.r_[0., np.cumsum(volume)]
    hour = sums[j+1] - sums[j-11]
    day = sums[j-11] - sums[j-299]
    valid = np.isfinite(distance) & (distance > 0)
    quiet = (before > 0) & (before / start < .0045)
    pulse = (day > 0) & (24*hour >= 2*day)
    result = {"recovery": []} if recovery_only else {k: [] for k in LABELS}

    def add(name, mask, direction, trigger, source):
        for index in np.flatnonzero(mask & valid):
            t = origin + (int(i[index])+1)*FIVE
            result[name].append(dict(time=t, direction=direction, price=float(now[index]),
                                     level=float(trigger[index]), atr=float(distance[index]),
                                     score=2 if source == "breakout" else 1, source=source))

    for sign in (1, -1):
        side = "long" if sign == 1 else "short"
        level = high[i] if sign == 1 else low[i]
        move48 = sign*(close[j]-close[j-576])
        peer = sign*(other[j]-other[j-576]) > 0
        trend_match = peer & ((move48 <= 0) if recovery_only else (move48 > 0))
        aligned = sign*(now-ma5[i]) > 0
        stretch = sign*(now-ma20[current])
        setup = valid & trend_match & aligned & (stretch > 3*distance)
        change = sign*(close[j]/start-1)
        normal = setup & quiet & pulse & (change >= .02)
        # Reference periods are independent, and each volume baseline ends
        # strictly before its own impulse window starts.
        def surge(span, minimum):
            first = j-span
            base = sums[first+1] - sums[first-287]
            recent = sums[j+1] - sums[first+1]
            prior_atr = atr[(first+1)//3-1]
            return (setup & (base > 0) & (recent * (288//span) >= 2*base)
                    & (prior_atr > 0) & (prior_atr / close[first] < .0045)
                    & (sign*(close[j]/close[first]-1) >= minimum))

        quarter, four = surge(3, .02), surge(48, .04)
        if recovery_only:
            add("recovery", normal | quarter | four, side, level, "recovery")
            continue
        add("flat", normal | quarter | surge(48, .02), side, level, "breakout")
        add("scaled", normal | surge(3, .01) | four, side, level, "breakout")
        add("multi", normal | quarter | four, side, level, "breakout")
        if sign == 1:
            add("previous", normal, side, level, "breakout")
        add("mirror", normal, side, level, "breakout")
        add("volume", setup & quiet & (change >= .02) & (day > 0) & (24*hour >= day),
            side, level, "breakout")
        add("volatility", setup & pulse & (change >= .02), side, level, "breakout")
        move = sign*(close[j]-start)
        add("adaptive", setup & quiet & pulse & (change >= .009) & (move >= 3*before),
            side, level, "breakout")
        fast = (aligned & (stretch > 1.5*distance) & (day > 0) & (24*hour >= 1.5*day)
                & (change > .006) & (before > 0) & (move > 2*before))
        add("intraday", fast, side, level, "breakout")
    if recovery_only:
        return result
    shock = shock_entry.selloff(high[i], low[i], now, close[i-3])
    add("rebound", shock, "long", now*1.001, "rebound")
    result["cooldown"] = result["previous"]
    result["wide"] = result["intraday"]
    result["combined"] = result["previous"] + result["rebound"]
    return result


def aligned(five, fast, medium):
    """Build shared inputs once, preserving the ABU close-time checks."""
    for symbol, rows in five.items():
        other = five["BTC" if symbol == "ETH" else "ETH"]
        if ([r["end"] for r in rows] != [a["time"] for a in fast[symbol]]
                or [r["end"] for r in rows[2::3]] != [a["time"] for a in medium[symbol]]
                or [r["end"] for r in rows] != [a["end"] for a in other]):
            raise ValueError("开仓信号需要完全对齐的双币与 ABU 指标。")
        values = np.array([[r[name] for r in rows] for name in ("h", "l", "c", "v")] +
                          [[r["maFast"] for r in fast[symbol]], [r["c"] for r in other]], dtype=float)
        trend = np.array([[r[name] for r in medium[symbol]] for name in ("maSlow", "atr")], dtype=float)
        yield symbol, rows[0]["t"], values, trend


def books(five, fast, medium):
    result = {5: {}, 15: {}}
    for symbol, origin, values, trend in aligned(five, fast, medium):
        for lag in result:
            result[lag][symbol] = signals(origin, values, trend, lag)
    return result


def evaluate(market, candidates, name, case, risk):
    lag = 15 if case == "allShock" else 5
    orders = {s: events[name] for s, events in candidates[lag].items()}
    cooldown = ex.COOLDOWN if name == "previous" else 60*MINUTE
    hold = 360 if name == "intraday" else ex.HOLD
    try:
        r = ex.replay(market, orders, "floor", case, allow_shorts=True,
                      cooldown=cooldown, hold=hold, risk=risk)
    except ex.MissingMark as exc:
        # A missing mark invalidates the entire account, not just the affected fill.
        return dict(unavailable=str(exc))
    r["calendar"] = calendar(r["trades"], market.start, market.end)
    return r


def study(market, candidates):
    window = dict(start=market.start, end=market.end, runs={})
    for size, risk in (("risk", Decimal(".01")), ("fixed", None)):
        results = window["runs"][size] = {}
        for name in LABELS:
            results[name] = {k: evaluate(market, candidates, name, k, risk) for k in CASES}
    return window


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请配置 ABU_LEGACY_PYTHON。")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for year in WINDOWS:
        market, candidates = execution_study.load(args.external_dir, year, args.legacy_python,
                                                  build_books=books)
        result = study(execution_study.review_market(year, market), candidates)
        path = args.output_dir / f"opportunity-{year}.json"
        path.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        print(year, path, flush=True)


if __name__ == "__main__":
    main()
