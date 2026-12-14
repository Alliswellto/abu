"""Net results after costs, with the style and direction selected strictly before each test."""
import argparse
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

from . import contract_replay as engine
from .abu_study import PERIODS, REPORTS
from .contract_data import load_contract_sample
from .naive_bench import buy_hold
from .native_factors import legacy_job
from .strategy import INITIAL
from .swing_study import DAY, SYMBOLS, fingerprint, load_samples, midnight, summarize_replay, validate_sample
from .timing import FIVE, FIFTEEN, FOUR_HOURS, MINUTE, aggregate, confirmation, indicators, setups

PLAN = "82f7587cfe7e0639048ef93a6a8e43ab6b19c88bd2e1deb7aea245c42a1839c3"
LABELS = {"touch": "5 分钟触价", "close": "5 分钟收盘", "runner": "触价后跟随", "position": "4 小时波段"}
DIRECTIONS = {"both": "双向", "long": "只多", "short": "只空"}
RISK = .75
SANITY = (date(2026,9,16), date(2026,9,21))


def load_market(cache):
    """Remove duplicate warm-up history, keeping minute cashflows and positions continuous."""
    merged = {}
    for i, period in enumerate(PERIODS):
        batch, start, end = load_samples(cache, period, cache_prefix="factor" if not i else None)
        for symbol, sample in batch.items():
            validate_sample(sample, symbol, start, end)
            if not i:
                merged[symbol] = sample
                continue
            prev = merged[symbol]
            if prev["end"] != start or prev["instrument"] != sample["instrument"]:
                raise ValueError("合约规格或样本衔接不一致。")
            prev["bars"].extend(b for b in sample["bars"] if b["t"] >= start)
            prev["funding"].extend(f for f in sample["funding"] if f["fundingTime"] >= start)
            prev["end"] = end
    return merged


def make_signals(samples, start, end, executable):
    five = {s:validate_sample(sample, s, start, end) for s, sample in samples.items()}
    trend = {s:aggregate(rows, FIFTEEN) for s, rows in five.items()}
    slow = {s:aggregate(rows, FOUR_HOURS) for s, rows in five.items()}
    def exits(series, period):
        return legacy_job("_exit_legacy", dict(series=series, periodMs=period), executable)
    with ThreadPoolExecutor(max_workers=3) as pool:
        fast_rows = pool.submit(indicators, five, FIVE, executable)
        trend_rows = pool.submit(indicators, trend, FIFTEEN, executable)
        wave_rows = pool.submit(indicators, slow, FOUR_HOURS, executable)
        trail = pool.submit(exits, trend, FIFTEEN)
        weekly = pool.submit(exits, slow, FOUR_HOURS)
        fast, medium, waves = fast_rows.result(), trend_rows.result(), wave_rows.result()
        sell, wave_sell = trail.result(), weekly.result()
    rules = {k:dict(events={}, timing=k) for k in LABELS}
    for k, output in (("runner", sell), ("position", wave_sell)):
        rules[k]["early_exits"] = {s:{d:set(row[d]) for d in ("long", "short")} for s,row in output["series"].items()}
    caps = rules["position"]["exposure_caps"] = {}
    for s in samples:
        raw = list(setups(five[s], fast["series"][s], medium["series"][s]))
        rules["touch"]["events"][s] = raw
        rules["runner"]["events"][s] = [
            dict(p, atr=p["trendAtr"], reasons=p["reasons"] + [
                f"采用 15 分钟 ATR14 {p['trendAtr']:.6g}，跟随 10 根反向突破退出。"]) for p in raw]
        candles = {b["t"]:b for b in five[s]}
        rules["close"]["events"][s] = [
            event for p in raw if p["time"] in candles
            for event in [confirmation(p, candles[p["time"]])] if event]
        orders = rules["position"]["events"][s] = []
        for b, row, fraction in zip(slow[s], waves["series"][s], wave_sell["series"][s]["exposure"]):
            if row["breakLong"] == row["breakShort"] or not fraction or not row["atr"]:
                continue
            t = b["end"]
            caps[s,t] = fraction
            orders.append(dict(time=t, t=t-FIVE, direction="long" if row["breakLong"] else "short",
                               price=b["c"], score=1, atr=row["atr"],
                               reasons=["ABU 原版 20 根 4 小时收盘突破。",
                                        f"原版 ATR 仓位上限 {fraction*100:.2f}%，另受止损预算限制。",
                                        "保护止损为两倍 ATR14，原版 10 根反向突破离场。"]))
    runtime = fast["runtime"]
    runtime["sources"].update(sell["runtime"]["sources"])
    return rules, runtime


def replay(market, rule, direction="both"):
    events = rule["events"]
    opts = {k:v for k,v in rule.items() if k != "events"}
    return engine._replay_prepared(market, events, direction=direction, initial=INITIAL, swing=True,
                                   cooldown_ms=FIVE, risk_pct=RISK, **opts)


def choose(rows):
    qualified = [m for m in rows if m["trades"] >= 3 and m["netPnl"] > INITIAL*m["maxDrawdownPct"]/100]
    return max(qualified, key=lambda m:(m["netPnl"],-m["maxDrawdownPct"]), default=None)


