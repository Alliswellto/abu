"""Compare pre-entry confirmed swings with the ATR exits, in offline replays only."""
import argparse
import csv
import json
import os
from dataclasses import asdict, dataclass
from decimal import Decimal as D
from pathlib import Path

import numpy as np

from . import contract_replay as engine, execution as ex, stop_study as ss
from .monthly import utc


@dataclass(frozen=True)
class Pivot:
    time: int
    confirmed: int
    price: float


def levels(market, symbol, event, entry, reference, frame):
    """Latest unbroken defensive pivot, then nearest obstacle. Entry is a minute index."""
    signal = market.index(event["time"])
    if frame not in (5, 15) or not 0 <= signal <= entry < market.index(market.end):
        raise ValueError("波段周期或入场时间无效。")
    end = signal - signal % frame
    # Two extra left bars allow a pivot precisely at the lookback boundary.
    first = max(0, end - 7*1440 - 2*frame)
    if end-first < 5*frame:
        return None, None
    bars = market.coins[symbol].bars
    side = int(engine.SIGNS[event["direction"]])

    def find(sign, defensive):
        # Both searches reduce to local maxima in oriented prices.
        raw = sign * bars[1 if sign > 0 else 2, first:entry]
        values = raw[:end-first].reshape(-1, frame).max(axis=1)
        centers = values[2:-2]
        valid = ((centers > values[:-4]) & (centers > values[1:-3])
                 & (centers > values[3:-1]) & (centers > values[4:]))
        # Invalidate breaches even inside an incomplete bar, never confirm there.
        later = np.maximum.accumulate(values[::-1])[::-1]
        valid &= (centers >= later[3:-1]) & (centers > sign * reference)
        if entry > end:
            valid &= centers >= raw[end-first:].max()
        indices = np.flatnonzero(valid) + 2
        span = 48*60 if defensive else 7*1440
        indices = indices[first + (indices+1)*frame > signal-span]
        if not len(indices):
            return None
        idx = int(indices[-1] if defensive else indices[np.argmin(values[indices])])
        start = first + idx*frame
        return Pivot(market.stamp(start), market.stamp(start+3*frame), float(sign*values[idx]))

    return find(-side, True), find(side, False)


def decide(coin, event, reference, fee, points, rule):
    """A net unit payoff checks available space, not the P&L of a future trade."""
    stop_point, barrier = points
    tick = coin.spec["tickSz"]
    side = engine.SIGNS[event["direction"]]
    px = D(str(reference))
    target = D(str(barrier.price)) - side*tick if barrier else None
    if rule == "space":
        distance = max(3*D(str(event["atr"])), px*D(".009"))
        return target is None or side*(target-px) >= distance, None
    if stop_point is None or target is None:
        return False, None
    stop = D(str(stop_point.price)) - side*tick
    opening = engine._fill_price(px, side > 0, tick)
    adverse = engine._fill_price(stop, side < 0, tick)
    if side*(float(adverse)-ex.liquidation_price(opening, side)) <= 0:
        return False, None
    favorable = engine._fill_price(target, side < 0, tick)
    potential = side*(favorable-opening) - (opening+favorable)*fee
    risk = side*(opening-adverse) + (opening+adverse)*fee
    if potential <= 0 or (rule == "payoff" and potential < risk):
        return False, None
    return True, (stop, target)


def simulate(market, book, case, rule, frame, capped):
    if rule not in ("original", "swing", "payoff", "space"):
        raise ValueError("未知波段对照。")

    def at_entry(symbol, event, i, reference, fee):
        points = levels(market, symbol, event, i, reference, frame)
        return decide(market.coins[symbol], event, reference, fee, points, rule)

    return ss.simulate(market, book, case, "cap5" if capped else "original",
                       entry_levels=None if rule == "original" else at_entry)


def audit_entry(market, t, frame):
    """Explain the unmodified trade using only levels visible at its entry."""
    event = dict(time=t["signal"], direction=t["direction"])
    stop, target = levels(market, t["symbol"], event, market.index(t["entry"]), t["reference"], frame)
    side = int(engine.SIGNS[t["direction"]])
    return dict(defense=stop, ahead=target,
                wider=side*(t["stop"]-stop.price) > 0 if stop else None,
                barrier=side*(t["target"]-target.price) >= 0 if target else None)


