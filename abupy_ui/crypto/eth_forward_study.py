"""Offline check of ETH paper policies, plus an exploratory combined rule."""
import argparse
import csv
import json
import math
import os
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import numpy as np

from . import eth_box_study as box, eth_carry, eth_execution_study as reference, eth_forward as forward
from . import execution as ex, execution_study, four_year_study as four, stop_study
from . import monthly, spot_pressure_study

LABELS = {k:v[0] for k,v in forward.POLICIES.items()}
CARRY_LABELS = dict(combined=LABELS["combined"],carry=forward.TRIALS["carry"][0],
                    half="费差回踩 · 仅补单风险减半")


def order_books(core, extra, previous, *, runner=False):
    # The paper selector filters the shadow trades again at each signal timestamp.
    closed = [dict(exitTime=t["exit"],netPnl=t["accountPct"],initialEquity=100,
                   detail=dict(overlap=t["overlap"])) for t in previous]
    books = forward.plans(core,[],closed,runner=runner)
    added = forward.plans([],extra,[],runner=runner)
    for k,orders in added.items():
        if orders:
            books[k] = box.combine(books[k],orders)
    return books


def policy(symbol,event):
    hours,settings = forward.EthAccount._settings(symbol,event)
    return hours*60,settings,Decimal(str(event["decision"]["risk"]))


def _filter(symbol,event,index,ref,fee):
    return event["source"] == "breakout" or forward.safe_flush(event,ref), None


