"""Offline ETH hourly decisions. Minute data only supplies fills and accounting."""
import argparse
import csv
import json
import os
from dataclasses import replace
from decimal import Decimal as D, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path

import numpy as np

from . import eth_box_study as box, eth_forward_study as forward
from . import execution as ex, execution_study, four_year_study as four, monthly
from . import spot_pressure_study, stop_study
from .timing import MINUTE

HOUR = 60*MINUTE
LOOKBACK = 28*24
LABELS = dict(runner="突破留仓", strong="小时强信号", wide="小时宽筛选", scaled="小时分档",
              confirm="小时分档 · 等突破", stop4="原信号 · 4 小时止损", capped="原信号 · 4 小时止损限仓")


def _bars(w, hours):
    minutes = 60*hours
    n = w.index(w.end)
    o,h,l,c,v = w.coins["ETH"].bars[:, :n].reshape(5, -1, minutes)
    return o[:, 0], h.max(1), l.min(1), c[:, -1], v.sum(1)


def _prior(x, n, ends):
    """Windows ending just before each supplied index."""
    return np.lib.stride_tricks.sliding_window_view(x, n)[ends-n]


def signals(w):
    """Score the last closed hour only against preceding hours, never against itself."""
    if (w.origin % monthly.DAY or w.start % monthly.DAY or w.end % monthly.DAY
            or w.index(w.start) < (LOOKBACK+1)*60 or w.index(w.end) > w.coins["ETH"].bars.shape[1]):
        raise ValueError("小时研究需要完整 UTC 自然日与至少 28 天加一小时的预热。")
    o,high,low,c,v = _bars(w, 1)
    _,h4,l4,_,_ = _bars(w, 4)
    _,hd,ld,_,_ = _bars(w, 24)
    if not np.isfinite([o,high,low,c,v]).all() or (o <= 0).any() or (v < 0).any():
        raise ValueError("ETH 小时行情无效。")
    body = np.abs(c/o-1)
    ranges = (high-low)/o
    tick = w.coins["ETH"].spec["tickSz"]
    events = []
    # Bound the memory needed by the rolling order statistics, including multi-year runs.
    for start in range(w.index(w.start)//60-1, len(c)-1, 1024):
        i = np.arange(start, min(start+1024, len(c)-1))
        avg = _prior(v, 24, i).mean(1)
        eligible = (avg > 0) & (v[i] >= 2*avg) & (o[i] != c[i])
        i, avg = i[eligible], avg[eligible]
        if not len(i):
            continue
        ranks = (_prior(body, LOOKBACK, i) < body[i,None]).mean(1)
        recent = _prior(ranges, 12, i).mean(1)
        typical = np.median(_prior(ranges, LOOKBACK, i), axis=1)
        for k in np.flatnonzero((ranks >= .95) & (recent < typical)):
            j = int(i[k])
            stamp = w.stamp((j+1)*60)
            # Index of the first not-yet-closed 4h / daily candle at the signal.
            block, day = (j+1)//4, (j+1)//24
            width = D(str(float(np.median(h4[block-42:block]-l4[block-42:block]))))
            if width <= 0:
                continue
            up = c[j] > o[j]
            direction = "long" if up else "short"
            side = ex.engine.SIGNS[direction]
            edge = D(str(high[j] if up else low[j]))
            tail = D(str(low[j] if up else high[j]))
            daily = D(str(hd[day-1] if up else ld[day-1]))
            stop = side*min(side*tail, side*edge-width) - side*tick
            target = side*max(side*daily, side*edge+width)
            def snap(price, upward):
                rounding = ROUND_CEILING if upward else ROUND_FLOOR
                return float((price/tick).to_integral_value(rounding=rounding)*tick)
            events.append(dict(time=stamp, marketAt=stamp, source="hourly", direction=direction,
                               level=float(edge), price=float(c[j]), score=1, atr=float(width),
                               stop=snap(stop, not up), target=snap(target, up),
                               rank=float(ranks[k]), volumeRatio=float(v[j]/avg[k]),
                               quietPct=float(recent[k]*100), typicalPct=float(typical[k]*100),
                               range4h=float(width), dailyEdge=float(daily),
                               dayEnd=w.stamp(day*1440), fourEnd=w.stamp(block*240)))
    return events


def _wallet(w, orders, case, policy, levels):
    r = stop_study.simulate(w, {"ETH":orders}, case, "original", order_policy=policy,
                            entry_levels=levels, track_flow=True)
    if "unavailable" in r:
        return r
    spot_pressure_study._costs(r)
    r["costs"] = r["fees"]+r["slip"]-r["funded"]
    r["funnel"].update(days=len({e["time"]//monthly.DAY for e in orders}), activeDays=r["activeDays"])
    return r


def baseline(w, orders, case):
    return _wallet(w, orders, case, forward.policy, forward._filter)


def run(w, events, name, case):
    if name not in ("strong", "wide", "scaled", "confirm") or case not in box.CASES:
        raise ValueError("未知的小时方案或成交条件。")
    # The engine adds another minute to nextOpen / allShock. The signal never changes.
    lag = 10*MINUTE if case in ("late", "allShock") else 0
    orders = [dict(e, marketAt=e["time"]+lag) for e in events if name != "strong" or e["rank"] >= .975]
    if name == "confirm":
        for e in orders:
            e["touchWindow"] = (e.pop("marketAt"), e["time"] + HOUR)
    tick = w.coins["ETH"].spec["tickSz"]

    def policy(symbol, e):
        risk = D(".015") if name in ("scaled", "confirm") and e["rank"] < .975 else D(".03")
        return 72*60, ex.Management(reinvest=True, quarters=1), risk

    def levels(symbol, e, i, reference, fee):
        side = ex.engine.SIGNS[e["direction"]]
        stop, target, px = map(lambda x:D(str(x)), (e["stop"], e["target"], reference))
        if not 0 < side*(px-stop) < px*D(".08") or side*(target-px) <= 0:
            return False, None
        entry = ex.engine._fill_price(px, side > 0, tick)
        exit_price = ex.engine._fill_price(target, side < 0, tick)
        if side*(exit_price-entry) <= fee*(entry+exit_price):
            return False, None
        return True, (stop, target)

    return _wallet(w, orders, case, policy, levels)


def stop_control(w, orders, case, *, capped):
    """Keep the old signals and targets, substitute a 4h stop, optionally cap sizing."""
    _,high,low,_,_ = _bars(w, 4)
    tick = w.coins["ETH"].spec["tickSz"]

    def policy(symbol, e):
        hold, settings, risk = forward.policy(symbol, e)
        return hold, replace(settings, target_r=D(1)), risk*e["sizeRatio"]

    def levels(symbol, e, i, reference, fee):
        if not forward._filter(symbol, e, i, reference, fee)[0]:
            return False, None
        k = w.index(e["time"])//240
        if k < 42:
            raise ValueError("4 小时波幅预热不足。")
        width = D(str(float(np.median(high[k-42:k]-low[k-42:k]))))
        px = D(str(reference))
        if not 0 < width < px*D(".08"):
            return False, None
        side = ex.engine.SIGNS[e["direction"]]
        original = max(3*D(str(e["atr"])), px*D(".009"))
        target = px+side*original*D(str(e["decision"]["targetR"]))
        e["sizeRatio"] = D(1)
        if capped and width < original:
            # Exact per-unit loss used by contract_replay._size_entry. Only lower
            # the risk budget if the tighter stop would add contracts at equal equity.
            entry = ex.engine._fill_price(px, side > 0, tick)
            def unit_loss(distance):
                price = D(str(float(px-side*distance)))
                fill = ex.engine._fill_price(price, side < 0, tick)
                return abs(entry-fill) + (entry+fill)*fee
            e["sizeRatio"] = unit_loss(width)/unit_loss(original)
        return True, (px-side*width, target)

    return _wallet(w, [dict(e) for e in orders], case, policy, levels)


def examples(w, events, r):
    """Provide only the 48 hours observable at each decision, plus its settled result."""
    by_time = {e["time"]:e for e in events}
    data = _bars(w, 1)
    rows = []
    for t in r["trades"]:
        e = by_time[t["signal"]]
        n = w.index(t["signal"])//60
        bars = [[w.stamp(i*60), *(float(x[i]) for x in data[:4])] for i in range(n-48,n)]
        why = (f"信号小时实体涨跌幅的绝对值超过此前 28 天 {e['rank']:.2%} 的小时样本，"
               f"成交量为前 24 小时均量的 {e['volumeRatio']:.2f} 倍。"
               f"此前 12 小时平均振幅 {e['quietPct']:.2f}%，低于同期 28 天中位数 {e['typicalPct']:.2f}%。"
               f"已收盘的 42 根 4 小时线振幅中位数为 {e['range4h']:.3f} U，"
               f"最近完整日线的{'高' if e['direction']=='long' else '低'}点为 {e['dailyEdge']:.2f}。"
               f"计划止损风险上限为开仓权益的 {t['capPct']:.1f}%。")
        fields = ("signal","entry","exit","direction","price","exitPrice","stop","target","net")
        rows.append(dict({k:t[k] for k in fields}, dailyEdge=e["dailyEdge"], reason=why, bars=bars))
    return rows


def evaluate(market, data):
    # Only the three controls consume the legacy ABU signal book.
    values, trend = data["ETH"]
    if any(not np.array_equal(values[row], market.coins[s].bars[3,4::5])
           for row,s in ((2,"ETH"), (5,"BTC"))):
        raise ValueError("原突破对照行情未对齐。")
    windows = {}
    for key, (start, end) in box.SPANS.items():
        w = replace(market, start=four.stamp(start), end=four.stamp(end))
        if w.end > market.end:
            raise ValueError("历史行情结束过早。")
        events = signals(w)
        results = {name:{} for name in LABELS}
        for lag in (5, 15):
            for case, _, books in forward.cases(w, values, trend, lag, runner=True):
                core = books["runner"]
                results["runner"][case] = baseline(w, core, case)
                for name in ("stop4", "capped"):
                    results[name][case] = stop_control(w, core, case, capped=name=="capped")
                for name in ("strong", "wide", "scaled", "confirm"):
                    results[name][case] = run(w, events, name, case)
        for name, cases in results.items():
            for case, r in cases.items():
                if "unavailable" in r:
                    raise ValueError(f"{key} {name} {case} 无法验证，{r['unavailable']}")
        windows[key] = dict(labels=LABELS, start=start, end=str(monthly.utc(w.end-1).date()),
                            days=(w.end-w.start)//monthly.DAY, results=results,
                            funnel=results["runner"]["base"]["funnel"],
                            examples=examples(w, events, results["scaled"]["base"]) if key=="review" else [])
    return windows


def export(windows, path):
    path.mkdir(parents=True, exist_ok=True)
    (path/"eth-hourly.json").write_text(json.dumps(windows, ensure_ascii=False, allow_nan=False),
                                        encoding="utf-8")
    review = windows["review"]
    cases = {name:{case:{field:r[field] for field in
                         ("n","activeDays","net","dd","gross","costs","w5","months")}
                   for case,r in runs.items() if case in ("base","allShock")}
             for name,runs in review["results"].items()}
    entries = [dict(entry=t["entry"], net=t["net"]) for t in review["results"]["runner"]["base"]["trades"]]
    raw = json.dumps(dict(review, results=cases, runnerEntries=entries),
                     ensure_ascii=False, allow_nan=False).replace("<", r"\u003c")
    template = Path(__file__).with_name("eth_hourly_template.html").read_text(encoding="utf-8")
    (path/"eth-hourly.html").write_text(template.replace("__DATA__",raw), encoding="utf-8")
    with (path/"eth-hourly.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["区间","策略","场景","候选","候选日","触发","触发日","持仓中","冷却","其他未成交",
                         "开仓","活跃日","毛价差 U","手续费 U","滑点与取整 U","资金费收支 U","净额 U","回撤 %",
                         "平均保证金 %","去前五 U","完整盈利月","完整亏损月","模拟强平","持仓时间 %","最长空仓分钟"])
        for key,window in windows.items():
            for name,runs in window["results"].items():
                for case,r in runs.items():
                    writer.writerow([key,LABELS[name],ex.CASES[case]] +
                                    [r["funnel"][k] for k in
                                     ("signals","days","hits","hitDays","busy","cooldown","unfilled")] +
                                    [r[k] for k in ("n","activeDays","gross","fees","slip","funded","net","dd",
                                                    "averageMargin","w5","positive","negative","liquidations",
                                                    "exposurePct","longestFlatMinutes")])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", required=True, type=Path)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("旧版基线需要 ABU 解释器。")
    market = four.join([execution_study.load_market(args.external_dir, year)
                        for year in (2020,2021,2022,2023,2024,202526)], four.stamp("2020-12-01"))
    export(evaluate(market, four.indicators(market, args.legacy_python)), args.output_dir)


if __name__ == "__main__":
    main()
