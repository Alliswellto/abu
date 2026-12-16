"""Read-only price-path diagnostics for completed single-wallet replay trades.

These are ex-post observations, including prices after an actual exit. They are
not additional fills or a strategy's achievable return. All times are UTC ms.
"""
from statistics import median

import numpy as np

from .timing import MINUTE


def _median(values):
    return median(values) if values else None


def _row(market, trade):
    t = trade
    symbol, direction = t["symbol"], t["direction"]
    side = {"long": 1, "short": -1}[direction]
    price, target, stop = map(float, (t["price"], t["target"], t["stop"]))
    long_hold = symbol == "ETH" and side < 0 and t.get("source") != "unwind"
    entry, exit_at = t["entry"], t["exit"]
    deadline = entry + (72 if long_hold else 24)*60*MINUTE
    until = min(deadline, market.end)
    if (entry % MINUTE or exit_at % MINUTE or not market.start <= entry < exit_at <= until
            or min(price, target, stop) <= 0 or side*(target-price) <= 0 or side*(price-stop) <= 0):
        raise ValueError("开平仓边界或原始价位与回放记录不符。")

    # Omit the entry candle. For an opening stamp of 10:00,
    # m15 uses 10:01 through 10:14, with its close observed at 10:15.
    start = entry + MINUTE
    bars = market.coins[symbol].bars[:, market.index(start):market.index(until)]
    if bars.shape[1] != (until-start)//MINUTE or not np.isfinite(bars).all():
        raise ValueError("交易路径缺少完整分钟数据。")
    op, high, low, close, volume = bars
    good, bad = (high, low) if side > 0 else (low, high)
    valid = volume > 0

    def bounds(a, b):
        return slice((a-start)//MINUTE, (b-start)//MINUTE)

    def first(mask, a, b):
        ix = bounds(a, b)
        hits = np.flatnonzero(mask[ix] & valid[ix])
        return a + int(hits[0])*MINUTE if hits.size else None

    def window(end):
        observed = min(end, until)
        ix = bounds(start, observed)
        usable = valid[ix]
        complete = end <= until
        move = None
        if complete and usable.size and usable[-1]:
            move = float(100*side*(close[ix][-1]-price)/price)
        mfe = mae = None
        if usable.any():
            mfe = max(0., float((side*(good[ix][usable]-price)).max())*100/price)
            mae = max(0., float((-side*(bad[ix][usable]-price)).max())*100/price)
        return dict(end=observed, truncated=not complete, closePct=move,
                    bars=int(usable.sum()), mfePct=mfe, maePct=mae,
                    targetAt=first(side*(good-target) >= 0, start, observed),
                    stopAt=first(side*(bad-stop) <= 0, start, observed))

    reason = t["reason"]
    row = {k: t[k] for k in ("symbol", "direction", "entry", "exit", "reason", "price",
                              "stop", "target", "net", "partAt")}
    row.update(deadline=deadline, until=until, truncated=until < deadline,
               m15=window(entry+15*MINUTE), m60=window(entry+60*MINUTE),
               max=window(deadline), postStop=None, runner=None)
    if reason in ("stop", "stop_gap"):
        # Regular exits are stamped at minute close. Gap exits are stamped
        # at minute open, so skip that entire candle as well.
        after = min(until, exit_at + (MINUTE if reason == "stop_gap" else 0))
        row["postStop"] = dict(start=after, end=until, truncated=until < deadline,
                               entryAt=first(side*(good-price) >= 0, after, until),
                               targetAt=first(side*(good-target) >= 0, after, until))

    if t["partAt"] is not None:
        # partAt is the end of the first target minute. The full candle in
        # which protection was hit cannot be credited to the remaining lot.
        part = t["partAt"]
        if part % MINUTE or not start <= part <= exit_at or not 0 < t["partQ"] < t["q"]:
            raise ValueError("减仓时间或数量与原始成交不符。")
        floor = reason in ("floor", "floor_gap")
        if not floor and reason not in ("timeout", "window_end"):
            raise ValueError("无法核对余仓的原始退出价。")
        end = exit_at - (MINUTE if reason == "floor" else 0)
        ix = bounds(part, end)
        favorable = side*good[ix][valid[ix]]
        # The original target itself is known to have traded. Use raw
        # market references on both ends so sliding costs are not double-counted.
        best = side*max(side*target, float(favorable.max()) if favorable.size else side*target)
        if reason == "floor_gap":
            last = float(op[(exit_at-start)//MINUTE])
        elif floor:
            last = price
        else:
            last = float(close[(exit_at-start)//MINUTE-1])
        back = first(side*(bad-price) <= 0, part, end+MINUTE if floor else end)
        if (back is not None) != floor or (floor and back != end):
            raise ValueError("余仓保护触价时间与成交明细不符。")
        left = float(t["q"])-float(t["partQ"])
        row["runner"] = dict(start=part, end=end, remaining=left, bestPrice=best,
                             exitReference=last, backToEntry=floor, backAt=back,
                             beyondTargetU=left*side*(best-target),
                             givebackU=left*max(0., side*(best-last)))
    return row


def _horizon(rows, name):
    paths = [r[name] for r in rows]
    observed = [v for v in paths if v["closePct"] is not None]
    moves = [v["closePct"] for v in observed]
    order = [(v["targetAt"], v["stopAt"]) for v in observed]
    return dict(targetFirst=sum(a is not None and (b is None or a < b) for a, b in order),
                stopFirst=sum(b is not None and (a is None or b < a) for a, b in order),
                sameMinute=sum(a is not None and a == b for a, b in order),
                n=len(observed), truncated=sum(v["truncated"] for v in paths),
                favorable=sum(x > 0 for x in moves), adverse=sum(x < 0 for x in moves),
                flat=moves.count(0.), target=sum(v["targetAt"] is not None for v in observed),
                stop=sum(v["stopAt"] is not None for v in observed),
                medianClosePct=_median(moves), medianMfePct=_median([v["mfePct"] for v in observed]),
                medianMaePct=_median([v["maePct"] for v in observed]))


def audit(market, trades):
    """Summarize completed replay rows without changing trades or market arrays.

    A horizon's n counts available, non-truncated closes. The path runs
    independently of actual exits. MFE and MAE are positive magnitudes in
    percent of executed entry price. A touch time is the minute's opening
    stamp, not a reconstructed intraminute instant. Stop counts include
    observed recoveries in a truncated window and report complete cases too.
    Runner giveback is gross price excursion, never incremental net P&L.
    """
    rows = [_row(market, trade) for trade in trades]
    s = {k: _horizon(rows, k) for k in ("m15", "m60", "max")}
    stopped = [r["postStop"] for r in rows if r["postStop"]]
    complete = [r for r in stopped if not r["truncated"]]
    parts = [r["runner"] for r in rows if r["runner"]]
    s["n"] = len(rows)
    s["stop"] = dict(n=len(stopped), complete=len(complete),
                     entry=sum(r["entryAt"] is not None for r in stopped),
                     target=sum(r["targetAt"] is not None for r in stopped),
                     completeEntry=sum(r["entryAt"] is not None for r in complete),
                     completeTarget=sum(r["targetAt"] is not None for r in complete))
    s["partial"] = dict(n=len(parts), backToEntry=sum(p["backToEntry"] for p in parts),
                        beyondTargetU=sum(p["beyondTargetU"] for p in parts),
                        givebackU=sum(p["givebackU"] for p in parts),
                        floorGivebackU=sum(p["givebackU"] for p in parts if p["backToEntry"]),
                        medianGivebackU=_median([p["givebackU"] for p in parts]))
    return dict(summary=s, rows=rows)