def run(w,case,orders,base,*,source="flush",order_policy=policy):
    r = stop_study.simulate(w,{"ETH":orders},case,"original",order_policy=order_policy,entry_levels=_filter)
    if "unavailable" in r:
        return r
    spot_pressure_study._costs(r)
    trades = r["trades"]
    extra = [t for t in trades if t["source"]==source]
    without_three = box.without_three(extra) if source=="flush" or len(extra)>3 else None
    r.update(compare=reference.compare(r,r if base is None else base), extraN=len(extra),
             extraNet=math.fsum(t["net"] for t in extra),extraW3=without_three,
             activeDays=len({t["entry"]//monthly.DAY for t in trades}))
    if not math.isclose(r["net"],math.fsum(m["net"] for m in r["months"]),abs_tol=1e-7):
        raise ValueError("月度净额与完整账户不一致。")
    return r


def carry_results(w,case,original,signals):
    ref = run(w,case,original,None,source="carry")
    if "unavailable" in ref:
        raise ValueError(ref["unavailable"])
    results = {"combined":ref}
    for name in ("carry","half"):
        extra = signals if name == "carry" else [eth_carry.with_risk(e,.0075) for e in signals]
        orders = box.combine(original,extra)
        result = run(w,case,orders,ref,source="carry")
        if "unavailable" not in result:
            reasons = {e["time"]:e["detail"] for e in extra}
            for trade in result["trades"]:
                if trade["source"] == "carry":
                    trade["detail"] = reasons[trade["signal"]]
            result.update(rawSignals=len(extra), eligibleSignals=len(orders)-len(original))
        results[name] = result
    return results


def cases(w,values,trend,lag,*,runner=False):
    """Build all policies from the same core fills and completed pre-signal history."""
    events,_ = box.books(w,values,trend,lag)
    n = w.index(w.end)
    extra = [e for e in forward.conservative_signals(w.origin,values[:,:n//5],trend[:,:n//15],
                                                      lag,start=w.start) if e["time"] < w.end]
    for case in box.CASES:
        if (case in ("late","allShock")) != (lag==15):
            continue
        base = box.run(w,case,"mid",events)
        if "unavailable" in base:
            raise ValueError(base["unavailable"])
        yield case,base,order_books(events,extra,base["trades"],runner=runner)


def evaluate(market,data,*,carry=False):
    values,trend = data["ETH"]
    if any(not np.array_equal(values[row],market.coins[s].bars[3,4::5])
           for row,s in ((2,"ETH"),(5,"BTC"))):
        raise ValueError("5 分钟参照行情未对齐。")
    labels = CARRY_LABELS if carry else LABELS
    gaps = eth_carry.historical_gaps(market) if carry else {}
    out = {}
    # Fixed follow-up diagnostic. Exclude both years with the most funding
    # signals and restart at 700 U without inheriting any realized sizing gains.
    spans = dict(box.SPANS, since2023=("2023-01-01",box.SPANS["full"][1])) if carry else box.SPANS
    for key,(start,end) in spans.items():
        w = replace(market,start=four.stamp(start),end=four.stamp(end))
        if w.end > market.end or w.index(w.start) < 8*1440:
            raise ValueError("回放历史或预热区间不足。")
        results = {k:{} for k in labels}
        n = w.index(w.end)
        for lag in (5,15):
            if carry:
                additional = [e for e in eth_carry.signals(w.origin,values[:,:n//5],trend[:,:n//15],
                                                           gaps,lag,start=w.start) if e["time"] < w.end]
            for case,base,books in cases(w,values,trend,lag):
                if carry:
                    for name,r in carry_results(w,case,books["combined"],additional).items():
                        results[name][case] = r
                    continue
                for name,orders in books.items():
                    r = run(w,case,orders,base)
                    if name == "mid" and any(r[k]!=base[k] for k in ("n","net","dd","w5")):
                        raise ValueError("实时核心规则与历史基准不一致。")
                    results[name][case] = r
        out[key] = dict(start=start,end=end,results=results)
    return dict(windows=out,labels=labels)


def export(data,directory):
    directory.mkdir(exist_ok=True,parents=True)
    labels = data["labels"]
    carry = "carry" in labels
    prefix,control = ("eth-carry","combined") if carry else ("eth-forward","mid")
    ref_name = "三项合用" if carry else "核心"
    (directory/f"{prefix}-study.json").write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),
                                                    encoding="utf-8")
    with (directory/f"{prefix}-months.csv").open("w",newline="",encoding="utf-8-sig") as f, \
         (directory/f"{prefix}-summary.csv").open("w",newline="",encoding="utf-8-sig") as g:
        rows,totals = csv.writer(f),csv.writer(g)
        header = ["区间","方案","成交条件"]
        rows.writerow(header+["UTC 月","完整月","开仓数","月初权益 U","月末权益 U","月净额 U","月收益 %","月内回撤 %",f"较{ref_name}月净额差 U"])
        totals.writerow(header+["笔数","开仓日","净收益 U","最大回撤 %","完整盈利月","完整亏损月","去前五笔 U",
                                "补充单","补充净额 U","强平","漏单",f"较{ref_name}净增 U","去最佳三段相对权益差 %","无效原因"]+
                        (["费差单去前三 U","全部新增单","新增净额 U","漏单原净额 U","共同交易净额变化 U",
                          "原始费差信号","原信号优先后费差信号"] if carry else []))
        for key,w in data["windows"].items():
            for name,runs in w["results"].items():
                for case,r in runs.items():
                    head = [key,labels[name],ex.CASES[case]]
                    base = w["results"][control][case]
                    comp = r.get("compare",{})
                    totals.writerow(head+[r.get(k) for k in ("n","activeDays","net","dd","positive","negative","w5",
                        "extraN","extraNet","liquidations")]+[comp.get("missed"),r["net"]-base["net"] if comp else None,
                        comp.get("episodes",{}).get("withoutThree"),r.get("unavailable")]+
                        ([r.get("extraW3"),comp.get("new"),comp.get("newNet"),comp.get("missedNet"),
                          comp.get("commonDelta"),r.get("rawSignals"),r.get("eligibleSignals")] if carry else []))
                    ref = {m["month"]:m["net"] for m in base["months"]}
                    for m in r.get("months",[]):
                        rows.writerow(head+[m[k] for k in ("month","complete","entries","open","close","net","pct","dd")]
                                      +[m["net"]-ref[m["month"]]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir",required=True,type=Path)
    parser.add_argument("--legacy-python",default=os.environ.get("ABU_LEGACY_PYTHON"))
    parser.add_argument("--output-dir",required=True,type=Path)
    parser.add_argument("--carry",action="store_true",help="对照三项合用、费差补单和半风险补单")
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("需要 ABU 解释器。")
    market = four.join([execution_study.load_market(args.external_dir,y)
                        for y in (2020,2021,2022,2023,2024,202526)],four.stamp("2020-12-01"))
    export(evaluate(market,four.indicators(market,args.legacy_python),carry=args.carry),args.output_dir)


if __name__=="__main__":
    main()
