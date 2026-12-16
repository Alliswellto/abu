"""Offline cost and opportunity-cost tests for extensions of the multi-window rule."""
import argparse
import json
import math
import os
from decimal import Decimal
from pathlib import Path

import numpy as np

from . import execution as ex, execution_study, opportunity_study as original
from .timing import FIVE, MINUTE

# Both the decision and the stop/target estimate precede any simulated fill.
STRESS_COST = 2 * (.0015 + float(ex.engine.SLIP_RATE))
CASES = ("base", "fee", "nextOpen", "late", "allShock")
SCENARIOS = {
    "eth": ("ETH",), "dual": ("BTC", "ETH"),
}


def room(level, atr):
    """First half at target, measured against the *whole* estimated round trip."""
    return 3 * atr * .5 >= level * (1.5 * STRESS_COST)


def renew(origin, values, trend, core):
    """Expire after two additional 5-minute bars, even if the account was busy."""
    high, low, close = values[:3]
    ma20, atr = trend
    active = {e["time"] for e in core}
    for event in core:
        side = 1 if event["direction"] == "long" else -1
        extreme = high if side == 1 else low
        level = event["level"]
        start = (event["time"] - origin) // FIVE
        for i in range(start, min(start + 2, len(close))):
            time = origin + (i + 1) * FIVE
            q = (i + 1) // 3 - 1
            if (time in active or side * (extreme[i] - level) >= 0
                    or not side * (close[i] - ma20[q]) > 0):
                break
            if room(level, atr[q]):
                yield dict(event, time=time, atr=float(atr[q]), price=float(close[i]),
                           source="retry", score=1)


