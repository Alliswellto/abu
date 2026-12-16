"""Four independent ETH perpetual screens, restricted to 2021–24 UTC."""
from collections import Counter
from dataclasses import replace
from decimal import Decimal as D
from math import fsum

import numpy as np

from . import execution as ex, four_year_study, monthly, opportunity_study, stop_study

START, END = map(four_year_study.stamp, ("2021-01-01", "2025-01-01"))
LABELS = dict(pull="突破后回踩", box="箱体放量突破", fade="急涨跌假突破", range="48 小时区间假突破")
CASES = ("base", "allShock")


def _return_zone(w, anchors, direction, sign, favorable, close, j):
    """A price path, independent of fills. No re-entry until after the first target bar."""
    zone = np.zeros(len(j), dtype=bool)
    for event in anchors:
        if event["direction"] != direction or not w.start <= event["time"] < w.end:
            continue
        k = w.index(event["time"])//5
        level, atr = event["level"], event["atr"]
        end = min(k+288, len(close))
        if k+1 >= end or favorable[k] < sign*level:
            continue
        target = sign*level + max(3*atr, .009*level)
        hit = np.flatnonzero(favorable[k+1:end] >= target)
        if hit.size:
            a, b = np.searchsorted(j, [k+2+hit[0], end])
            zone[a:b] |= np.abs(close[j[a:b]]-level) <= atr
    return zone


def _peak(series, length, ends):
    return np.lib.stride_tricks.sliding_window_view(series, length).max(axis=1)[ends-length+1]


