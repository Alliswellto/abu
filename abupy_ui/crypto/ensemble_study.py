"""Walk-forward comparison of joint entry, risk and exit decisions. Research only."""
import argparse
import csv
import json
import math
import os
from decimal import Decimal as D
from itertools import combinations
from pathlib import Path
from statistics import fmean

import numpy as np

from . import entry_points, eth_study, execution as ex, execution_study, opportunity_study
from . import monthly, pivot_study, stop_study
from .returns_study import RECENT, TRAIN
from .timing import FIVE, MINUTE

VALIDATE = TRAIN[1:]
CASES = ("base", "nextOpen", "allShock")
COMPONENTS = {"G": "浮盈保护", "X": "趋势延长", "R": "风险降仓", "E": "补充入场"}
LABELS = {"base": "原策略"}
for size in range(1, len(COMPONENTS)+1):
    for keys in combinations(COMPONENTS, size):
        LABELS["".join(keys)] = " + ".join(COMPONENTS[k] for k in keys)
LINKED = {"linked": "协同 · 降仓、提前保护与延长", "noG": "协同 · 降仓与延长",
          "noX": "协同 · 降仓与提前保护", "noR": "协同 · 提前保护与延长"}
ACTIONS = ("normal", "guard", "extend")
FIELDS = ("maFast", "maSlow", "atr", "rsi", "macdHist")


def aligned(five, fast, medium):
    def matrix(source):
        return np.array([[a[k] for a in source] for k in FIELDS], dtype=float)
    return {s: (values, matrix(fast[s]), matrix(medium[s]))
            for s, _, values, _ in opportunity_study.aligned(five, fast, medium)}


def load(directory, executable, year):
    market, data = execution_study.load(directory, year, executable, build_books=aligned)
    return execution_study.review_market(year, market), data


def previous(values, n):
    """Sum of n completed bars strictly before each index."""
    total = np.r_[0., np.cumsum(values)]
    return np.r_[np.full(n, np.nan), total[n:-1]-total[:-1-n]]