def select_rule(market, rules):
    rows = []
    for key, rule in rules.items():
        for side in DIRECTIONS:
            metrics = replay(market, rule, side)["metrics"]
            rows.append(dict(key=key, direction=side, trades=metrics["trades"], netPnl=metrics["netPnl"],
                             maxDrawdownPct=metrics["maxDrawdownPct"]))
    return dict(start=market.start, end=market.end, candidates=rows, selected=choose(rows))


def stats(result, rule, market, label):
    trades = result["trades"]
    points = {(s,p["time"]):p for s, group in rule["events"].items() for p in group}
    actual = {s:[] for s in market.markets}
    for trade in trades:
        symbol = trade["symbol"]
        setup = points[symbol,trade["signalTime"]]
        actual[symbol].append(dict(setup, time=trade["entryTime"]))
    row = summarize_replay(result, actual, market.start, market.end, RISK)
    for trade, fill in zip(trades, row["fills"]):
        fill.update(signalTime=trade["signalTime"], reference=trade["entryReference"])
    minutes = sum((t["exitTime"]-t["entryTime"])//MINUTE for t in trades)
    return dict(row, label=label, totalHoldMinutes=minutes, avgHoldMinutes=minutes/len(trades) if trades else None)


def evaluate(samples, rules, start, end, training=None):
    if training and training["end"] > start:
        raise ValueError("选择期和检验期交叠。")
    market = engine._prepare(samples, start, end)
    rows = {}
    for key, mode in rules.items():
        rows[key] = stats(replay(market, mode), mode, market, LABELS[key])
    pick = training["selected"] if training else None
    if pick:
        name = LABELS[pick["key"]] + " · " + DIRECTIONS[pick["direction"]]
        mode = rules[pick["key"]]
        chosen = stats(replay(market, mode, pick["direction"]), mode, market, "事前选择 · " + name)
    else:
        name = "空仓"
        mode = dict(events={s:[] for s in samples})
        chosen = stats(replay(market, mode), mode, market, "事前选择 · 空仓" if training else "空仓对照")
    rows["adaptive"] = chosen
    hold = buy_hold(samples, start, end)
    hold.pop("bySymbol")
    days = (end-start)//DAY
    label = f"{days} 天 · {_day(start)} 至 {_day(end-1)[5:]}"
    if training:
        selector = f"用此前 {(start-training['start'])//DAY} 天比较 12 种组合，选择「{name}」。检验期间不再换策略。"
        note = ("训练期没有组合达到收益与回撤门槛，空仓收益为零。" if not pick else
                "期末净收益为正，仍需新行情复核。" if chosen["netPnl"] > 0 else "训练期选出的组合未能在检验期盈利。")
    else:
        label = "ETH 跨期复核 · " + label
        selector = "只复核预定的四种交易方式，未用后续行情挑选策略。"
        note = "样本更早且只有 ETH，单独列示。本段不与双币账户相加。"
    return dict(start=start,end=end,symbols=list(samples),label=label,training=training,selector=selector,
                note=note,variants=rows,hold=hold)


def _day(stamp):
    return datetime.fromtimestamp(stamp/1000,timezone.utc).date().isoformat()


def run(cache, executable):
    if hashlib.sha256((REPORTS/"timing-plan.md").read_bytes()).hexdigest() != PLAN:
        raise ValueError("请核对研究方案版本。")
    samples = load_market(cache)
    start, end = midnight(PERIODS[0][0]), midnight(PERIODS[-1][1])
    rules, runtime = make_signals(samples, start, end, executable)
    windows = []
    for boundary in (PERIODS[1][0], PERIODS[2][0]):
        cut = midnight(boundary)
        training = select_rule(engine._prepare(samples,start,cut), rules)
        windows.append(evaluate(samples,rules,cut,end,training))
    first, last = map(midnight,SANITY)
    sanity = (json.loads((cache/"abu-sanity-20260921-ETH.json").read_text()) if cache
              else load_contract_sample("ETH",first-DAY,last))
    other = {"ETH":sanity}
    check, _ = make_signals(other,first,last,executable)
    windows.append(evaluate(other,check,first,last))
    hashes = {s:fingerprint(raw) for s,raw in samples.items()}
    hashes["sanityETH"] = fingerprint(sanity)
    return dict(venue="okx",market="perp",initial=INITIAL,primary="adaptive",planHash=PLAN,
                runtime=runtime,fingerprints=hashes,windows=windows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--legacy-python", default=os.getenv("ABU_LEGACY_PYTHON"))
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请配置 ABU_LEGACY_PYTHON。")
    data = run(args.cache_dir, args.legacy_python)
    if args.output_dir:
        args.output_dir.mkdir(exist_ok=True, parents=True)
        (args.output_dir/"timing-study.json").write_text(
            json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":"))+"\n",encoding="utf-8")
    else:
        for w in data["windows"]:
            print(w["label"], w["selector"])
            for m in w["variants"].values():
                print(f"{m['label']}  {m['trades']} 笔  净额 {m['netPnl']:+.2f} USDT  回撤 {m['maxDrawdownPct']:.2f}%")


if __name__ == "__main__":
    main()