def _books(w, values, trend, case):
    high, low, c, v, fast, btc = values
    slow, atr = trend
    # i is a completed 5m bar. Lag references by 5/15 min, except the box's 0/10.
    i = np.arange(w.index(w.start)//5-1, len(c)-1)
    j = i - (3 if case == "allShock" else 1)
    q = (i+1)//3-1
    distance = atr[q]
    vol = np.r_[0., np.cumsum(v)]
    anchors = opportunity_study.signals(w.origin, values, trend, 15 if case == "allShock" else 5)["multi"]
    books = {key: [] for key in LABELS}

    # Previous 48h channel, excluding the bar that pierces the edge.
    hi, lo = _peak(high, 576, j), -_peak(-low, 576, j)
    mid, width = (hi+lo)/2, hi-lo
    quiet = (np.abs(c[j]-c[j-576]) < width/3) & (width > .035*mid)

    for s, side, trigger, adverse, edge in ((1, "long", high, low, lo), (-1, "short", low, high, hi)):
        def emit(key, mask):
            last = -12
            for z in np.flatnonzero(mask & (distance > 0)):
                k = int(i[z])
                if key == "fade" and k < last+12:
                    continue
                last = k
                e = dict(time=w.stamp(5*(k+1)), direction=side, level=float(trigger[k]),
                         atr=float(distance[z]), price=float(c[k]), score=1, source=key)
                if key == "range":
                    e.update(stop=float(adverse[k]-s*distance[z]), target=float(mid[z]))
                books[key].append(e)

        aligned = s*(c[i]-fast[i]) > 0
        # Reclaim the fast average with three ATR of room to a previous 4h close.
        zone = _return_zone(w, anchors, side, s, s*trigger, c, j)
        same = (s*(c[j]-c[j-576]) > 0) & (s*(btc[j]-btc[j-576]) > 0)
        room = (_peak(s*c, 48, j)-s*trigger[i] >= 3*distance) & (1.5*distance >= .006*trigger[i])
        emit("pull", zone & same & room & aligned & (s*(c[i-1]-fast[i-1]) <= 0))

        # Box F: prior 12h consolidation, then a 4h move on double normal volume.
        b, k = j+1, j+1-48
        upper, lower = _peak(high, 144, k), -_peak(-low, 144, k)
        band = upper/lower-1
        base = (vol[k+1]-vol[k-287])/288
        impulse = (vol[b+1]-vol[k+1])/48
        boundary = upper if s == 1 else lower
        broke = (s*(c[b]-boundary) > 0) & (s*(c[i]-boundary) > 0) & (s*(c[b]/c[k]-1) >= .03)
        follows = (s*(btc[b]-btc[b-576]) > 0) & (s*(c[b]-c[b-576]) > 0)
        emit("box", (band >= .008) & (band <= .025) & (base > 0) & (impulse >= 2*base)
             & broke & follows & aligned & (s*(c[i]-slow[q]) > 0))

        # Fade a failed 4h breakout after a 15m volume spike. One attempt per hour per side.
        before = atr[(j-11)//3-1]
        peak, prior = _peak(-s*adverse, 3, j), _peak(-s*adverse, 48, j-3)
        volume = vol[j-2]-vol[j-290]
        burst = (volume > 0) & ((vol[j+1]-vol[j-2])*96 >= 3*volume)
        shock = peak+s*c[j-12] >= np.maximum(.02*c[j-12], 4*before)
        emit("fade", burst & shock & aligned & (before > 0) & (peak+s*c[i] >= before)
             & (peak > prior) & (-s*c[i] < prior))

        emit("range", quiet & aligned & (s*(adverse[i]-edge) < 0) & (s*(c[i]-edge) > 0)
             & (s*(mid-trigger[i]) >= .012*trigger[i]))

    counts = Counter(e["time"] for e in books["fade"])
    books["fade"] = [e for e in books["fade"] if counts[e["time"]] == 1]
    return {k: sorted(events, key=lambda e: e["time"]) for k, events in books.items()}


def _levels(symbol, e, index, ref, fee):
    side = 1 if e["direction"] == "long" else -1
    risk, room = side*(ref-e["stop"]), side*(e["target"]-ref)
    if not 0 < risk < .08*ref or room < max(risk+.008*ref, .012*ref):
        return False, None
    return True, (D(str(e["stop"])), D(str(e["target"])))


def _policy(symbol, e):
    if symbol != "ETH":
        raise ValueError("仅允许 ETH。")
    channel = e["source"] == "range"
    hours = 12 if channel else 72 if e["source"] == "box" and e["direction"] == "short" else 24
    return hours*60, ex.Management(reinvest=True, quarters=4 if channel else 2), D(".015")


def _summary(key, case, result):
    row = dict(key=key, label=LABELS[key], case=case, passed=False)
    if "unavailable" in result:
        return dict(row, unavailable=result["unavailable"])
    trades = result["trades"]
    row.update({k: result[k] for k in ("n", "wins", "net", "dd", "liquidations")})
    row.update({k: fsum(t[k] for t in trades) for k in ("fees", "slip", "funded")})
    row["gross"] = row["net"]+row["fees"]+row["slip"]-row["funded"]
    row["activeDays"] = len({t["entry"]//monthly.DAY for t in trades})
    wins = sorted((t["net"] for t in trades if t["net"] > 0), reverse=True)
    row["w3"] = fsum(wins[3:]) + fsum(t["net"] for t in trades if t["net"] < 0)
    return row


def screen(market, data):
    """Discard all later data before computing signals or replaying a position."""
    if market.end < END or market.index(START) < 580*5:
        raise ValueError("需要覆盖开发期且有至少 580 根五分钟预热数据。")
    n = market.index(END)
    coin = market.coins["ETH"]
    clipped = replace(coin, bars=coin.bars[:, :n], marks=coin.marks[:, :n],
                      funding={i: v for i, v in coin.funding.items() if i < n})
    w = replace(market, start=START, end=END, coins={"ETH": clipped})
    values, trend = data["ETH"]
    values, trend = values[:, :n//5], trend[:, :n//15]
    if (values.shape != (6, n//5) or trend.shape != (2, n//15)
            or clipped.bars.shape != (5, n) or clipped.marks.shape != (4, n)):
        raise ValueError("开发期 ETH 行情或指标长度不符。")
    groups = {k: [] for k in LABELS}
    for case in CASES:
        for key, events in _books(w, values, trend, case).items():
            result = stop_study.simulate(w, {"ETH": events}, case, "original", order_policy=_policy,
                                         entry_levels=_levels if key == "range" else None)
            groups[key].append(_summary(key, case, result))
    for rows in groups.values():
        passed = all("unavailable" not in r and min(r["net"], r["w3"]) > 0 and not r["liquidations"]
                     for r in rows)
        for row in rows:
            row["passed"] = passed
    return [r for rows in groups.values() for r in rows]
