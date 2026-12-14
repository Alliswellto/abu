"""Separate longer-horizon test. No selection on the evaluation years or account credentials."""
import argparse
import hashlib
import json
import os
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import contract_replay as engine
from .abu_study import PERIODS, REPORTS
from .evaluate_week import aggregate_five, validate_minutes
from .native_factors import legacy_job
from .naive_bench import buy_hold
from .swing_study import DAY, SYMBOLS, fingerprint, midnight
from .timing import FIVE, FIFTEEN, FOUR_HOURS, aggregate, indicators
from .timing_study import load_market, stats, replay

PLAN = "81e963c7f1f3ebc312b95eccfb9d68fff9a19fc8a4f63cfca6a13d4625604b2d"
CHANNEL = 3 * DAY // FIVE


def levels(five, trends, waves):
    """Only the completed five-minute prefix participates in the next interval's trigger."""
    trend = {r["time"]:r for r in trends}
    wave = {r["time"]:r for r in waves}
    high, low = deque(), deque()
    for i, b in enumerate(five):
        t = b["end"]
        for queue, field, sign in ((high, "h", 1), (low, "l", -1)):
            while queue and queue[0][0] <= i-CHANNEL:
                queue.popleft()
            while queue and sign*b[field] >= sign*queue[-1][1]:
                queue.pop()
            queue.append((i, b[field]))
        if i+1 < CHANNEL:
            continue
        known = t - t % FIFTEEN
        cur, prev = trend.get(known), trend.get(known-3*FIFTEEN)
        risk = wave.get(t-t%FOUR_HOURS)
        if not cur or not prev or not risk or not risk["atr"]:
            continue
        a, b20, old = cur["maFast"], cur["maSlow"], prev["maSlow"]
        if None in (a, b20, old) or not (a > b20 > old or a < b20 < old):
            continue
        up = a > b20
        level = (high if up else low)[0][1]
        yield dict(time=t,t=t-FIVE,price=b["c"],direction="long" if up else "short",score=1,
                   level=level,atr=risk["atr"],reasons=[
                       f"15 分钟 MA5 {a:.7g}，MA20 从三根前 {old:.7g} 变至 {b20:.7g}。",
                       f"5 分钟内触及此前 72 小时{'上' if up else '下'}沿 {level:.8g}。",
                       f"4 小时 ATR14 {risk['atr']:.6g}，保护距离为两倍 ATR，跟随 10 根反向突破离场。"])


def build(samples, executable):
    five = {s:aggregate_five(validate_minutes(x["bars"], x["start"], x["end"])) for s,x in samples.items()}
    fifteen = {s:aggregate(b,FIFTEEN) for s,b in five.items()}
    slow = {s:aggregate(b,FOUR_HOURS) for s,b in five.items()}
    with ThreadPoolExecutor(max_workers=3) as pool:
        fast = pool.submit(indicators, fifteen, FIFTEEN, executable)
        waves = pool.submit(indicators, slow, FOUR_HOURS, executable)
        exits = pool.submit(legacy_job,"_exit_legacy",dict(series=slow,periodMs=FOUR_HOURS),executable)
        f,w,e = fast.result(),waves.result(),exits.result()
    events = {s:list(levels(five[s], f["series"][s], w["series"][s])) for s in samples}
    exit_times = {s:{side:set(e["series"][s][side]) for side in ("long","short")} for s in samples}
    return dict(timing="runner",events=events,early_exits=exit_times)


def evaluate(samples, start, end, rule):
    market = engine._prepare(samples,start,end)
    result = replay(market, rule)
    m = stats(result,rule,market,"72 小时突破 · 探索")
    best = max([0]+[t["netPnl"] for t in m["fills"]])
    m["withoutBest"] = m["netPnl"] - best
    return m


def quarter(cache, year, q):
    from .binance_archive import load_month
    samples = {}
    for symbol in SYMBOLS:
        rows = [load_month(cache,symbol,year,3*(q-1)+i) for i in (1,2,3)]
        start, end = rows[0]["start"], rows[-1]["end"]
        if samples and (samples["BTC"]["start"],samples["BTC"]["end"]) != (start,end):
            raise ValueError("双币窗口不一致。")
        spec = dict(ctType="linear",ctValCcy=symbol,settleCcy="USDT",ctVal="1",ctMult="1",
                    minSz="0.001",lotSz="0.001",tickSz="0.1" if symbol=="BTC" else "0.01",
                    minNotional="100" if symbol=="BTC" else "20")
        samples[symbol] = dict(start=start,end=end,instrument=spec,
                               bars=[b for x in rows for b in x["bars"]],
                               funding=[f for x in rows for f in x["funding"]])
    return samples, start+4*DAY, end


def check_plan():
    if hashlib.sha256((REPORTS/"trend-plan.md").read_bytes()).hexdigest() != PLAN:
        raise ValueError("请核对跨市场方案版本。")


def diagnostics(cache, executable):
    check_plan()
    samples = load_market(cache)
    rule = build(samples, executable)
    windows = []
    for period in PERIODS[1:3]:
        start, end = midnight(period[0]), midnight(PERIODS[-1][1])
        result = evaluate(samples, start, end, rule)
        windows.append(dict(start=start,end=end,metrics=result))
    return windows


def external(cache, executable, q):
    check_plan()
    samples, start, end = quarter(cache, 2025, q)
    rule = build(samples, executable)
    result = evaluate(samples, start, end, rule)
    hold = buy_hold(samples, start, end)
    hold.pop("bySymbol")
    return dict(quarter=q,start=start,end=end,metrics=result,hold=hold,
                fingerprints={s:fingerprint(x) for s,x in samples.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--external-dir", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--legacy-python", default=os.getenv("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python or not args.external_dir:
        parser.error("请提供原库 Python 解释器和币安行情目录。")
    data = dict(planHash=PLAN,development=diagnostics(args.cache_dir,args.legacy_python),
                validation=[external(args.external_dir,args.legacy_python,q) for q in range(1,5)])
    if args.output_dir:
        args.output_dir.mkdir(parents=True,exist_ok=True)
        (args.output_dir/"trend-study.json").write_text(json.dumps(data,ensure_ascii=False,allow_nan=False,
                                                                 separators=(",",":"))+"\n",encoding="utf-8")
    else:
        print(json.dumps(data,ensure_ascii=False,allow_nan=False))


if __name__ == "__main__":
    main()