def extras(origin, prices, values, trend, hist, lag, core):
    """Evaluate only closed minutes. Indices at and first are exclusive endpoints."""
    close, peer, volume = prices
    high, low, c, _, ma5, _ = values
    ma20, atr = trend
    if (lag not in (5, 15) or origin % (15*MINUTE) or len(close) != 5*len(c)
            or len(c) != 3*len(atr) or len(hist) != len(c)):
        raise ValueError("补充信号需要对齐的分钟行情和 ABU 指标。")
    signals = dict(pulse=[], follow=[], retry=list(renew(origin, values, trend, core)))
    cumulative = np.r_[0., np.cumsum(volume)]
    ends = np.arange(2880 + lag + 5, len(close) + 1, 5)
    ends = ends[~np.isin(origin + ends * MINUTE, [e["time"] for e in core])]
    bar, medium = ends // 5 - 1, ends // 15 - 1
    for sign in (1, -1):
        level = high if sign > 0 else low
        ready = ((sign * (c[bar] - ma5[bar]) > 0)
                 & (sign * (c[bar] - ma20[medium]) > 3 * atr[medium])
                 & room(level[bar], atr[medium]))
        stamp = ends[ready]
        i, q = bar[ready], medium[ready]
        seen = np.zeros(len(i), dtype=bool)

        def add(name, mask, offset):
            for n in np.flatnonzero(mask):
                signals[name].append(dict(
                    time=origin + int(stamp[n]) * MINUTE, direction="long" if sign > 0 else "short",
                    level=float(level[i[n]]), price=float(c[i[n]]), atr=float(atr[q[n]]),
                    score=2 if name == "pulse" else 1, source=name, offset=offset))

        for offset in range(lag, lag + 6):
            at = stamp - offset
            prior_close = np.maximum(at - 2881, 0)
            aligned = ((at > 2880) & (sign * (close[at-1] - close[prior_close]) > 0)
                       & (sign * (peer[at-1] - peer[prior_close]) > 0))
            for span, threshold in ((15, .02), (60, .02), (240, .04)):
                first = at - span
                prior = atr[first // 15 - 1]
                recent = cumulative[at] - cumulative[first]
                previous = cumulative[first] - cumulative[first-1440]
                quiet = (prior > 0) & (prior / close[first-1] < .0045)
                burst = (previous > 0) & (recent * (1440//span) >= 2 * previous)
                valid = aligned & quiet & burst
                move = sign * (close[at-1] / close[first-1] - 1)
                if offset == lag and span == 60:
                    leader = sign * (peer[at-1] / peer[first-1] - 1) > move
                    easing = sign * (hist[i] - hist[i-1]) <= 0
                    add("follow", valid & leader & easing & (move >= .01), offset)
                if offset > lag:
                    hit = valid & (move >= threshold)
                    add("pulse", hit & ~seen, offset)
                    seen |= hit
    return signals


def inputs(five, fast, medium):
    return {s: (origin, values, trend, np.array([x["macdHist"] for x in fast[s]], dtype=float))
            for s, origin, values, trend in original.aligned(five, fast, medium)}


def orders(market, data, lag):
    result = {}
    for symbol, (origin, values, trend, hist) in data.items():
        if origin != market.origin:
            raise ValueError("分钟行情和 ABU 指标起点不同。")
        core = original.signals(origin, values, trend, lag)["multi"]
        peer = market.coins["BTC" if symbol == "ETH" else "ETH"]
        bars = market.coins[symbol].bars
        result[symbol] = extras(origin, (bars[3], peer.bars[3], bars[4]),
                                values, trend, hist, lag, core)
        result[symbol]["core"] = core
    return result


def breakdown(trades):
    gains = [t["net"] for t in trades]
    net = math.fsum(gains)
    fees, slip, fund = (math.fsum(t[k] for t in trades) for k in ("fees", "slip", "funded"))
    wins = sorted((x for x in gains if x > 0), reverse=True)
    return dict(n=len(gains), wins=len(wins), gross=net + fees + slip - fund,
                fees=fees, slip=slip, funding=fund, net=net,
                perTrade=net/len(gains) if gains else None,
                w1=net-sum(wins[:1]), w5=net-sum(wins[:5]))


def disjoint(trades, reference):
    """Post-replay only. Each single-position ledger is in chronological order."""
    result = []
    i = 0
    for t in trades:
        while i < len(reference) and reference[i]["exit"] <= t["entry"]:
            i += 1
        if i == len(reference) or reference[i]["entry"] >= t["exit"]:
            result.append(t)
    return result


def compare(before, after, standalone):
    """Attribute all changes, including trades displaced by a busy account."""
    for r in (before, after, standalone):
        if "unavailable" in r:
            return dict(unavailable=r["unavailable"], passes=False)

    def index(result):
        rows = {(t["entry"], t["symbol"], t["direction"]): t for t in result["trades"]}
        if len(rows) != len(result["trades"]):
            raise ValueError("开仓记录重复。")
        return rows

    old, new = index(before), index(after)
    added = breakdown([t for k, t in new.items() if k not in old])
    removed = breakdown([t for k, t in old.items() if k not in new])
    retained = math.fsum(new[k]["net"] - old[k]["net"] for k in old.keys() & new.keys())
    delta = after["net"] - before["net"]
    if not math.isclose(added["net"] - removed["net"] + retained, delta, abs_tol=1e-7):
        raise ValueError("新增、被替代和共同交易未能与账户净额对账。")
    separate = breakdown(disjoint(after["trades"], before["trades"]))
    lost = breakdown(disjoint(before["trades"], after["trades"]))
    # Disjoint periods are a conservative research diagnostic. Never pass
    # these ex-post overlap labels to the order generator or simulator.
    return dict(added=added, removed=removed, retainedChange=retained, delta=delta,
                disjoint=separate, lostDisjoint=lost,
                overlapChange=delta - separate["net"] + lost["net"],
                standaloneNet=standalone["net"],
                passes=min(standalone["net"], added["net"], delta, separate["net"]) > 0)


def passes(differences):
    return all(differences.get(k, {}).get("passes", False) for k in ("base", "allShock"))


def book(events, universe, extension, *, solo=False):
    result = {}
    for symbol in SCENARIOS[universe]:
        signals = events[symbol]
        orders = [] if solo else list(signals["core"])
        if extension == "pulseBoth":
            orders.extend(signals["pulse"])
        elif symbol == "ETH" and extension != "core":
            orders.extend(signals[extension])
        result[symbol] = orders
    return result


def replay(market, events, case, risk):
    try:
        result = ex.replay(market, events, "floor", case, allow_shorts=True,
                           cooldown=60*MINUTE, risk=risk)
    except ex.MissingMark as exc:
        return dict(unavailable=str(exc))
    trades = result["trades"]
    result["costs"] = breakdown(trades)
    result["calendar"] = original.calendar(trades, market.start, market.end)
    offsets = {(s, e["time"]): e["offset"] for s, group in events.items() for e in group if "offset" in e}
    for t in trades:
        key = t["symbol"], t["signal"]
        if key in offsets:
            t["offset"] = offsets[key]
    return result


def study(market, data):
    all_orders = {lag: orders(market, data, lag) for lag in (5, 15)}
    runs = {}
    for size, risk in (("fixed", None), ("risk", Decimal(".01"))):
        account = runs[size] = {}
        for universe in SCENARIOS:
            group = account[universe] = {}
            variants = ["core", "follow", "retry", "pulse"]
            if universe == "dual":
                variants.append("pulseBoth")
            for variant in variants:
                row = group[variant] = dict(cases={})
                differences = {}
                for case in CASES:
                    events = all_orders[15 if case in ("allShock", "late") else 5]
                    combined = replay(market, book(events, universe, variant), case, risk)
                    row["cases"][case] = combined
                    if variant != "core":
                        solo = replay(market, book(events, universe, variant, solo=True), case, risk)
                        row.setdefault("solo", {})[case] = solo
                        differences[case] = compare(group["core"]["cases"][case], combined, solo)
                if differences:
                    row.update(differences=differences, passes=passes(differences))
    return dict(start=market.start, end=market.end, runs=runs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请配置 ABU_LEGACY_PYTHON。")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for year in original.WINDOWS:
        market, data = execution_study.load(args.external_dir, year, args.legacy_python, build_books=inputs)
        result = study(execution_study.review_market(year, market), data)
        path = args.output_dir / f"eth-{year}.json"
        path.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        print(year, path, flush=True)
        del market, data, result


if __name__ == "__main__":
    main()
