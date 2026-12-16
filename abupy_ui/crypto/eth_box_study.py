"""Paired ETH-only consolidation experiments. No live or paper order paths."""
import argparse
import csv
import json
import math
import os
from bisect import bisect_right
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import numpy as np

from . import eth_execution_study as reference, eth_signal_screen as screen
from . import execution as ex, execution_study, four_year_study as four, monthly
from . import opportunity_study, spot_pressure_study, stop_study, tactics_study
from .returns_study import CASES
from .timing import MINUTE

SPANS = dict(spot_pressure_study.SPANS, full=("2021-01-01", "2026-12-14"))
LABELS = dict(mid="原核心 · 1.25 倍", mixed="核心加箱体", box="仅箱体", fixed="重叠时固定降仓",
              adaptive="按过去一年调整风险", admit="箱体盈利后才增频",
              votes="箱体另有两种确认", repeat="箱体等一小时再确认", parity="箱体同风险同止盈",
              same="仅同根信号降仓", uniform="全部降至 1.5%", half="半年观察", twice="两年观察",
              retest="箱体 · 回踩入场", short="箱体 · 最长 6 小时", day="箱体 · 最长 24 小时",
              long="箱体 · 最长 72 小时", width="箱体 · 等宽止损", edge="箱体 · 边沿止损",
              trail="箱体 · 跟踪余仓", classic="原核心 · 1 倍", classicCut="1 倍加固定降仓",
              wide="原核心 · 1.5 倍", wideCut="1.5 倍加固定降仓")
DAYS = dict(half=180, adaptive=365, twice=730)
ALONE = {"box","retest","short","day","long","width","edge","trail"}


def _closed_hits(w, boxes):
    times = {"long":[], "short":[]}
    for hit, _, _, _, _, e in ex.touches(w, {"ETH":boxes}, allow_shorts=True):
        times[e["direction"]].append(w.stamp(hit+1))
    return times


def qualify(w, boxes, candidates):
    """Additional evidence must already be known at the box signal close."""
    sets = [{(e["time"], e["direction"]) for e in candidates[k]}
            for k in ("flat", "scaled", "adaptive")]
    hits = _closed_hits(w,boxes)
    result = []
    for e in boxes:
        stamp, side = e["time"], e["direction"]
        votes = sum((stamp,side) in signals for signals in sets)
        times = hits[side]
        index = bisect_right(times,stamp-60*MINUTE)
        repeat = index > 0 and times[index-1] >= stamp-240*MINUTE
        result.append(dict(e,votes=votes,repeat=repeat))
    return result


def tag(w, core, boxes):
    """A closed setup is known immediately. A touch becomes known one minute later."""
    times = _closed_hits(w,boxes)
    formed = {(e["time"],e["direction"]) for e in boxes}
    result = []
    for e in core:
        stamp, side = e["time"], e["direction"]
        stamps = times[side]
        n = bisect_right(stamps, stamp)
        recent = n > 0 and stamps[n-1] > stamp-240*MINUTE
        same = (stamp,side) in formed
        result.append(dict(e, recent=recent, same=same, overlap=recent or same))
    return result


def past(stamp, history, days, trim=0):
    """Return percent growth on completed shadow trades only, never the current exit."""
    returns = [math.log1p(t["accountPct"]/100) for t in history
               if stamp-days*monthly.DAY <= t["exit"] < stamp]
    if len(returns) < 6:
        return len(returns), None
    if trim:
        returns = sorted(returns, reverse=True)[trim:]
    return len(returns), 100*math.expm1(math.fsum(returns))


def combine(core, boxes):
    booked = {e["time"] for e in core}
    return sorted(core + [e for e in boxes if e["time"] not in booked], key=lambda e:e["time"])


