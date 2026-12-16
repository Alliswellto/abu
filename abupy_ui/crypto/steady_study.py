"""Offline, single-wallet test of additional entries after a contraction in open interest."""
import argparse
import csv
import json
import math
import os
from decimal import Decimal as D
from pathlib import Path

import numpy as np

from . import execution as ex, execution_study, monthly, oi_archive, opportunity_study, stop_study
from .returns_study import CASES, RECENT, TRAIN
from .timing import FIVE, MINUTE

HOURS = (1, 8, 12, 24)
PLANS = {
    "original": ("原策略", ()), "cap": ("只限风险 3%", ()),
    "blend": ("突破与减仓反转", HOURS), "quick": ("只加 1 小时", (1,)),
    "eight": ("只加 8 小时", (8,)), "half": ("只加 12 小时", (12,)),
    "day": ("只加 24 小时", (24,)), "pair": ("增加 1、12 小时", (1, 12)),
    "three": ("增加 1、8、12 小时", (1, 8, 12)),
    "follow": ("双币跟进 · 3%（追加）", (4,)), "followLow": ("双币跟进 · 2%（追加）", (4,)),
    "low": ("只限风险 2%", ()), "gentle": ("低风险突破与减仓反转", HOURS),
}
SELECTED = "blend"
SETTINGS = ex.Management(reinvest=True)


def aligned(five, fast, medium):
    return {s: (values, trend) for s, _, values, trend in opportunity_study.aligned(five, fast, medium)}