def retests(origin, values, slow, lag):
    """First lower-volume VWAP retest within four hours of a 24h volume breakout."""
    high, low, close, volume, ma5, peer = values
    fast, ma20, atr = slow[:3]
    v20 = previous(volume, 20)
    vwap = previous(volume*(high+low+close)/3, 20) / np.where(v20 > 0, v20, np.nan)
    baseline = previous(volume, 288)
    idx = np.arange(576, len(close))
    curr = (idx+1)//3-1
    surge = (volume[idx]+volume[idx-1]+volume[idx-2])*96 >= 2*baseline[idx-2]
    for side in (1, -1):
        peaks, lows = (high, low) if side == 1 else (-low, -high)
        edge = np.lib.stride_tricks.sliding_window_view(peaks, 288)[idx-288].max(axis=1)
        price = side*close
        trend = (side*(fast[curr]-ma20[curr]) > 0) & (side*(ma20[curr]-ma20[curr-3]) > 0)
        ready = (surge & trend & (price[idx] > edge) & (price[idx] > price[idx-576])
                 & (side*(peer[idx]-peer[idx-576]) > 0)
                 & (price[idx]-side*ma20[curr] > 3*atr[curr]))
        next_anchor = 0
        for pos in np.flatnonzero(ready):
            anchor = int(idx[pos])
            if anchor < next_anchor:
                continue
            next_anchor = anchor+49
            for j in range(anchor+1, min(len(close)-lag//5, next_anchor)):
                if price[j] < edge[pos]-atr[curr[pos]]:
                    break
                if lows[j] > side*vwap[j]:
                    continue
                i = j+lag//5
                q = (i+1)//3-1
                if (price[j] > side*vwap[j] and volume[j] < volume[anchor]
                        and trend[i-576] and price[i] > max(side*ma5[i], edge[pos])
                        and eth_study.room(side*peaks[i], atr[q])):
                    yield dict(time=origin+(i+1)*FIVE, direction="long" if side > 0 else "short",
                               level=float(side*peaks[i]), price=float(close[i]), atr=float(atr[q]),
                               source="retest", score=1)
                break


def inputs(market, data, lag):
    """Priority is fixed before the next candle, independent of whether it fills."""
    book = {}
    for symbol, (values, fast, slow) in data.items():
        raw = opportunity_study.signals(market.origin, values, slow[[1, 2]], lag)
        merged = {}
        for name, events, priority in (("core", raw["multi"], 3), ("early", raw["adaptive"], 2),
                                       ("retest", retests(market.origin, values, slow, lag), 1)):
            for e in events:
                if market.start <= e["time"] < market.end:
                    merged.setdefault(e["time"], dict(e, source=name, score=priority))
        book[symbol] = sorted(merged.values(), key=lambda t: t["time"])
        for event in book[symbol]:
            row, context = describe(market, symbol, event, values, fast, slow, lag)
            event.update(features=row, context=context)
    return book


def describe(market, symbol, event, values, fast, slow, lag):
    """Every feature ends before the first minute eligible for a fill."""
    high, low, c, volume, _, peer = values
    end = market.index(event["time"])
    i, q = end//5-1, end//15-1
    j = i-lag//5
    if j < 576 or q < 3:
        raise ValueError("信号缺少预热行情。")
    sg = int(ex.engine.SIGNS[event["direction"]])
    atr, px = event["atr"], event["level"]
    distance = max(3*atr, .009*px)
    stop, obstacle = pivot_study.levels(market, symbol, event, end, px, 15)
    space = abs(obstacle.price-px)/distance if obstacle else None
    back = abs(stop.price-px)/distance if stop else None
    relative = 100*sg*(peer[j]/peer[j-12]-1)
    flow = volume[j-11:j+1].mean()/max(1e-12, volume[j-299:j-11].mean())
    candles = sg*(c[i]-c[i-12])
    path = np.abs(np.diff(c[i-12:i+1])).sum()
    row = [int(symbol == "ETH"), sg, int(event["source"] == "core"), int(event["source"] == "retest"),
           flow, relative, float(atr/px), sg*(c[i]-slow[1,q])/atr,
           sg*(slow[1,q]-slow[1,q-3])/atr, sg*(c[i]-fast[0,i])/atr,
           sg*(fast[3,i]-50), sg*(slow[3,q]-50), sg*fast[4,i]/atr, sg*slow[4,q]/atr,
           sg*(fast[4,i]-fast[4,i-1])/atr, candles/max(path, 1e-12),
           (high[i]-low[i])/atr, sg*(2*c[i]-high[i]-low[i])/atr,
           int(space is None), min(space, 5) if space is not None else 5.,
           min(back, 5) if back is not None else 5.]
    for n in (3, 12, 48, 576):
        row.extend((sg*(c[j]-c[j-n])/atr, sg*(c[j]/c[j-n]-peer[j]/peer[j-n])*px/atr))
    if not np.isfinite(row).all():
        raise ValueError("组合输入含无效指标。")
    return [float(x) for x in row], dict(space=space, flow=float(flow), peer=float(relative))


def plan(symbol, event):
    action = event["decision"]["action"]
    hours = 72 if (symbol, event["direction"]) == ("ETH", "short") else 48 if action == "extend" else 24
    settings = ex.Management(reinvest=True, stop_mode="guard" if action == "guard" else "atr")
    return 60*hours, settings, event["decision"]["risk"]


def samples(market, book):
    """Independent labels anchored to the same fill, never truncated at a train boundary."""
    seen, rows = set(), []
    skipped = 0
    end = market.index(market.end)
    for hit, _, _, _, symbol, event in ex.touches(market, book, allow_shorts=True):
        key = symbol, event["direction"], event["source"], market.stamp(hit)//(60*MINUTE)
        if key in seen or hit+72*60 > end:
            continue
        seen.add(key)
        _, px, _ = ex._entry(market.coins[symbol], event, hit, "floor", False, end)
        returns = []
        for action in ACTIONS:
            duration, settings, _ = plan(symbol, dict(event, decision=dict(action=action, risk=None)))
            try:
                r = ex._trade(market, symbol, event, hit, hit, px, ex.CAPITAL, float(ex.CAPITAL),
                              D(".0015"), "floor", duration, None, settings)
            except ex.MissingMark:
                r = None
            if r is None:
                break
            returns.append(float(100*r[0]["net"]/ex.CAPITAL))
        if len(returns) != len(ACTIONS):
            skipped += 1
            continue
        normal, guard, extend = returns
        rows.append((event["time"], event["features"], (normal, guard-normal, extend-normal)))
    return dict(start=market.start, end=market.end, rows=rows, skipped=skipped)


def fit(history):
    models = {}
    for index, name in enumerate(("edge", "guard", "extend")):
        batches = [dict(start=b["start"], end=b["end"], rows=[
            (t, features, values[index]) for t, features, values in b["rows"]]) for b in history]
        models[name] = entry_points.fit(batches)
    return models


def estimates(model, rows, start):
    cutoff, boost, forest = model
    if start < cutoff:
        raise ValueError("预测不能使用本期或未来的训练样本。")
    if not rows:
        return []
    from threadpoolctl import threadpool_limits
    with threadpool_limits(limits=1):
        values = np.column_stack([boost.predict(rows), forest.predict(rows)])
    if not np.isfinite(values).all():
        raise ValueError("模型估计无效。")
    return values.tolist()


def predict(book, models, start):
    events = [e for group in book.values() for e in group]
    X = [e["features"] for e in events]
    output = {k: estimates(m, X, start) for k, m in models.items()}
    for i, e in enumerate(events):
        e["detail"] = {**e["context"], **{k: rows[i] for k, rows in output.items()}}


def decide(symbol, event, mask):
    d = event["detail"]
    weak, strong = min(d["edge"]), max(d["edge"])
    crowded = d["space"] is not None and d["space"] <= 1.
    extra = event["source"] != "core"
    linked = mask in LINKED
    if linked:
        mask = "GXR" if mask == "linked" else "GXR".replace(mask[-1], "")
    if extra and ("E" not in mask or weak <= 0):
        return None
    reasons = ["两模型均预计补充信号扣费后盈利" if extra else "原多窗口放量突破"]
    if linked:
        reasons.append("前方阻挡在第一目标内，按防守条件判断" if crowded
                       else "第一目标前未见阻挡，按趋势条件判断")
    risk = None
    should_limit = (strong <= 0 and crowded) if linked else (strong <= 0 or (weak <= 0 and crowded))
    if extra:
        risk = D(".03")
        reasons.append("补充入场限 3% 计划风险")
    elif "R" in mask and should_limit:
        risk = D(".03")
        reasons.append("两项净收益预测均非正，降至 3% 预算" if strong <= 0
                       else "模型分歧且第一目标前有波段阻挡，降至 3% 预算")
    choices = {"normal": 0.}
    if "G" in mask and (not linked or crowded):
        choices["guard"] = min(d["guard"])
    if ("X" in mask and (symbol, event["direction"]) != ("ETH", "short")
            and (not linked or (not crowded and d["peer"] > 0))):
        choices["extend"] = min(d["extend"])
    chosen = max(choices, key=choices.get)
    if chosen != "normal":
        reasons.append("两模型均预计" + ("提前保护" if chosen == "guard" else "延长持仓") + "有增益")
    else:
        reasons.append("保留原退出")
    return dict(action=chosen, risk=risk, why="，".join(reasons)+"。")


def simulate(market, book, case, mask, *, revert=()):
    accepted = {s: [] for s in book}
    signals = {}
    for symbol, events in book.items():
        for event in events:
            policy = "base" if (symbol, event["time"]) in revert else mask
            decision = decide(symbol, event, policy)
            if decision:
                order = dict(event, decision=decision)
                accepted[symbol].append(order)
                signals[symbol, order["time"]] = order
    result = stop_study.simulate(market, accepted, case, "original", order_policy=plan)
    if "unavailable" in result:
        return result
    for t in result["trades"]:
        e = signals[t["symbol"], t["signal"]]
        t.update(action=e["decision"]["action"], detail=dict(e["detail"], why=e["decision"]["why"]))
    return result


def attribute(market, book, case, mask, result):
    """Restore one signal to baseline at a time. Recompute later fills and compounding."""
    gains = []
    for trade in result.get("trades", []):
        if trade["source"] == "core" and trade["capPct"] is None and trade["action"] == "normal":
            continue
        key = trade["symbol"], trade["signal"]
        alternate = simulate(market, book, case, mask, revert=(key,))
        trade["without"] = alternate.get("net")
        if trade["without"] is not None and trade["without"] < result["net"]:
            gains.append(trade)
    # A diagnostic only. Effects include compounding, so never add two deltas.
    if len(gains) >= 2:
        pair = sorted(gains, key=lambda t: t["without"])[:2]
        for trade in pair:
            trade["bestTwo"] = True
        keys = {(t["symbol"], t["signal"]) for t in pair}
        result["withoutBestTwo"] = simulate(market, book, case, mask, revert=keys).get("net")


def evaluate(market, books, history, masks=LABELS):
    models = fit(history)
    for book in books.values():
        predict(book, models, market.start)
    return {mask: {c: simulate(market, books[15 if c == "allShock" else 5], c, mask)
                   for c in CASES} for mask in masks}


def rank(history):
    if not history or not set(history) <= set(VALIDATE):
        raise ValueError("组合选择仅可读取前推验证年度。")
    ranked = []
    for name in history[min(history)]:
        annual = [history[y].get(name, {}) for y in sorted(history)]
        tests = [v.get(k, {"unavailable": "缺少成交条件"}) for v in annual for k in CASES]
        if any("unavailable" in r or r["net"] <= -700 or r["dd"] >= 100 for r in tests):
            continue
        scores = [min(math.log1p(v[k]["net"]/float(ex.CAPITAL))+math.log1p(-v[k]["dd"]/100)
                      for k in CASES) for v in annual]
        ranked.append(dict(name=name, score=fmean(scores), annual=scores,
                           positive=sum(v["base"]["positive"] for v in annual),
                           worstDD=max(r["dd"] for r in tests)))
    if not ranked:
        raise ValueError("缺少完整可用的年度验证。")
    return sorted(ranked, key=lambda row: (-row["score"], 0 if row["name"] == "base" else len(row["name"])))


def selection(history):
    if set(history) != set(VALIDATE):
        raise ValueError("缺少前推验证年度。")
    original = {year: {k: v for k, v in runs.items() if k in LABELS} for year, runs in history.items()}
    ranking = rank(original)
    leave = {excluded: rank({k: v for k, v in original.items() if k != excluded})[0]["name"]
             for excluded in VALIDATE}
    return dict(selected=ranking[0]["name"], ranking=ranking, leaveOut=leave)


def study(loader, output):
    history, validations, counts = [], {}, {}
    policies = (*LABELS, *LINKED)
    for year in TRAIN:
        market, data = loader(year)
        books = {lag: inputs(market, data, lag) for lag in (5, 15)}
        if history:
            runs = evaluate(market, books, history, policies)
            validations[year] = {name: {case: {k: v for k, v in row.items() if k not in ("trades", "months")}
                                        for case, row in results.items()} for name, results in runs.items()}
            del runs
        batch = samples(market, books[5])
        history.append(batch)
        counts[year] = dict(trained=len(batch["rows"]), omitted=batch["skipped"], cutoff=batch["end"])
        del market, data, books
    frozen = selection(validations)
    development = dict(frozen, training=counts, validation=validations)
    (output/"ensemble-development.json").write_text(json.dumps(development, allow_nan=False), encoding="utf-8")
    market, data = loader(RECENT)
    books = {lag: inputs(market, data, lag) for lag in (5, 15)}
    recent = evaluate(market, books, history, policies)
    # These post-replay diagnostics never feed the ranking, models or order sizes.
    for mask in (frozen["selected"], "noG"):
        for case in CASES:
            attribute(market, books[15 if case == "allShock" else 5], case, mask, recent[mask][case])
    report = dict(frozen, labels={**LABELS, **LINKED}, followups=list(LINKED),
                  validation=validations, results=recent)
    (output/"ensemble.json").write_text(json.dumps(report, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    return report


def export(report, output):
    raw = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    template = Path(__file__).with_name("ensemble_template.html").read_text(encoding="utf-8")
    (output/"ensemble.html").write_text(template.replace("__ENSEMBLE__", raw), encoding="utf-8")
    rank_by_name = {v["name"]: i for i, v in enumerate(report["ranking"], start=1)}
    with (output/"ensemble.csv").open("w", encoding="utf-8-sig", newline="") as totals, \
            (output/"ensemble-trades.csv").open("w", encoding="utf-8-sig", newline="") as ledger:
        summary, trades = csv.writer(totals), csv.writer(ledger)
        summary.writerow(["方案", "条件", "研究阶段", "开发期排名", "开仓", "盈利笔数", "日均开仓",
                          "净额 U", "最大回撤 %", "去掉最大五笔盈利 U", "盈利完整月", "亏损完整月",
                          "完整月收益率中位数 %", "限仓笔数", "超预算笔数", "强平笔数", "撤销两次最大正贡献调整后净额 U", "缺失原因"])
        trades.writerow(["方案", "条件", "开仓 UTC", "平仓 UTC", "币种", "方向", "信号", "管理方式",
                         "开仓前权益 U", "保证金 %", "数量", "成交价", "初始止损", "第一目标",
                         "计划风险上限 %", "计划风险 %", "减仓数量", "减仓成交价", "退出原因",
                         "平仓价", "滑点及取整（已含在成交价）U", "手续费 U", "资金费净收入 U", "净额 U",
                         "权益变化 %", "障碍距离 R", "原退出预测 · 梯度提升 %", "原退出预测 · 随机树 %",
                         "收紧增益 · 梯度提升 pp", "收紧增益 · 随机树 pp", "延长增益 · 梯度提升 pp",
                         "延长增益 · 随机树 pp", "依据", "仅撤销本次调整后的全期净额 U", "调整影响 U"])
        for name, cases in report["results"].items():
            for case, result in cases.items():
                heading = [report["labels"][name], ex.CASES[case]]
                stage = "追加探索" if name in LINKED else "前推验证"
                summary.writerow([*heading, stage, rank_by_name.get(name),
                                  *[result.get(k) for k in ("n", "wins", "daily", "net", "dd", "w5",
                                                            "positive", "negative", "medianMonth", "limited",
                                                            "overBudget", "liquidations", "withoutBestTwo", "unavailable")]])
                for t in result.get("trades", []):
                    detail, without = t["detail"], t.get("without")
                    trades.writerow([*heading, monthly.utc(t["entry"]).isoformat(), monthly.utc(t["exit"]).isoformat(),
                                     t["symbol"], "多" if t["direction"] == "long" else "空", t["source"], t["action"],
                                     t["balance"]-t["net"], *[t[k] for k in (
                                         "marginPct", "q", "price", "stop", "target", "capPct", "riskPct", "partQ",
                                         "partPrice", "reason", "exitPrice", "slip", "fees", "funded", "net", "accountPct")],
                                     detail["space"], *detail["edge"], *detail["guard"], *detail["extend"],
                                     detail["why"], without, result["net"]-without if without is not None else None])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请配置 ABU_LEGACY_PYTHON。")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    report = study(lambda year: load(args.external_dir, args.legacy_python, year), args.output_dir)
    export(report, args.output_dir)
    print("前推验证首选", report["labels"][report["selected"]], args.output_dir/"ensemble.html")


if __name__ == "__main__":
    main()