def structure(mode, e, ref):
    px, upper, lower = D(str(ref)), D(str(e["upper"])), D(str(e["lower"]))
    side = ex.engine.SIGNS[e["direction"]]
    if mode == "width":
        distance = upper-lower
    elif mode == "edge":
        edge = upper if side == 1 else lower
        distance = min(side*(px-edge), px*D(".08"))
    else:
        raise ValueError("未知箱体止损规则。")
    distance = max(distance, px*D(".009"))
    return px-side*distance, px+side*distance


def without_three(trades):
    values = [t["net"] for t in trades]
    return math.fsum(values)-math.fsum(sorted((n for n in values if n > 0), reverse=True)[:3])


def overlap(trades, core):
    """Ex-post attribution only. Never feed these labels back into the order book."""
    labels = dict(free="空仓可入场", held="已有同向持仓", opposite="已有反向持仓",
                  same="与核心同时开仓", cooldown="冷却中", reserved="等待核心成交")
    groups = {k:[] for k in labels}
    for t in trades:
        ts, key = t["entry"], "free"
        for other in core:
            if ts == other["entry"]:
                key = "same"
            elif other["entry"] < ts < other["exit"]:
                key = "held" if t["direction"] == other["direction"] else "opposite"
            elif other["exit"] <= ts < other["exit"]+60*MINUTE:
                key = "cooldown"
            elif other.get("hit",other["entry"]) <= ts < other["entry"]:
                key = "reserved"
            else:
                continue
            break
        groups[key].append(t)
    out = []
    for key, group in groups.items():
        net = math.fsum(t["net"] for t in group)
        cost = math.fsum(t["fees"]+t["slip"]-t["funded"] for t in group)
        out.append(dict(key=key, label=labels[key], n=len(group), net=net, cost=cost,
                        gross=net+cost, w3=without_three(group)))
    return out


def missed(core, combined):
    """Describe the combined account at each skipped core touch, for attribution only."""
    fills = {(t["signal"], t["direction"]) for t in combined}
    out = []
    for t in core:
        if (t["signal"], t["direction"]) in fills:
            continue
        hit = t["hit"]
        other = next((v for v in combined if v["hit"] <= hit < v["exit"]+60*MINUTE), None)
        status = ("未匹配占用" if other is None else "等待成交" if hit < other["entry"]
                  else "持仓中" if hit < other["exit"] else "冷却中")
        out.append((t, other, status))
    return out


def _export_missed(data, output):
    with (output/"eth-box-missed.csv").open("w",newline="",encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["区间","成交条件","原信号 UTC","原触价 UTC","原开仓 UTC","原方向","原净额 U",
                         "合并策略触价时状态","占用来源","对应开仓 UTC","对应平仓 UTC","对应方向",
                         "对应整单净额 U（同笔勿重复累计）"])
        for key,w in data["windows"].items():
            for case,r in w["results"]["mixed"].items():
                if "unavailable" in r:
                    continue
                rows = missed(w["results"]["mid"][case]["trades"], r["trades"])
                if len(rows) != r["compare"]["missed"] or not math.isclose(
                        math.fsum(t["net"] for t,_,_ in rows), r["compare"]["missedNet"], abs_tol=1e-7):
                    raise ValueError("缺失成交明细与账户比较不一致。")
                for t,v,status in rows:
                    dates = [monthly.utc(t[k]).isoformat() for k in ("signal","hit","entry")]
                    occupied = ([v["source"],monthly.utc(v["entry"]).isoformat(),
                                 monthly.utc(v["exit"]).isoformat(),v["direction"],v["net"]]
                                if v else [None]*5)
                    writer.writerow([key,data["cases"][case]]+dates+[t["direction"],t["net"],status]+occupied)


def _instructions(e, name, history):
    if e["source"] == "box":
        return dict(e, pullback=name == "retest", reduced=False)
    n, growth = past(e["time"], history, DAYS[name]) if name in DAYS and e["overlap"] else (0,None)
    reduced = (name == "uniform" or (name == "same" and e["same"])
               or (name in ("fixed","classicCut","wideCut") and e["overlap"])
               or (growth is not None and growth < 0))
    return dict(e, reduced=reduced, lookbackCount=n, lookbackPct=growth, pullback=False)