def load(directory, executable, year):
    market, data = execution_study.load(directory, year, executable, build_books=aligned)
    inputs = {}
    for symbol, (values, trend) in data.items():
        # Each row ends at origin + (i+1)*FIVE. Never forward-fill missing OI.
        # Keep the study reproducible if earlier ETH snapshots are added to the cache.
        snapshots = {} if (year, symbol) == (2021, "ETH") else oi_archive.load_period(
            directory, symbol, market.origin, market.end)
        interest = np.full(len(values[2]), np.nan)
        for time, value in snapshots.items():
            if time > market.origin:
                interest[(time-market.origin)//FIVE-1] = value
        inputs[symbol] = values, trend, interest
    return market, inputs


def unwinds(origin, values, trend, interest, lag):
    """A retracement against a 48h trend with falling OI, with a trend-side 5m close."""
    high, low, close, _, ma5, peer = values
    ma20, atr = trend
    if (origin % (3*FIVE) or lag not in (5, 15) or len(close) != len(interest)
            or len(close) != 3*len(atr)):
        raise ValueError("成交、持仓量和指标时间未对齐。")
    i = np.arange(576+lag//5, len(close))
    j = i-lag//5
    q = (i+1)//3-1
    vol = atr[q]/close[i]
    events = []
    for sign, level in ((1, high), (-1, low)):
        ready = ((sign*(close[j]-close[j-576]) > 0) & (sign*(peer[j]-peer[j-576]) > 0)
                 & (sign*(close[i]-ma5[i]) > 0) & (sign*(close[i]-ma20[q]) < 0)
                 & (vol >= .004) & (vol < .025) & np.isfinite(interest[j]) & (interest[j] > 0))
        indices = np.flatnonzero(ready)
        hits = {}
        for hours in HOURS:
            end = j[indices]
            start = end-12*hours
            valid = np.isfinite(interest[start]) & (interest[start] > 0)
            change = close[end]/close[start]-1
            drop = 1-interest[end]/np.where(valid, interest[start], np.nan)
            scale = math.sqrt(hours/24)
            threshold = .06*scale if hours == 12 else .06
            for pos in np.flatnonzero(valid & (sign*change <= -.05*scale) & (drop >= threshold)):
                k = int(indices[pos])
                hits.setdefault(k, []).append(dict(hours=hours, move=float(100*change[pos]),
                                                   drop=float(100*drop[pos])))
        for k, windows in hits.items():
            events.append(dict(time=origin+(int(i[k])+1)*FIVE, direction="long" if sign > 0 else "short",
                               level=float(level[i[k]]), price=float(close[i[k]]), atr=float(atr[q[k]]),
                               score=1, source="unwind", windows=windows))
    return sorted(events, key=lambda e: e["time"])


def followers(origin, values, trend, lag):
    """Post-hoc 4h co-momentum trial. It never changes the frozen OI experiment."""
    high, low, close, volume, ma5, peer = values
    ma20, atr = trend
    if origin % (3*FIVE) or lag not in (5, 15) or len(close) != 3*len(atr):
        raise ValueError("双币跟进需要时间对齐的滞后量价和 ABU 指标。")
    i = np.arange(576+lag//5, len(close))
    j = i-lag//5
    q, start = (i+1)//3-1, j-48
    prior = atr[(start+1)//3-1]
    v = np.r_[0., np.cumsum(volume)]
    past = v[start+1]-v[start-287]
    now = v[j+1]-v[start+1]
    ready = ((past > 0) & (6*now >= 2*past) & (prior > 0) & (prior/close[start] < .0045)
             & (atr[q]/close[i] >= .004) & (atr[q]/close[i] < .025))
    events = []
    for sign, level in ((1, high), (-1, low)):
        move = sign*(close[j]/close[start]-1)
        leader = sign*(peer[j]/peer[start]-1)
        mask = (ready & (sign*(close[j]-close[j-576]) > 0) & (sign*(peer[j]-peer[j-576]) > 0)
                & (sign*(close[i]-ma5[i]) > 0) & (sign*(close[i]-ma20[q]) > 3*atr[q])
                & (move >= .03*.67) & (leader >= .03) & (leader >= move))
        for k in np.flatnonzero(mask):
            window = dict(hours=4, move=float(sign*100*move[k]), peer=float(sign*100*leader[k]))
            events.append(dict(time=origin+(int(i[k])+1)*FIVE, direction="long" if sign > 0 else "short",
                               level=float(level[i[k]]), price=float(close[i[k]]), atr=float(atr[q[k]]),
                               score=1, source="follow", windows=[window]))
    return events


def merge(core, extra, enabled):
    orders = {e["time"]: e for e in core}
    for event in extra:
        windows = [x for x in event["windows"] if x["hours"] in enabled]
        if windows:
            orders.setdefault(event["time"], dict(event, windows=windows))
    return sorted(orders.values(), key=lambda e: e["time"])


def management(name):
    low = name in ("low", "gentle", "followLow")
    main = None if name == "original" else D(".02") if low else D(".03")
    additional = D(".01") if low else D(".015")

    def policy(symbol, event):
        if event["source"] == "unwind":
            return 24*60, SETTINGS, additional
        long_hold = (symbol, event["direction"]) == ("ETH", "short")
        return (72 if long_hold else 24)*60, SETTINGS, main
    return policy


def compare(result, reference):
    """Separate additions, displacement and changes to sizing on common core fills."""
    def key(t):
        return t["symbol"], t["direction"], t["entry"]

    before = {key(t): t["net"] for t in reference["trades"]}
    after = {key(t): t["net"] for t in result["trades"] if t["source"] == "breakout"}
    additions = [t for t in result["trades"] if t["source"] != "breakout"]
    extra = [t["net"] for t in additions]
    disjoint = [t["net"] for t in additions if not any(t["entry"] < b["exit"] and b["entry"] < t["exit"]
                                                        for b in reference["trades"])]
    missed = [before[k] for k in before.keys()-after.keys()]
    new = [after[k] for k in after.keys()-before.keys()]
    common = math.fsum(after[k]-before[k] for k in before.keys() & after.keys())
    delta = result["net"]-reference["net"]
    if not math.isclose(delta, common+math.fsum(extra)+math.fsum(new)-math.fsum(missed), abs_tol=1e-7):
        raise ValueError("新增、替代和共同交易的净额无法对账。")
    top_three = sorted((v for v in extra if v > 0), reverse=True)[:3]
    return dict(deltaN=result["n"]-reference["n"], deltaNet=delta, extraN=len(extra),
                extraNet=math.fsum(extra), extraW3=math.fsum(extra)-math.fsum(top_three),
                missedN=len(missed), missedNet=math.fsum(missed), newCoreN=len(new), newCoreNet=math.fsum(new),
                commonDelta=common, disjointN=len(disjoint), disjointNet=math.fsum(disjoint))


def reason(e):
    if e["source"] == "breakout":
        return "双币 48 小时同向，低波动后放量突破，5 分钟和 15 分钟均线确认方向。"
    if e["source"] == "follow":
        v = e["windows"][0]
        return (f'4 小时价格 {v["move"]:+.2f}%，另一币 {v["peer"]:+.2f}%。'
                "双币 48 小时同向，低波动后 4 小时均量达到此前一天两倍。")
    parts = [f'{v["hours"]} 小时价格 {v["move"]:+.2f}%，未平仓量下降 {v["drop"]:.2f}%' for v in e["windows"]]
    return "。".join(parts)+"。双币 48 小时趋势一致，5 分钟收盘位于 MA5 趋势侧，仍在 15 分钟 MA20 回调侧。"


def evaluate(market, data):
    books = {}
    for lag in (5, 15):
        books[lag] = {}
        for symbol, (values, trend, interest) in data.items():
            core = opportunity_study.signals(market.origin, values, trend, lag)["multi"]
            extra = unwinds(market.origin, values, trend, interest, lag)
            books[lag][symbol] = core, extra+followers(market.origin, values, trend, lag)
    results = {}
    for name, (_, windows) in PLANS.items():
        runs = results[name] = {}
        ref = "low" if name in ("low", "gentle", "followLow") else "cap"
        for lag, book in books.items():
            orders = {s: merge(core, extra, windows) for s, (core, extra) in book.items()}
            events = {(s, e["time"]): e for s, group in orders.items() for e in group}
            for case in CASES:
                if (case in ("allShock", "late")) != (lag == 15):
                    continue
                result = stop_study.simulate(market, orders, case, "original", order_policy=management(name))
                runs[case] = result
                if "unavailable" in result:
                    continue
                for t in result["trades"]:
                    e = events[t["symbol"], t["signal"]]
                    t.update(why=reason(e), windows=e.get("windows", []))
                calendar = opportunity_study.calendar(result["trades"], market.start, market.end)
                result.update(reference=ref, zeroDays=calendar["zero"], multipleDays=calendar["multiple"])
    for runs in results.values():
        for case, result in runs.items():
            if "unavailable" not in result:
                base = results[result["reference"]][case]
                if "unavailable" not in base:
                    result["compare"] = compare(result, base)
    return results


def assess(candidate, reference):
    """Compare against the same core risk budget, never select by recent net profit."""
    complete = all("net" in group.get(c, {}) for group in (candidate, reference) for c in CASES)
    checks = {"complete": complete}
    if complete:
        for case, ceiling in (("base", 20.), ("allShock", 30.)):
            row, ref = candidate[case], reference[case]
            d = row["compare"]
            checks.update({case+"More": d["deltaN"] > 0,
                           case+"Profit": min(row["net"], d["deltaNet"], d["extraNet"]) > 0,
                           case+"Spread": min(row["w5"], d["extraW3"]) > 0,
                           case+"Risk": row["liquidations"] == 0 and row["dd"] <= min(ceiling, ref["dd"]+2)})
        checks["months"] = candidate["base"]["positive"] >= reference["base"]["positive"]
    return dict(checks=checks, eligible=all(checks.values()))


def report(results):
    checks = {k: assess(group, results[group["base"].get("reference", "cap")])
              for k, group in results.items() if PLANS[k][1] and k not in ("follow", "followLow")}
    return dict(selected=SELECTED, followups=["follow", "followLow"], labels={k: x[0] for k, x in PLANS.items()},
                cases={k: ex.CASES[k] for k in CASES}, results=results, assessments=checks)


def export(data, output):
    template = Path(__file__).with_name("steady_template.html").read_text(encoding="utf-8")
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    (output/"steady.json").write_text(raw, encoding="utf-8")
    (output/"steady.html").write_text(template.replace("__STEADY__", raw.replace("<", r"\u003c")), encoding="utf-8")
    with (output/"steady.csv").open("w", encoding="utf-8-sig", newline="") as f, \
            (output/"steady-trades.csv").open("w", encoding="utf-8-sig", newline="") as g:
        summary, ledger = csv.writer(f), csv.writer(g)
        summary.writerow(["方案", "情景", "对照", "笔数", "盈利笔数", "日均笔数", "无开仓天数", "多笔天数",
                          "净收益 U", "最大回撤 %", "最差单笔 %", "去最大五笔盈利 U", "盈利完整月", "亏损完整月",
                          "完整月收益率中位数 %", "超计划风险笔数", "强平次数", "缺失原因", "笔数变化", "净额变化 U",
                          "补充笔数", "补充净额 U", "补充去前三 U", "错过笔数", "错过净额 U", "新增核心笔数",
                          "新增核心净额 U", "共同交易净额变化 U", "独立时段补充笔数", "独立时段补充净额 U"])
        ledger.writerow(["方案", "情景", "币种", "方向", "来源", "信号 UTC", "触价 UTC", "入场 UTC", "退出 UTC",
                         "开仓前权益 U", "保证金 %", "计划风险上限 %", "计划止损 %", "数量", "入场价", "初始止损",
                         "目标", "减仓数量", "减仓价", "最终退出价", "退出原因", "手续费 U", "滑点及取整（含在成交价）U",
                         "资金费净收 U", "净额 U", "账户变化 %", "余额 U", "信号依据"])
        for k, runs in data["results"].items():
            for case, r in runs.items():
                heading = [data["labels"][k], data["cases"][case]]
                summary.writerow([*heading, data["labels"].get(r.get("reference")),
                                  *[r.get(x) for x in ("n", "wins", "daily", "zeroDays", "multipleDays", "net", "dd",
                                                       "worstPct", "w5", "positive", "negative", "medianMonth",
                                                       "overBudget", "liquidations", "unavailable")],
                                  *[r.get("compare", {}).get(x) for x in (
                                      "deltaN", "deltaNet", "extraN", "extraNet", "extraW3", "missedN", "missedNet",
                                      "newCoreN", "newCoreNet", "commonDelta", "disjointN", "disjointNet")]])
                for t in r.get("trades", []):
                    ledger.writerow([*heading, t["symbol"], "多" if t["direction"] == "long" else "空", t["source"],
                                     *[monthly.utc(t[x]).isoformat() for x in ("signal", "hit", "entry", "exit")],
                                     t["balance"]-t["net"], *[t[x] for x in (
                                         "marginPct", "capPct", "riskPct", "q", "price", "stop", "target", "partQ",
                                         "partPrice", "exitPrice", "reason", "fees", "slip", "funded", "net",
                                         "accountPct", "balance", "why")]])


def study(loader, output):
    for year in (*TRAIN, RECENT):
        market, data = loader(year)
        results = evaluate(market, data)
        if year != RECENT:
            (output/f"steady-{year}.json").write_text(json.dumps(results, ensure_ascii=False, allow_nan=False),
                                                       encoding="utf-8")
        del market, data
    result = report(results)
    export(result, output)
    return result["assessments"][SELECTED]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请配置 ABU_LEGACY_PYTHON。")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    assessment = study(lambda year: load(args.external_dir, args.legacy_python, year), args.output_dir)
    print("通过研究条件" if assessment["eligible"] else "未通过研究条件", args.output_dir/"steady.html")


if __name__ == "__main__":
    main()
