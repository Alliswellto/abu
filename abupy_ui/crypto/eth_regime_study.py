"""ETH closed-bar reversal research. Public history only, never sends orders."""
import argparse
import csv
import json
import math
import os
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import numpy as np

from . import eth_execution_study as reference, execution as ex, execution_study
from . import four_year_study as four, monthly, opportunity_study, spot_pressure_study, stop_study
from .eth_box_study import combine, without_three
from .timing import FIVE

CASES = ("base", "allShock")
PLANS = dict(core="原核心", flush="急跌修复单独运行", paired="核心加急跌修复",
             day="补充单持有 24 小时", two="补充单持有 48 小时", restored="补充单已回到前区间",
             capped="补充单限制止损距离", conservative="回到前区间且限制止损距离")


def flush_signals(origin, values, trend, lag=5, *, start=None):
    """Use closed 5m ETH OHLC features and the latest *completed* 15m ATR.

    Values are ABU [high, low, close, volume, MA5, BTC close]. Trend contains
    [MA20, ATR14]. No padding is required at non-15-minute boundaries. Pass
    the entire available warmup for the one-hour signal refractory period.
    """
    if (origin % (3*FIVE) or lag not in (5,15) or values.ndim != 2 or values.shape[0] != 6
            or trend.shape != (2,values.shape[1]//3)):
        raise ValueError("需要 15 分钟对齐的起点、完整的 5 分钟线及已收盘的 15 分钟指标。")
    high, _, close, volume, fast, _ = values
    first = 299 + lag//5
    if start is not None:
        first = max(first, (start-origin+FIVE-1)//FIVE-1)
    i = np.arange(first,len(close))
    j = i-lag//5
    atr = trend[1,(i+1)//3-1]
    total = np.r_[0., np.cumsum(volume, dtype=float)]
    hour = total[j+1]-total[j-11]
    prior_day = total[j-11]-total[j-299]
    spike = (prior_day > 0) & (24*hour > 2*prior_day)
    decline = close[j]/close[j-48]-1 <= -.06
    cross = (close[i]>fast[i]) & (close[i-1]<=fast[i-1])
    valid = np.isfinite(atr) & (atr>0) & np.isfinite(high[i]) & (high[i]>=close[i])
    positions = np.flatnonzero(spike & decline & cross & valid)
    result = []
    last = -12
    for z in positions:
        k = int(i[z])
        if k < last+12:
            continue
        last = k
        result.append(dict(time=origin+(k+1)*FIVE, direction="long", source="flush", score=1,
                           level=float(high[k]), price=float(close[k]), atr=float(atr[z])))
    return result


def policy(hold):
    core = reference.policy("mid")
    def plan(symbol,event):
        if event["source"]=="breakout":
            return core(symbol,event)
        if symbol!="ETH" or event["source"]!="flush" or event["direction"]!="long":
            raise ValueError("补充交易仅支持 ETH 急跌后做多。")
        return hold*60, ex.Management(reinvest=True), D(".015")
    return plan


def restored(origin, values, signals, lag):
    """Require recovery of the 48-hour closing-price low preceding the decline."""
    close = values[2]
    result = []
    for event in signals:
        i = (event["time"]-origin)//FIVE-1
        end = i-lag//5-48
        if end >= 575 and close[i] > close[end-575:end+1].min():
            result.append(event)
    return result


def distance_ok(event, price):
    """Require a strict distance below 8% at both signal and entry."""
    return 0 < 3*event["atr"] < .08*float(price)


def conservative_signals(origin, values, trend, lag=5, *, start=None):
    """Recovery above prior support, plus an initial ATR screen. Recheck at fill."""
    events = flush_signals(origin,values,trend,lag,start=start)
    return [e for e in restored(origin,values,events,lag) if distance_ok(e,e["level"])]


def _distance_filter(symbol, event, index, ref, fee):
    return (event["source"]=="breakout" or distance_ok(event, ref)), None


def simulate(w, case, events, hold, baseline=None, *, capped=False):
    r = stop_study.simulate(w, {"ETH":events}, case, "original", order_policy=policy(hold),
                            entry_levels=_distance_filter if capped else None)
    if "unavailable" in r:
        return r
    trades = r["trades"]
    added = [t for t in trades if t["source"]=="flush"]
    spot_pressure_study._costs(r)
    if not math.isclose(r["net"],math.fsum(m["net"] for m in r["months"]),abs_tol=1e-7):
        raise ValueError("月度权益与逐笔损益不匹配。")
    r.update(activeDays=len({t["entry"]//monthly.DAY for t in trades}),
             extraN=len(added), extraNet=math.fsum(t["net"] for t in added),
             extraW3=without_three(added), w3=without_three(trades),
             extraCost=math.fsum(t["fees"]+t["slip"]-t["funded"] for t in added))
    baseline = r if baseline is None else baseline
    r.update(compare=reference.compare(r,baseline),delta=r["net"]-baseline["net"])
    return r


def assess(core, result):
    """Strict extra-opportunity check. Never use this score to open positions."""
    if "unavailable" in result or "unavailable" in core:
        return False
    return (result["extraN"]>3 and result["extraW3"]>0 and result["net"]>core["net"]
            and result["activeDays"]>core["activeDays"] and result["n"]>core["n"]
            and result["dd"]<=core["dd"] and not result["liquidations"]
            and (result["compare"]["episodes"]["withoutThree"] or 0)>0)


def evaluate(market, data):
    values, trend = data["ETH"]
    if (set(market.coins)!={"ETH","BTC"} or
            not np.array_equal(values[5],market.coins["BTC"].bars[3,4::5]) or
            not np.array_equal(values[2],market.coins["ETH"].bars[3,4::5])):
        raise ValueError("ETH 行情及 BTC 参照必须使用同一时间轴。")
    windows = {}
    for key,(start,end) in spot_pressure_study.SPANS.items():
        w = replace(market,start=four.stamp(start),end=four.stamp(end))
        if w.end > market.end or w.index(w.start)<630*5:
            raise ValueError("区间未覆盖或预热数据不足。")
        n = w.index(w.end)
        v, t = values[:,:n//5], trend[:,:n//15]
        results = {k:{} for k in PLANS}
        for case in CASES:
            lag = 5 if case=="base" else 15
            signals = opportunity_study.signals(w.origin,v,t,lag)["multi"]
            core = [reference.annotate(w,e) for e in signals if w.start<=e["time"]<w.end]
            extra = [e for e in flush_signals(w.origin,v,t,lag,start=w.start) if e["time"]<w.end]
            base = simulate(w,case,core,72)
            if "unavailable" in base:
                raise ValueError("缺少原核心回放数据。")
            results["core"][case] = base
            paired = combine(core,extra)
            filtered = combine(core,restored(w.origin,v,extra,lag))
            limited = combine(core,[e for e in extra if distance_ok(e,e["level"])])
            guarded = combine(core,conservative_signals(w.origin,v,t,lag,start=w.start))
            for name,events,hold in (("flush",extra,72),("paired",paired,72),("day",paired,24),
                                     ("two",paired,48),("restored",filtered,72),
                                     ("capped",limited,72),("conservative",guarded,72)):
                result = simulate(w,case,events,hold,base,capped=name in ("capped","conservative"))
                result["passed"] = name!="flush" and assess(base,result)
                results[name][case] = result
        windows[key] = dict(start=start,end=end,results=results)
    passed = all(w["results"]["paired"][case]["passed"] for w in windows.values() for case in CASES)
    return dict(labels=PLANS,windows=windows,passed=passed)


def export(data, directory):
    directory.mkdir(parents=True,exist_ok=True)
    (directory/"eth-regime.json").write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),
                                             encoding="utf-8")
    with (directory/"eth-regime-months.csv").open("w",newline="",encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["区间","方案","条件","UTC 月","整月","开仓笔数","月初权益 U","月末权益 U",
                         "月净收益 U","月收益率 %","月内回撤 %","当月原核心净收益 U","净收益差 U"])
        for key,w in data["windows"].items():
            for name,runs in w["results"].items():
                for case,r in runs.items():
                    core = {m["month"]:m["net"] for m in w["results"]["core"][case]["months"]}
                    for m in r.get("months",[]):
                        net = core[m["month"]]
                        writer.writerow([key,PLANS[name],ex.CASES[case]]+
                            [m[k] for k in ("month","complete","entries","open","close","net","pct","dd")]+
                            [net,m["net"]-net])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir",type=Path,required=True)
    parser.add_argument("--output-dir",type=Path,required=True)
    parser.add_argument("--legacy-python",default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请指定 ABU 原版解释器。")
    market = four.join([execution_study.load_market(args.external_dir,y)
                        for y in (2020,2021,2022,2023,2024,202526)], four.stamp("2020-12-01"))
    export(evaluate(market,four.indicators(market,args.legacy_python)),args.output_dir)


if __name__=="__main__":
    main()