def _explain(name, event):
    if event["source"] == "box":
        return ("12 小时箱体后，4 小时同向变动至少 3%，均量达到前一日两倍，双币方向一致。"
                + ("触价后等回踩。" if event["pullback"] else "触价入场。")
                + (f"另有 {event['votes']} 种同向条件成立。" if name == "votes" else "")
                + ("此前 1 至 4 小时内同向触价已经确认。" if name == "repeat" else "")
                + ("与核心使用相同止盈规则，风险预算 3%。" if name == "parity" else "箱体风险预算 1.5%。"))
    condition = ("同一根线出现同向箱体信号" if event["same"] else
                 "过去四小时内箱体同向触价" if event["recent"] else "未见同向箱体确认")
    if event["overlap"] and name in DAYS:
        growth = event["lookbackPct"]
        score = "不足 6 笔" if growth is None else f"复合收益 {growth:+.2f}%"
        condition += f"，过去 {DAYS[name]} 天已平仓 {event['lookbackCount']} 笔，{score}"
    return condition + ("。本次风险预算降到 1.5%。" if event["reduced"] else "。本次风险预算 3%。")


def run(w, case, name, orders, history=()):
    if name not in LABELS:
        raise ValueError("未知方案。")
    group = "base" if name in ("classic","classicCut") else "space" if name in ("wide","wideCut") else "mid"
    core_policy = reference.policy(group)
    book = [_instructions(e,name,history) for e in orders]
    lookup = {e["time"]:e for e in book}
    if len(lookup) != len(book):
        raise ValueError("同一时点只能保留一个信号。")

    def policy(symbol,e):
        if e["source"] == "box":
            if name == "parity":
                hold, settings, _ = core_policy(symbol,e)
                return hold, settings, D(".03")
            hold, settings, cap = screen._policy(symbol,e)
            hold = {"short":360, "day":1440, "long":4320}.get(name,hold)
            if name == "trail":
                settings = replace(settings, lock="trail")
            return hold, settings, cap
        hold, settings, cap = core_policy(symbol,e)
        return hold, settings, D(".015") if e["reduced"] else cap

    def levels(symbol,e,index,ref,fee):
        return True, structure(name,e,ref)

    r = stop_study.simulate(w, {"ETH":book}, case, "original", order_policy=policy,
                            entry_model=tactics_study.enter,
                            entry_levels=levels if name in ("width","edge") else None)
    if "unavailable" in r:
        return r
    ts = r["trades"]
    for t in ts:
        e = lookup[t["signal"]]
        t.update(overlap=e.get("overlap",False), reduced=e["reduced"], same=e.get("same",False),
                 lookbackPct=e.get("lookbackPct"), lookbackCount=e.get("lookbackCount",0),
                 explanation=_explain(name,e))
    added = [t for t in ts if t["source"] == "box"]
    r.update(activeDays=len({t["entry"]//monthly.DAY for t in ts}),
             lowerN=sum(t["reduced"] for t in ts), extraN=len(added),
             extraNet=math.fsum(t["net"] for t in added), extraW3=without_three(added),
             w3=without_three(ts), overlapN=sum(t["overlap"] for t in ts))
    spot_pressure_study._costs(r)
    return r


def books(w, values, trend, lag):
    if lag not in (5,15):
        raise ValueError("参考滞后必须为 5 或 15 分钟。")
    n = w.index(w.end)
    v, t = values[:, :n//5], trend[:, :n//15]
    candidates = opportunity_study.signals(w.origin,v,t,lag)
    core = [reference.annotate(w,e) for e in candidates["multi"]
            if w.start <= e["time"] < w.end]
    boxes = screen._books(w,v,t,"base" if lag == 5 else "allShock")["box"]
    for e in boxes:
        # The last 48 bars belong to the expansion, outside the prior range.
        end = w.index(e["time"])//5 - (lag-5)//5 - 48
        e.update(upper=float(v[0,end-144:end].max()), lower=float(v[1,end-144:end].min()))
    return tag(w,core,boxes), qualify(w,boxes,candidates)


def _scenario(w, case, core, boxes):
    combined = combine(core,boxes)
    confirmed = {
        "votes": combine(core,[e for e in boxes if e["votes"] >= 2]),
        "repeat": combine(core,[e for e in boxes if e["repeat"]]),
        "parity": combine(core,[reference.annotate(w,e) for e in boxes]),
    }
    base = run(w,case,"mid",core)
    mixed = run(w,case,"mixed",combined)
    if "unavailable" in base:
        raise ValueError("核心基准缺失，无法作配对比较。")
    out = dict(mid=base, mixed=mixed)
    history = [t for t in base["trades"] if t["overlap"]]
    for name in LABELS:
        if name in out:
            continue
        orders = boxes if name in ALONE else confirmed.get(name,core)
        if name == "admit":
            if "unavailable" in mixed:
                out[name] = dict(unavailable=mixed["unavailable"])
                continue
            shadow = [t for t in mixed["trades"] if t["source"] == "box"]
            eligible = [e for e in boxes if (past(e["time"],shadow,365,trim=3)[1] or 0)>0]
            orders = combine(core,eligible)
        out[name] = run(w,case,name,orders,history)
    for r in out.values():
        if "unavailable" in r:
            continue
        r["compare"] = reference.compare(r,base)
        if not math.isclose(r["net"],math.fsum(m["net"] for m in r["months"]),abs_tol=1e-7):
            raise ValueError("月度结算与账户净额不一致。")
    return out


def evaluate(market, data):
    values, trend = data["ETH"]
    if (set(market.coins) != {"BTC","ETH"} or
            not np.array_equal(values[5], market.coins["BTC"].bars[3,4::5])):
        raise ValueError("需要同一时间轴上的 ETH、BTC 行情。")
    windows = {}
    for key,(start,end) in SPANS.items():
        w = replace(market, start=four.stamp(start), end=four.stamp(end))
        if w.end > market.end or w.index(w.start) < 580*5:
            raise ValueError("时间范围或预热数据不足。")
        results = {name:{} for name in LABELS}
        groups = {}
        for lag in (5,15):
            core, boxes = books(w,values,trend,lag)
            for case in CASES:
                if (case in ("late","allShock")) != (lag==15):
                    continue
                scenario = _scenario(w,case,core,boxes)
                for name,r in scenario.items():
                    results[name][case] = r
                groups[case] = (overlap(scenario["box"]["trades"],scenario["mid"]["trades"])
                                if "unavailable" not in scenario["box"] else [])
        windows[key] = dict(start=start,end=end,results=results,overlap=groups)
    return dict(labels=LABELS,cases={k:ex.CASES[k] for k in CASES},windows=windows)


def _web_data(data):
    """Share identical fills across scenarios and omit unused fields on the offline page."""
    fields = ("entry","exit","signal","reason","source","direction","net","accountPct","explanation",
              "riskPct","price","stop","target","fees","slip","funded","reduced")
    fills, windows = {}, {}
    for key,w in data["windows"].items():
        results, conflicts = {}, {}
        for name,runs in w["results"].items():
            results[name] = {}
            for case,r in runs.items():
                ids = []
                for trade in r.get("trades",[]):
                    row = tuple(trade[k] for k in fields)
                    ids.append(fills.setdefault(row,len(fills)))
                results[name][case] = dict(r,trades=ids)
                if name == "mixed" and "unavailable" not in r:
                    conflicts[case] = [dict(hit=t["hit"],direction=t["direction"],net=t["net"],status=status,
                                            source=v and v["source"],entry=v and v["entry"],otherNet=v and v["net"])
                                       for t,v,status in missed(w["results"]["mid"][case]["trades"], r["trades"])]
        windows[key] = dict(w,results=results,conflicts=conflicts)
    return dict(data,windows=windows,fills=[dict(zip(fields,row)) for row in fills])


def export(data, output):
    output.mkdir(parents=True,exist_ok=True)
    _export_missed(data, output)
    raw = json.dumps(data,allow_nan=False,ensure_ascii=False,separators=(",",":"))
    template = Path(__file__).with_name("eth_box_template.html").read_text(encoding="utf8")
    (output/"eth-box.json").write_text(raw,encoding="utf8")
    web = json.dumps(_web_data(data),allow_nan=False,ensure_ascii=False,separators=(",",":"))
    (output/"eth-box.html").write_text(template.replace("__ETH_BOX__",web.replace("<",r"\u003c")),encoding="utf8")
    with (output/"eth-box.csv").open("w",newline="",encoding="utf-8-sig") as a, \
         (output/"eth-box-months.csv").open("w",newline="",encoding="utf-8-sig") as b, \
         (output/"eth-box-trades.csv").open("w",newline="",encoding="utf-8-sig") as c:
        totals, months, trades = map(csv.writer,(a,b,c))
        start = ["区间","方案","条件"]
        totals.writerow(start+["笔数","开仓日","日均笔数","盈利笔数","净额 U","最大回撤 %","盈利整月",
            "亏损整月","去前三笔 U","去前五笔 U","强平","核心降仓数","箱体笔数","箱体净额 U","箱体去前三笔 U",
            "相对核心净增 U","共同成交净变化 U","新增成交 U","错过成交原净额 U","剔除最有利三组后相对权益差 %","不可用"])
        months.writerow(start+["UTC 月","完整月","开仓数","月初 U","月末 U","月净额 U","收益率 %","月内回撤 %"])
        trades.writerow(start+["信号 UTC","触价 UTC","开仓 UTC","减仓 UTC","退出 UTC","来源","方向","开仓价","止损",
            "首个目标","数量 ETH","减仓量 ETH","减仓价","退出价","退出原因","保证金 %","风险预算 %","计划风险 %",
            "风险下调","已平样本数","样本复合回报 %","手续费 U","滑点 U","资金费净收 U","本单净额 U","权益变化 %","余额 U","说明"])
        for key,w in data["windows"].items():
            for name,runs in w["results"].items():
                for case,r in runs.items():
                    head = [key,data["labels"][name],data["cases"][case]]
                    comp = r.get("compare",{})
                    delta = r["net"]-w["results"]["mid"][case]["net"] if comp else None
                    totals.writerow(head+[r.get(k) for k in ("n","activeDays","daily","wins","net","dd","positive",
                        "negative","w3","w5","liquidations","lowerN","extraN","extraNet","extraW3")]
                        +[delta,comp.get("commonDelta"),comp.get("newNet"),comp.get("missedNet"),
                          comp.get("episodes",{}).get("withoutThree"),r.get("unavailable")])
                    for m in r.get("months",[]):
                        months.writerow(head+[m[k] for k in ("month","complete","entries","open","close","net","pct","dd")])
                    for t in r.get("trades",[]):
                        dates = [monthly.utc(t[k]).isoformat() if t[k] is not None else None
                                 for k in ("signal","hit","entry","partAt","exit")]
                        trades.writerow(head+dates+[t[k] for k in ("source","direction","price","stop","target","q",
                            "partQ","partPrice","exitPrice","reason","marginPct","capPct","riskPct","reduced",
                            "lookbackCount","lookbackPct","fees","slip","funded","net","accountPct","balance","explanation")])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir",type=Path,required=True)
    parser.add_argument("--output-dir",type=Path,required=True)
    parser.add_argument("--legacy-python",default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请指定原版 ABU 解释器。")
    sources = [execution_study.load_market(args.external_dir,y) for y in (2020,2021,2022,2023,2024,202526)]
    w = four.join(sources,four.stamp("2020-12-01"))
    del sources
    export(evaluate(w,four.indicators(w,args.legacy_python)),args.output_dir)
    print(args.output_dir/"eth-box.html")


if __name__ == "__main__":
    main()
