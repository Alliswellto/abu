"""Offline ETH-only entry/exit comparison. BTC is a trend reference, never an order."""
import argparse
import csv
import json
import math
import os
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import numpy as np

from . import eth_frequency_audit, eth_signal_screen
from . import execution as ex, execution_study, four_year_study as four, monthly
from . import opportunity_study, pivot_study, spot_pressure_study, stop_study, tactics_study
from .returns_study import CASES

SELECTED = "joint"
TARGETS = {"base":"原突破", "mid":"按空间 1.25 倍", "space":"按空间 1.5 倍"}
MODES = {"Limit":"限价", "Queue":"限价（穿过 0.05%）",
         "LimitRetry":"限价加补救", "QueueRetry":"限价加补救（穿过 0.05%）"}
LABELS = {key: label + (" · 市价" if key != "base" else "") for key, label in TARGETS.items()}
# Compare each limit exit to a market reduction at its own target.
PASSIVE = {}
for key, label in TARGETS.items():
    for suffix, mode in MODES.items():
        LABELS[key + suffix] = label + " · " + mode
        PASSIVE[key + suffix] = (key, suffix[0].lower() + suffix[1:])
LABELS.update(entry="只改入场", target="只改首个止盈", joint="回踩与延后减仓",
              spaceWait="回踩入场 · 按空间减仓（探索）", guard="组合加提前保护",
              signal="组合加信号线止损", recovery="组合加补充入场", rolling="按月选择（探索）")
REFS = {name: "base" for name in LABELS}
REFS.update({name: group for name, (group, _) in PASSIVE.items()})
REFS["recovery"] = SELECTED


def annotate(market, event):
    """Confirm the opposing ETH swing using data strictly before signal time."""
    index = market.index(event["time"])
    _, point = pivot_study.levels(market, "ETH", event, index, event["level"], 15)
    direction = int(ex.engine.SIGNS[event["direction"]])
    distance = max(3*event["atr"], .009*event["level"])
    obstacle = point is not None and direction*(point.price-event["level"]) < distance
    return dict(event, barrier=point.price if point else None,
                confirmed=point.confirmed if point else None, obstacle=bool(obstacle))


def policy(name):
    if name not in LABELS:
        raise ValueError("未定义的复盘方案。")
    name, execution = PASSIVE.get(name, (name, "market"))
    mode = {"signal": "signal", "guard": "close5"}.get(name, "atr")
    early = ex.Management(reinvest=True, stop_mode=mode, take_profit=execution)
    late = replace(early, target_r=D("1.25" if name == "mid" else "1.5"))

    def plan(symbol, event):
        if symbol != "ETH":
            raise ValueError("只允许模拟 ETH 永续。")
        near = name in ("space", "spaceWait", "mid") and event["obstacle"]
        settings = early if name in ("base", "entry") or near else late
        return (72 if event["direction"] == "short" else 24)*60, settings, (
            D(".03") if event["source"] == "breakout" else D(".015"))
    return plan


def explain(event, plan):
    plan, execution = PASSIVE.get(plan, (plan, "market"))
    side = "向上" if event["direction"] == "long" else "向下"
    trend = "BTC 与 ETH 的 48 小时方向一致" if event["source"] == "breakout" else "BTC 先行，ETH 的 48 小时方向尚未跟上，减半风险预算"
    trigger = f"ETH 放量{side}突破，5 分钟和 15 分钟均线确认，{trend}。"
    if event["pullback"]:
        place = f"前方有已确认波段价 {event['barrier']:.2f}，触价后最多等 15 分钟回踩三分之一 ATR。"
    elif plan in ("base", "target", "space", "mid"):
        place = "沿用原触价入场。"
    else:
        place = "前方一倍初始参考距离内无已确认障碍，直接触价入场。"
    if plan in ("space", "spaceWait", "mid"):
        ratio = "1.25" if plan == "mid" else "1.5"
        place += (f"前方波段价 {event['barrier']:.2f} 较近，按原距离减半。" if event["obstacle"] else
                  f"前方一个初始止损距离内无已确认障碍，首个目标延至该距离的 {ratio} 倍。")
    stop = {"guard": "5 分钟收盘达到保护线后收紧止损。", "signal": "初始止损参考信号线反向极值及 ATR。"}.get(plan, "")
    reduction = {"market":"首次触及目标市价减半", "limit":"穿过目标一档后按限价减半",
                 "queue":"穿过目标 0.05%（至少一档）后按限价减半"}
    method = reduction[execution.replace("Retry", "")]
    if execution.endswith("Retry"):
        method += "，触价后若到下一个有成交的分钟结束时仍未减仓，则按该分钟收盘价模拟市价减半"
    return trigger + place + stop + method + "，减仓后下一分钟起按开仓价保护余仓。"


