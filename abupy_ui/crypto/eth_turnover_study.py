"""ETH-only comparison of turnover, first profit sizing and margin. Research only."""
import argparse
import csv
import json
import math
import os
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from statistics import median

import numpy as np

from . import eth_box_study as box, eth_forward_study as study
from . import execution as ex, execution_study, four_year_study as four, monthly
from .timing import FIVE, MINUTE

LABELS = dict(combined="三项合用",runner="突破留仓",margin="突破用足保证金上限",
              session="时段突破单独",restart="周趋势再启动单独",joined="三项合用加周趋势再启动")


def _event(origin,values,trend,i,side,source):
    high,low,close=values[:3]
    stamp=int(origin+(i+1)*FIVE)
    return dict(time=stamp,source=source,direction="long" if side>0 else "short",score=1,
                level=float(high[i] if side>0 else low[i]),price=float(close[i]),
                atr=float(trend[1,(i+1)//3-1]))


def restart(w,values,trend,lag):
    """After conflict on the 24h horizon, look for a 4h impulse in the weekly direction."""
    _,_,c,_,ma,btc=values
    slow,atr=trend
    i=np.arange(max(2016+lag//5,(w.start-w.origin)//FIVE-1),len(c)-1)
    j=i-lag//5
    q=(i+1)//3-1
    valid=(atr[q]>0)&(3*atr[q]<.08*c[i])
    orders=[]
    for d in (1,-1):
        daily=(d*(c[j]-c[j-288])>0)&(d*(btc[j]-btc[j-288])>0)
        week=(d*(c[j]/c[j-2016]-1)>.05)&(d*(btc[j]/btc[j-2016]-1)>.03)
        impulse=(d*(c[j]/c[j-48]-1)>=.025)&(d*(btc[j]/btc[j-48]-1)>=.0175)
        aligned=(d*(c[i]-ma[i])>0)&(d*(c[i]-slow[q])>0)
        hits=i[valid & week & ~daily & impulse & aligned]
        # Compare with the preceding raw hit, including suppressed signals.
        for k in hits[np.diff(hits,prepend=-100)>36]:
            e=_event(w.origin,values,trend,k,d,"restart")
            orders.append(dict(e,marketAt=e["time"]+MINUTE))
    return sorted(orders,key=lambda e:e["time"])


def session(w,values,trend,lag):
    """First aligned close through an opening range in each UTC 8-hour block."""
    high,low,c,_,ma,btc=values
    slow,atr=trend
    start=(w.start-w.origin)//FIVE
    if start<288+lag//5 or start%96 or len(c)%96:
        raise ValueError("时段突破需要完整的 UTC 8 小时区间和预热行情。")
    a=np.arange(start,len(c),96)[:,None]
    opening=a+np.arange(12)
    top=high[opening].max(axis=1)[:,None]
    bottom=low[opening].min(axis=1)[:,None]
    i=a+np.arange(12,72)
    j=i-lag//5
    q=(i+1)//3-1
    up=(c[i]>top)&(c[i]>ma[i])&(c[i]>slow[q])
    down=(c[i]<bottom)&(c[i]<ma[i])&(c[i]<slow[q])
    d=np.where(up,1,np.where(down,-1,0))
    ok=((atr[q]>0)&(3*atr[q]<.08*c[i])&(d*(btc[j]-btc[j-12])>0)
        &(d*(btc[j]-btc[j-288])>0)&(d*(c[j]-c[j-288])>0))
    rows=np.flatnonzero(ok.any(axis=1))
    return [_event(w.origin,values,trend,i[r,k],d[r,k],"session")
            for r,k in zip(rows,np.argmax(ok[rows],axis=1))]


def _policy(symbol,e):
    if e["source"] in ("session","restart"):
        hours=6 if e["source"]=="session" else 12
        return hours*60,ex.Management(reinvest=True),Decimal(".015")
    return study.policy(symbol,e)


def _margin(symbol,e):
    hold,settings,risk=study.policy(symbol,e)
    return hold,settings,None if e["source"]=="breakout" else risk


def _stats(r):
    if "unavailable" in r:
        return
    trades=r["trades"]
    costs=math.fsum(t["fees"]+t["slip"]-t["funded"] for t in trades)
    r.update(meanNet=r["net"]/len(trades) if trades else None,
             medianNet=median(t["net"] for t in trades) if trades else None,
             costs=costs,grossNet=r["net"]+costs)


def evaluate(market,data):
    values,trend=data["ETH"]
    if any(not np.array_equal(values[row],market.coins[s].bars[3,4::5])
           for row,s in ((2,"ETH"),(5,"BTC"))):
        raise ValueError("5 分钟参照行情未对齐。")
    windows={}
    for key,(start,end) in box.SPANS.items():
        w=replace(market,start=four.stamp(start),end=four.stamp(end))
        if w.end>market.end or w.index(w.start)<8*1440:
            raise ValueError("回放历史或预热区间不足。")
        n=w.index(w.end)
        results={k:{} for k in LABELS}
        for lag in (5,15):
            args=w,values[:,:n//5],trend[:,:n//15],lag
            pulse=restart(*args)
            daily=session(*args)
            for case,_,books in study.cases(w,values,trend,lag,runner=True):
                original=books["combined"]
                base=study.run(w,case,original,None,source="restart")
                if "unavailable" in base:
                    raise ValueError(base["unavailable"])
                results["combined"][case]=base
                _stats(base)
                for name,events in (("runner",books["runner"]),("margin",original),
                                    ("session",daily),("restart",pulse),("joined",box.combine(original,pulse))):
                    result=study.run(w,case,events,base,source="session" if name=="session" else "restart",
                                     order_policy=_margin if name=="margin" else _policy)
                    _stats(result)
                    results[name][case]=result
        windows[key]=dict(start=start,end=end,results=results)
    return dict(windows=windows,labels=LABELS)


def export(data,path):
    path.mkdir(parents=True,exist_ok=True)
    (path/"eth-turnover.json").write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding="utf-8")
    with (path/"eth-turnover.csv").open("w",newline="",encoding="utf-8-sig") as f, \
            (path/"eth-turnover-months.csv").open("w",newline="",encoding="utf-8-sig") as g:
        rows,months=csv.writer(f),csv.writer(g)
        head=["区间","策略","成交条件"]
        rows.writerow(head+["笔数","开仓天数","日均笔数","平均保证金 %","毛价差 U","总成本 U","净额 U",
                           "单均 U","单笔中位数 U","最大回撤 %","最差单笔 %","强平","盈利月","亏损月","月收益中位数 %",
                           "较三项合用净增 U","去最佳三段相对权益差 %","无效原因"])
        months.writerow(head+["UTC 月","完整月","开仓数","月初权益 U","月末权益 U","净收益 U","收益率 %","月内回撤 %"])
        for key,w in data["windows"].items():
            days=(four.stamp(w["end"])-four.stamp(w["start"]))//monthly.DAY
            for name,runs in w["results"].items():
                for case,r in runs.items():
                    h=[key,LABELS[name],ex.CASES[case]]
                    if "unavailable" in r:
                        rows.writerow(h+[None]*17+[r["unavailable"]])
                        continue
                    b=w["results"]["combined"][case]
                    rows.writerow(h+[r["n"],r["activeDays"],r["n"]/days]+[r[k] for k in
                                  ("averageMargin","grossNet","costs","net","meanNet","medianNet","dd","worstPct",
                                   "liquidations","positive","negative","medianMonth")]+
                                  [r["net"]-b["net"],r["compare"]["episodes"]["withoutThree"],None])
                    for m in r["months"]:
                        months.writerow(h+[m[k] for k in ("month","complete","entries","open","close","net","pct","dd")])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir",required=True,type=Path)
    parser.add_argument("--legacy-python",default=os.environ.get("ABU_LEGACY_PYTHON"))
    parser.add_argument("--output-dir",required=True,type=Path)
    args=parser.parse_args()
    if not args.legacy_python:
        parser.error("需要 ABU 解释器。")
    market=four.join([execution_study.load_market(args.external_dir,y)
                      for y in (2020,2021,2022,2023,2024,202526)],four.stamp("2020-12-01"))
    export(evaluate(market,four.indicators(market,args.legacy_python)),args.output_dir)


if __name__=="__main__":
    main()