def export_entries(market, trades, output):
    def point(p):
        return [utc(p.time).isoformat(), utc(p.confirmed).isoformat(), p.price] if p else [None]*3

    with (output/"pivot-entries.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["币种", "方向", "信号 UTC", "入场 UTC", "周期分钟", "入场参考价", "原止损", "原第一目标",
                         "防守点 UTC", "防守点确认 UTC", "防守极值", "前方点 UTC", "前方点确认 UTC", "前方极值",
                         "防守极值更远", "原目标前存在阻挡", "达到原减半目标", "原交易净额 U"])
        for t in trades:
            for frame in (15, 5):
                a = audit_entry(market, t, frame)
                writer.writerow([t["symbol"], "多" if t["direction"] == "long" else "空",
                                 utc(t["signal"]).isoformat(), utc(t["entry"]).isoformat(), frame,
                                 t["reference"], t["stop"], t["target"], *point(a["defense"]), *point(a["ahead"]),
                                 a["wider"], a["barrier"], t["partQ"] > 0, t["net"]])


def example(market, t):
    item = {k: t[k] for k in ("symbol", "direction", "signal", "entry", "exit", "reference",
                              "price", "stop", "target", "exitPrice", "net", "accountPct")}
    item["frames"] = {}
    bars = market.coins[t["symbol"]].bars
    for frame in (5, 15):
        a = audit_entry(market, t, frame)
        points = (a["defense"], a["ahead"])
        support, resistance = points if t["direction"] == "long" else reversed(points)
        first = max(0, market.index(t["signal"])//frame-48)*frame
        end = min(len(bars[0])//frame, market.index(t["exit"])//frame+4)*frame
        candles = [[market.stamp(i), float(bars[0, i]), float(bars[1, i:i+frame].max()),
                    float(bars[2, i:i+frame].min()), float(bars[3, i+frame-1])] for i in range(first, end, frame)]
        item["frames"][frame] = dict(bars=candles, support=asdict(support) if support else None,
                                     resistance=asdict(resistance) if resistance else None)
    return item


RULES = {"original": "原 ATR", "swing": "波段两侧", "payoff": "波段两侧且净空间至少一倍",
         "space": "前方空间筛选原 ATR"}


def study(loader, output):
    comparisons = []
    for year in (*ss.TRAIN, ss.RECENT):
        market, books = loader(year)
        results = {}
        for case, lag in (("base", 5), ("allShock", 15)):
            for capped in (False, True):
                group = results[f"{case}{int(capped)}"] = {}
                for rule, label in RULES.items():
                    for frame in ((15,) if rule == "original" else (15, 5)):
                        key = rule if rule == "original" else rule+str(frame)
                        r = group[key] = simulate(market, books[lag], case, rule, frame, capped)
                        comparisons.append([year, ex.CASES[case], "5%" if capped else "无", label,
                                            frame if rule != "original" else "", r.get("unavailable", ""),
                                            *[r.get(k) for k in ("n", "wins", "daily", "net", "dd", "worstPct",
                                                                 "w5", "positive", "negative", "medianMonth")]])
        (output/f"pivots-{year}.json").write_text(json.dumps(results, allow_nan=False), encoding="utf-8")
        if year == ss.RECENT:
            export_entries(market, results["base0"]["original"]["trades"], output)
            examples = [example(market, t) for t in results["base0"]["original"]["trades"]
                        if t["symbol"] == "ETH" and utc(t["entry"]).strftime("%Y-%m-%d %H:%M")
                        in ("2026-11-13 05:00", "2026-11-23 14:11")]
            if len(examples) != 2:
                raise ValueError("历史样本中的两笔 ETH 基准成交已改变，无法复原示例。")
            raw = json.dumps(examples, allow_nan=False).replace("<", r"\u003c")
            template = Path(__file__).with_name("pivot_template.html").read_text(encoding="utf-8")
            (output/"pivots.html").write_text(template.replace("__EXAMPLES__", raw), encoding="utf-8")
        del market, books, results
    with (output/"pivots.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["区间", "条件", "单笔止损预算", "规则", "波段分钟", "未核验原因", "开仓",
                         "盈利笔数", "日均", "净额 U", "最大回撤 %", "最差单笔 %", "扣除前五大盈利 U",
                         "盈利月", "亏损月", "月收益率中位 %"])
        writer.writerows(comparisons)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请配置 ABU_LEGACY_PYTHON。")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    study(ss.archive_loader(args.external_dir, args.legacy_python), args.output_dir)


if __name__ == "__main__":
    main()
