"""Matched historical signal diagnostics, separate from single-account returns."""

from bisect import bisect_right
from decimal import Decimal

from . import contract_replay as contracts
from .dual_strategy import MINUTE, SIGNS, _events_by_time
from .strategy import INITIAL

HOUR = 60 * MINUTE
HORIZONS = (2, 6, 12)


def analyze_entries(samples, events, start, end):
    """Compare fixed holds on the same set of executable entries in [start, end).

    Signals may overlap. Each starts with a fresh 1x stake and ignores stops and
    targets. Both reference and all-in returns use the *filled* entry notional
    as their denominator. The caller supplies the full settlement history.
    """
    if (not samples or set(samples) - {"BTC", "ETH"} or set(events) - set(samples)
            or type(start) is not int or type(end) is not int or end <= start
            or start % MINUTE or end % MINUTE):
        raise ValueError("入场复核需要 BTC/ETH 样本及整分钟时间窗口。")
    principal = Decimal(str(INITIAL))
    rows = [dict(hours=h, samples=0, grossWins=0, netWins=0, grossBps=Decimal(0), netBps=Decimal(0))
            for h in HORIZONS]
    for symbol, sample in samples.items():
        spec = contracts._spec(symbol, sample["instrument"])
        minutes = contracts._minutes(sample["bars"], start, end)
        funding = contracts._settlements(sample["funding"], start, end)
        times = sorted(funding)
        entries = _events_by_time(events.get(symbol, []), start, end, "both", 0)
        for stamp, event in entries.items():
            if stamp + HORIZONS[-1] * HOUR > end:
                continue
            opening = minutes[(stamp - start) // MINUTE]["o"]
            pos, _ = contracts._enter(symbol, spec, event, opening, principal)
            if pos is None:
                continue
            # Each later horizon carries the prior horizon's funding. Opening
            # follows settlement at stamp, and a close precedes the next open.
            index = bisect_right(times, stamp)
            for row in rows:
                exit_time = stamp + row["hours"] * HOUR
                while index < len(times) and times[index] < exit_time:
                    t = times[index]
                    contracts._fund(pos, t, funding[t])
                    index += 1
                close = minutes[(exit_time - start) // MINUTE - 1]["c"]
                trade = contracts._settle_trade(pos, "timeout", close, exit_time, spec["tickSz"])
                move = SIGNS[event["direction"]] * (trade["exitReference"] - Decimal(str(opening)))
                row["samples"] += 1
                row["grossWins"] += int(move > 0)
                row["netWins"] += int(trade["netPnl"] > 0)
                row["grossBps"] += 10000 * move / pos["entryPrice"]
                row["netBps"] += 100 * trade["netReturnPct"]
    for row in rows:
        for metric in ("grossBps", "netBps"):
            row[metric] = float(row[metric] / row["samples"]) if row["samples"] else None
    return rows


def analyze_exits(trades):
    """Group actual portfolio exits by reason, retaining gaps as distinct outcomes."""
    groups = {}
    for trade in trades:
        reason = trade["exitReason"]
        row = groups.setdefault(reason, dict(reason=reason, trades=0, wins=0, netPnl=Decimal(0)))
        net = contracts._decimal(trade["netPnl"], "netPnl", signed=True)
        row["trades"] += 1
        row["wins"] += int(net > 0)
        row["netPnl"] += net
    return contracts._out(list(groups.values()))
