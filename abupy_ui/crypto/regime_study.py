"""One opportunity per trend, using only completed bars and the frozen cost model."""
import argparse
import hashlib
import json
import os
from pathlib import Path

from .abu_study import PERIODS, REPORTS
from .evaluate_week import aggregate_five, validate_minutes
from .native_factors import legacy_job
from .swing_study import DAY, SYMBOLS, midnight
from .timing import FIVE, FIFTEEN, FOUR_HOURS, aggregate, indicators, touched
from .timing_study import load_market
from .trend_study import build, evaluate, quarter
from .naive_bench import buy_hold

PLAN = "afacf4b43f3731dcaf5fddb0725a2d2adcdeaab77f53fecb20d2647926f9f428"


def regime_events(five, averages, volatility, start):
    by_time = {r["time"]:r for r in averages}
    risk = {r["time"]:r["atr"] for r in volatility}
    entries, exits = [], {"long":set(), "short":set()}
    current, armed, pending = None, False, None
    for i, bar in enumerate(five):
        if pending and touched(pending, bar):
            armed = False
        pending = None
        t = bar["end"]
        if i < 11 or t < start:
            continue
        trend = by_time.get(t - t%FIFTEEN)
        atr = risk.get(t - t%FOUR_HOURS)
        if not trend or not atr or None in (trend["maFast"], trend["maSlow"]):
            continue
        fast, slow = trend["maFast"], trend["maSlow"]
        if fast == slow:
            continue
        direction = "long" if fast > slow else "short"
        if current != direction:
            if current:
                exits[current].add(t)
            current, armed = direction, True
        if not armed:
            continue
        window = five[i-11:i+1]
        up = current == "long"
        level = max(b["h"] for b in window) if up else min(b["l"] for b in window)
        pending = dict(time=t,t=t-FIVE,level=level,direction=current,price=bar["c"],score=1,atr=atr,
                       validUntil=t+FIVE,reasons=[
                           f"已收盘的 15 分钟线，日均价 {fast:.7g}，周均价 {slow:.7g}。",
                           f"本段趋势首次触及此前一小时{'最高' if up else '最低'}价 {level:.8g}。",
                           f"4 小时 ATR14 为 {atr:.6g}，两倍保护距离，日周均线反转退出。"])
        entries.append(pending)
    return entries, exits


def regime_rule(samples, start, executable):
    five = {s:aggregate_five(validate_minutes(x["bars"],x["start"],x["end"])) for s,x in samples.items()}
    trend = {s:aggregate(rows,FIFTEEN) for s,rows in five.items()}
    slow = {s:aggregate(rows,FOUR_HOURS) for s,rows in five.items()}
    ma = legacy_job("_factor_legacy",dict(series=trend,periodMs=FIFTEEN,fast=96,slow=672,indicatorsOnly=True),
                    executable)["series"]
    volatility = indicators(slow,FOUR_HOURS,executable)["series"]
    rule = dict(timing="runner",events={},early_exits={})
    for s in samples:
        rule["events"][s], rule["early_exits"][s] = regime_events(five[s],ma[s],volatility[s],start)
    return rule


def window(samples, start, end, executable, *, compare=False):
    rule = regime_rule(samples,start,executable)
    stats = evaluate(samples,start,end,rule)
    stats["label"] = "每段趋势一次 · 探索"
    hold = buy_hold(samples,start,end)
    hold.pop("bySymbol")
    result = dict(start=start,end=end,metrics=stats,hold=hold)
    if compare:
        result["channel"] = evaluate(samples,start,end,build(samples,executable))
    return result


def run(cache, archive, executable):
    if hashlib.sha256((REPORTS/"regime-plan.md").read_bytes()).hexdigest() != PLAN:
        raise ValueError("周均线研究方案内容已变更。")
    samples = load_market(cache)
    development = [window(samples,midnight(p[0]),midnight(PERIODS[-1][1]),executable) for p in PERIODS[1:3]]
    del samples
    return dict(planHash=PLAN, development=development, **validate_year(archive, executable, 2025))


def validate_year(archive, executable, year):
    validation, full = [], {}
    for q in range(1,5):
        sample, _, end = quarter(archive,year,q)
        start = sample["BTC"]["start"] + 7*DAY
        validation.append(window(sample,start,end,executable,compare=True))
        for s in SYMBOLS:
            if s not in full:
                full[s] = sample[s]
            else:
                if full[s]["end"] != sample[s]["start"]:
                    raise ValueError("币安季度边界不连续。")
                full[s]["bars"].extend(sample[s]["bars"])
                full[s]["funding"].extend(sample[s]["funding"])
                full[s]["end"] = end
    annual = window(full,full["BTC"]["start"]+7*DAY,end,executable,compare=True)
    return dict(validation=validation,annual=annual)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--external-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--legacy-python", default=os.getenv("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请设置 ABU_LEGACY_PYTHON。")
    data = run(args.cache_dir,args.external_dir,args.legacy_python)
    output = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",",":"))
    if args.output_dir:
        args.output_dir.mkdir(parents=True,exist_ok=True)
        (args.output_dir/"regime-study.json").write_text(output+"\n",encoding="utf-8")
    else:
        print(output)


if __name__ == "__main__":
    main()