def choose(history, month):
    """Score only prior full, marked months. Closed outcomes of open trades are not inputs."""
    scores = {}
    for name in ("base", "entry", "target", SELECTED):
        performance = []
        for case in CASES:
            months = [m for w in history.values() for m in w["results"][name][case].get("months", [])
                      if m["complete"] and m["month"] < month][-12:]
            if len(months) < 12:
                return "base"
            growth = sum(math.log1p(m["pct"]/100) for m in months)
            performance.append(growth + math.log1p(-max(m["dd"] for m in months)/100))
        scores[name] = min(performance)
    return max(scores, key=scores.get)


def simulate(market, core, extra, case, name, choices=None):
    if name == "rolling":
        book = []
        for event in core:
            choice = choices[monthly.utc(event["time"]).strftime("%Y-%m")]
            book.append(dict(event, choice=choice, pullback=choice in ("entry", SELECTED) and event["obstacle"]))
        plans = {key: policy(key) for key in set(choices.values())}

        def order_policy(symbol, event):
            return plans[event["choice"]](symbol, event)
    else:
        # Deduplicate at signal time, giving the original breakout priority.
        direct = name in ("base", "target", "space", "mid") or name in PASSIVE
        mode = "both" if name == "recovery" else "base" if direct else "pivot"
        book = tactics_study.combine(core, extra, mode)
        order_policy = policy(name)
    lookup = {e["time"]: e for e in book}
    orders = {"ETH": book}
    r = stop_study.simulate(market, orders, case, "original", order_policy=order_policy,
                            entry_model=tactics_study.enter)
    if "unavailable" in r:
        return r
    hits = ex.touches(market, orders, allow_shorts=True)
    trades = r["trades"]
    for t in trades:
        e = lookup[t["signal"]]
        t.update(trigger=e["level"], pullback=e["pullback"], barrier=e["barrier"], obstacle=e["obstacle"],
                 confirmed=e["confirmed"], applied=e.get("choice",name), explanation=explain(e, e.get("choice",name)))
    additions = [t["net"] for t in trades if t["source"] == "recovery"]
    top = sorted((v for v in additions if v > 0), reverse=True)[:3]
    r.update(signals=len(book), touches=len(hits),
             touchDays=len({market.stamp(hit[0])//monthly.DAY for hit in hits}),
             activeDays=len({t["entry"]//monthly.DAY for t in trades}),
             extraN=len(additions), extraNet=math.fsum(additions),
             extraW3=math.fsum(additions)-math.fsum(top) if len(additions)>3 else None)
    r["fallbacks"] = sum(bool(t.get("fallback")) for t in trades)
    spot_pressure_study._costs(r)
    return r


def episodes(after, before):
    """Link overlapping holdings until both one-hour cooldowns have ended.

    Compare the compounded account returns of both paths, without replaying
    signals or resizing after leaving out their biggest relative gains.
    """
    blocks = []
    events = sorted((t["entry"], t["exit"], sign * math.log1p(t["accountPct"]/100))
                    for trades, sign in ((after, 1), (before, -1)) for t in trades)
    for entry, end, diff in events:
        if not blocks or entry >= blocks[-1]["end"] + 60 * ex.MINUTE:
            blocks.append(dict(start=entry, end=end, changes=[]))
        block = blocks[-1]
        block["end"] = max(block["end"], end)
        block["changes"].append(diff)
    ranked = sorted(((math.fsum(b["changes"]), b) for b in blocks), key=lambda x: -x[0])
    best = ranked[0][1] if ranked and ranked[0][0] > 0 else {}

    def relative(skip):
        if skip and (len(ranked) <= skip or ranked[skip-1][0] <= 0):
            return None
        return 100 * math.expm1(math.fsum(diff for diff, _ in ranked[skip:]))

    return dict(groups=len(ranked), start=best.get("start"), end=best.get("end"),
                relative=relative(0), withoutBest=relative(1), withoutThree=relative(3))


def compare(result, reference):
    """Match by the signal, even when waiting changes the fill timestamp."""
    def keyed(run):
        return {(t["signal"], t["direction"]): t for t in run["trades"]}

    after, before = keyed(result), keyed(reference)
    shared = before.keys() & after.keys()
    earlier = {t["entry"]//monthly.DAY for t in before.values()}
    later = {t["entry"]//monthly.DAY for t in after.values()}
    common = math.fsum(after[k]["net"]-before[k]["net"] for k in shared)
    gained = math.fsum(t["net"] for k,t in after.items() if k not in before)
    missed = math.fsum(t["net"] for k,t in before.items() if k not in after)
    if not math.isclose(common + gained - missed, result["net"]-reference["net"], abs_tol=1e-7):
        raise ValueError("共同、新增及缺失交易的盈亏与账户变化不符。")
    paths = episodes(result["trades"], reference["trades"])
    capital = float(ex.CAPITAL)
    expected = 100 * (result["net"] - reference["net"]) / (capital + reference["net"])
    if not math.isclose(paths["relative"], expected, abs_tol=1e-7):
        raise ValueError("分段复利与两账户期末权益比不符。")
    return dict(episodes=paths, common=len(shared), commonDelta=common, new=len(after)-len(shared), newNet=gained,
                missed=len(before)-len(shared), missedNet=missed, newDays=len(later-earlier),
                lostDays=len(earlier-later), improvedPrice=sum(
                    (after[k]["price"]-before[k]["price"])*(1 if k[1]=="long" else -1) < 0 for k in shared))


def assess(results):
    checks = {}
    for case in ("base","allShock"):
        base, main, more = (results[key][case] for key in ("base",SELECTED,"recovery"))
        if any("unavailable" in row for row in (main,base,more)):
            checks[case] = dict(primary=False, frequency=False, incomplete=True)
            continue
        primary = (main["net"] > base["net"] and main["dd"] <= base["dd"]
                   and main["w5"] > 0 and not main["liquidations"])
        frequency = (more["n"] > main["n"] and more["activeDays"] > main["activeDays"]
                     and more["net"] > main["net"] and more["extraW3"] is not None
                     and more["extraW3"] > 0 and not more["liquidations"])
        checks[case] = dict(primary=primary, frequency=frequency)
    return checks


def evaluate(market, data):
    if set(market.coins) != {"BTC","ETH"}:
        raise ValueError("需要 ETH 行情和 BTC 参照。")
    values, trend = data["ETH"]
    if not np.array_equal(values[5], market.coins["BTC"].bars[3,4::5]):
        raise ValueError("BTC 参照时间未对齐。")
    screened = eth_signal_screen.screen(market, data)
    frequency = eth_frequency_audit.evaluate(market, data)
    books = {}
    for lag in (5,15):
        books[lag] = (opportunity_study.signals(market.origin, values, trend, lag)["multi"],
                      tactics_study.recoveries(market.origin, values, trend, lag))
    windows = {}
    for key,(start,end) in spot_pressure_study.SPANS.items():
        w = replace(market, start=four.stamp(start), end=four.stamp(end))
        if w.start < market.origin or w.end > market.end:
            raise ValueError("ETH 回放行情未覆盖研究区间。")
        results = {name: {} for name in LABELS}
        windows[key] = dict(start=start, end=end, results=results)
        for lag, groups in books.items():
            core, extra = ([annotate(w,e) for e in events if w.start <= e["time"] < w.end] for events in groups)
            for case in CASES:
                if (case in ("late","allShock")) != (lag == 15):
                    continue
                for name in LABELS:
                    if name == "rolling":
                        continue
                    r = simulate(w, core, extra, case, name)
                    results[name][case] = r
        choices = {m["month"]: choose(windows,m["month"]) for m in monthly.periods(w.start,w.end)}
        for lag,groups in books.items():
            core = [annotate(w,e) for e in groups[0] if w.start <= e["time"] < w.end]
            for case in CASES:
                if (case in ("late","allShock")) == (lag == 15):
                    results["rolling"][case] = simulate(w,core,[],case,"rolling",choices)
        for name, scenarios in results.items():
            for case, r in scenarios.items():
                ref = results[REFS[name]][case]
                if "unavailable" not in r and "unavailable" not in ref:
                    r["compare"] = compare(r, ref)
        if key == "review":
            # Identical holding periods share a single OHLC sequence in the report.
            charts = {}
            for scenarios in results.values():
                for t in scenarios["base"].get("trades", []):
                    chart = f"{t['entry']}-{t['exit']}"
                    if chart not in charts:
                        charts[chart] = tactics_study.candles(w, t)
                    t["chart"] = chart
            windows[key]["charts"] = charts
        windows[key].update(checks=assess(results), choices=choices)
    return dict(selected=SELECTED, featured="mid", references=REFS, labels=LABELS,
                cases={k:ex.CASES[k] for k in CASES}, windows=windows,
                screen=screened, frequency=frequency)


def _export_screens(data, output):
    common = {"n":"笔数","activeDays":"开仓日","net":"账户净额 U","dd":"回撤 %","liquidations":"模拟强平"}
    columns = {
        "screen": dict(common, wins="盈利笔数", gross="价差 U", fees="手续费 U", slip="滑点 U",
                       funded="资金费净收 U", w3="去最大三笔 U", passed="通过两个条件"),
        "frequency": dict(common, extraN="补充笔数", extraGross="补充价差 U", extraCosts="补充净成本 U",
                          extraNet="补充净额 U", extraW3="补充去最大三笔 U")}
    for group, fields in columns.items():
        with (output/f"eth-{group}.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["开发期 2021–2024 UTC","成交条件",*fields.values(),"不可用原因"])
            for r in data.get(group, []):
                writer.writerow([r["label"],ex.CASES[r["case"]],*[r.get(k) for k in fields],r.get("unavailable")])


def export(data, output):
    output.mkdir(exist_ok=True, parents=True)
    raw = json.dumps(data, allow_nan=False, ensure_ascii=False, separators=(",",":"))
    (output/"eth-execution.json").write_text(raw, encoding="utf8")
    template = Path(__file__).with_name("eth_execution_template.html").read_text(encoding="utf8")
    (output/"eth-execution.html").write_text(template.replace("__ETH_EXECUTION__",raw.replace("<",r"\u003c")),
                                              encoding="utf8")
    _export_screens(data, output)
    with (output/"eth-execution.csv").open("w", encoding="utf-8-sig", newline="") as f, \
            (output/"eth-months.csv").open("w", encoding="utf-8-sig", newline="") as g, \
            (output/"eth-fills.csv").open("w", encoding="utf-8-sig", newline="") as h:
        totals, months, trades = csv.writer(f), csv.writer(g), csv.writer(h)
        cols = ["区间","方案","成交条件"]
        totals.writerow(cols+["信号数","触价数","触价日","开仓日","笔数","日均笔数","获利笔数","净额 U",
                              "回撤 %","剔除最大五笔 U","盈利完整月","亏损完整月","模拟强平","补充笔数",
                              "补充净额 U","补充去最大三笔 U","手续费 U","滑点 U","资金费净收 U","缺失",
                              "比较对象","重叠持仓分组数","相对权益差 %","去最有利一组后 %","去最有利三组后 %","补救次数"])
        months.writerow(cols+["UTC 月份","完整月","月初权益","月末权益","开仓笔数","净额 U","收益率 %","月内回撤 %","当月信号方案"])
        trades.writerow(cols+["信号 UTC","首次触价 UTC","入场 UTC","减仓 UTC","出场 UTC","方向","来源","应用方案",
                              "等待回踩","障碍价","触发价","入场价","止损","第一目标","数量 ETH","保证金 %","计划风险 %",
                              "减仓量","减仓价","出场价","原因","手续费","滑点","资金费净收","净额 U","期末余额 U","说明","触价后市价补救"])
        for key,window in data["windows"].items():
            for name,runs in window["results"].items():
                for case,r in runs.items():
                    label = [key,LABELS[name],ex.CASES[case]]
                    groups = r.get("compare", {}).get("episodes", {})
                    ref_label = LABELS[REFS[name]]
                    totals.writerow(label+[r.get(k) for k in (
                        "signals","touches","touchDays","activeDays","n","daily","wins","net","dd","w5","positive",
                        "negative","liquidations","extraN","extraNet","extraW3","fees","slip","funded","unavailable")]
                                  +[ref_label]+[groups.get(k) for k in ("groups","relative","withoutBest","withoutThree")]+[r.get("fallbacks")])
                    for m in r.get("months",[]):
                        applied = window["choices"][m["month"]] if name=="rolling" else name
                        months.writerow(label+[m[k] for k in ("month","complete","open","close","entries","net","pct","dd")]
                                        +[LABELS[applied]])
                    for t in r.get("trades",[]):
                        times = [monthly.utc(t[k]).isoformat() if t[k] is not None else None
                                 for k in ("signal","hit","entry","partAt","exit")]
                        trades.writerow(label+times+[t["direction"],t["source"],LABELS[t["applied"]]]+
                                        [t[k] for k in ("pullback","barrier","trigger","price","stop","target","q",
                                                        "marginPct","riskPct","partQ","partPrice","exitPrice","reason",
                                                        "fees","slip","funded","net","balance","explanation")]+[bool(t.get("fallback"))])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请指定原版 ABU 解释器。")
    markets = [execution_study.load_market(args.external_dir,y) for y in (2020,2021,2022,2023,2024,202526)]
    market = four.join(markets,four.stamp("2020-12-01"))
    del markets
    export(evaluate(market,four.indicators(market,args.legacy_python)),args.output_dir)
    print(args.output_dir/"eth-execution.html")


if __name__ == "__main__":
    main()
