"""Offline test of incremental taker information at closed-bar pullback observations."""
import argparse
import hashlib
import json
import os
from pathlib import Path

from . import contract_replay as engine
from .dual_strategy import FIVE, MINUTE, SIGNS
from .entry_labels import trade_outcome
from .entry_points import choose, fit, inputs, points, predict
from .entry_study import REPORTS, binance, replay, stats


PLAN = "7c935d3dd9fc13728fd9337ccce5491250f9c7a013c30a28ba30dd1f85b7cae4"
HORIZON = FIVE + engine.SHORT_HOLD
KEYS = ("price", "flow")
LABELS = dict(public="原方向", price="价量判断", flow="加入主动成交")


def transaction_features(minutes, peer, stamp, atr):
    """Use [stamp-65m, stamp) only. Never look at the bar that could fill the order."""
    stop = (stamp-minutes[0]["t"]) // MINUTE
    if stop < 65:
        return None
    rows = minutes[stop-65:stop]
    other = peer[stop-5:stop]
    for group, n in ((rows, 65), (other, 5)):
        if len(group) != n or any(
                not b["closed"] or b["end"] != stamp-(n-1-i)*MINUTE or b["t"]+MINUTE != b["end"]
                for i,b in enumerate(group)):
            raise ValueError("成交数据必须对齐至观察时间之前的连续已收盘分钟。")
    def aggregate(part):
        volume = sum(b["v"] for b in part)
        return volume, sum(b["buy"] for b in part), sum(b["count"] for b in part)
    groups = [aggregate(x) for x in (rows[-1:], rows[-5:], rows[-15:], other, rows[:-5])]
    if any(v <= 0 or n <= 0 for v, _, n in groups):
        return None
    last, five, fifteen, cross, _ = [2*b/v-1 for v,b,_ in groups]
    v, _, count = groups[1]
    ref, _, earlier = groups[-1]
    signed_move = (rows[-1]["c"] - rows[-5]["o"])/atr
    return ([last, five, fifteen, last-five, cross, five-cross],
            [signed_move*five, v/count/(ref/earlier), 12*count/earlier])


def observations(samples, context, symbol, start, end):
    minutes = samples[symbol]["bars"]
    peer = samples["ETH" if symbol=="BTC" else "BTC"]["bars"]
    for pair in points(symbol, *context, start, end):
        event = pair[0].event
        flow = transaction_features(minutes, peer, event["time"], event["atr"])
        if flow is None:
            continue
        signed, common = flow
        vectors = [p.features + [SIGNS[p.event["direction"]]*x for x in signed] + common for p in pair]
        yield pair, vectors, signed, common


def dataset(cache, year, executable):
    if year not in (2024, 2025, 2026):
        raise ValueError("研究仅含 2024 至 2026 年的月度归档。")
    samples, start, end = binance(cache, year, range(1,12 if year==2026 else 13), flow=True)
    context = inputs(samples, executable)[:3]
    market = engine._prepare(samples, start, end)
    return samples, context, market


def training(samples, context, market):
    rows = {k: [] for k in KEYS}
    for s in samples:
        for pair, vectors, _, _ in observations(samples, context, s, market.start, market.end):
            if pair[0].event["time"] + HORIZON > market.end:
                continue
            for p, vector in zip(pair, vectors):
                net = trade_outcome(market, s, p.event)
                if net is not None:
                    stamp = p.event["time"]
                    rows["price"].append((stamp, p.features, net))
                    rows["flow"].append((stamp, vector, net))
    return {k:dict(start=market.start, end=market.end, rows=r) for k,r in rows.items()}


def decide(pair, original, estimates, signed, common):
    selected = choose(pair, estimates, "model")
    if not selected:
        return None
    action = "反向" if original["direction"] != selected["direction"] else "同向"
    direction = "多" if original["direction"] == "long" else "空"
    why = [f"参考方向为{direction}，模型选择{action}。{original['reasons'][0]}"]
    if signed is not None:
        why += [f"主动买卖量差占总量，近 1 分钟 {signed[0]:+.1%}、5 分钟 {signed[1]:+.1%}、"
                f"15 分钟 {signed[2]:+.1%}，另一币 5 分钟 {signed[4]:+.1%}。",
                f"相对前一小时，最近 5 分钟成交频率为 {common[2]:.2f} 倍，每笔平均数量为 {common[1]:.2f} 倍。"]
    return dict(selected, reasons=why + selected["reasons"])


def direction_audit(market, symbol, candidates, scores):
    """Retrospective diagnostic only. Force a side at every complete opportunity."""
    summary = dict(count=0, public=0., price=0., flow=0., disagreements=0)
    for i,(pair, _, _, _, original) in enumerate(candidates):
        if original["time"] + HORIZON > market.end:
            continue
        selected = {"public":original["direction"]}
        for k in KEYS:
            a,b = scores[k][2*i:2*i+2]
            if not (float("-inf") < a < float("inf") and float("-inf") < b < float("inf")):
                raise ValueError("无法复核非有限的方向预测。")
            selected[k] = "long" if a > b else "short" if a < b else original["direction"]
        outcomes = {p.event["direction"]: trade_outcome(market, symbol, p.event) or 0 for p in pair}
        for k,side in selected.items():
            summary[k] += outcomes[side]
        summary["disagreements"] += int(selected["price"] != selected["flow"])
        summary["count"] += 1
    return summary


def orders(samples, context, market, models):
    events = {k:{s:[] for s in samples} for k in LABELS}
    diagnostics = []
    for s in samples:
        candidates = []
        for pair, vectors, signed, common in observations(samples, context, s, market.start, market.end):
            reference = choose(pair, None, "pullback")
            if reference:
                events["public"][s].append(reference)
                candidates.append((pair, vectors, signed, common, reference))
        scores = {}
        for key in KEYS:
            flow = key == "flow"
            features = [v if flow else p.features for pair, vectors, *_ in candidates
                        for p,v in zip(pair,vectors)]
            predicted = scores[key] = predict(models[key], features, market.start)
            for i,(pair, _, signed, common, original) in enumerate(candidates):
                item = decide(pair, original, predicted[2*i:2*i+2], signed if flow else None, common)
                if item:
                    events[key][s].append(item)
        diagnostics.append(direction_audit(market, s, candidates, scores))
    n = sum(d["count"] for d in diagnostics)
    means = {k:sum(d[k] for d in diagnostics)/n if n else None for k in LABELS}
    return events, dict(count=n, disagreements=sum(d["disagreements"] for d in diagnostics), means=means)


def paired(market, reference, selected):
    """Fixed capital, same opportunity dates. Distinct from the single-account replay."""
    total = changed = 0
    a = b = 0.
    for symbol, group in selected.items():
        for chosen in group:
            stamp = chosen["time"]
            if stamp + HORIZON > market.end:
                continue
            original = reference[symbol, stamp]
            total += 1
            changed += int(chosen["direction"] != original["direction"])
            a += trade_outcome(market, symbol, original) or 0
            b += trade_outcome(market, symbol, chosen) or 0
    return dict(count=total, flips=changed, publicMean=a/total if total else None,
                flowMean=b/total if total else None, delta=(b-a)/total if total else None)


def evaluate(year, samples, context, market, batches):
    models = {key:fit([batch[key] for batch in batches]) for key in KEYS}
    groups, diagnostic = orders(samples, context, market, models)
    reference = {(s,e["time"]):e for s,items in groups["public"].items() for e in items}
    variants = {}
    for name, events in groups.items():
        rule = dict(timing="touch", events=events)
        result = replay(market, rule)
        row = stats(result, rule, market, LABELS[name])
        row["armed"] = sum(map(len, events.values()))
        row["flips"] = sum(item["direction"] != reference[s, item["time"]]["direction"]
                           for s, group in events.items() for item in group)
        row["withoutBest"] = row["netPnl"] - max([0]+[t["netPnl"] for t in result["trades"]])
        variants[name] = row
    paired_stats = paired(market, reference, groups["flow"])
    train = "2024 年" if year == 2025 else "2024 和 2025 年"
    count = sum(len(b["flow"]["rows"]) for b in batches)
    return dict(label=f"币安 · {year} 年" + (" 1 至 11 月" if year==2026 else ""),
                start=market.start, end=market.end, symbols=list(samples), observations=len(reference),
                variants=variants, paired=paired_stats, directionAudit=diagnostic,
                trainedThrough=models["flow"][0], trainingCount=count,
                inputs={s:sample["sha256"] for s,sample in samples.items()},
                note=f"使用 {train} {count:,} 个触价样本训练。样本可重叠，年初两天预热。")


def check_plan():
    if hashlib.sha256((REPORTS/"flow-plan.md").read_bytes()).hexdigest() != PLAN:
        raise ValueError("主动成交试验的方案校验失败。")


def report(windows):
    import sklearn
    if len(windows) != 2 or windows[0]["end"] > windows[1]["start"]:
        raise ValueError("必须提供两个不重叠的连续年度回放结果。")
    for w in windows:
        if w["trainedThrough"] > w["start"]:
            raise ValueError("训练期与验证期重叠。")
        row = w["variants"]["flow"]
        price = w["variants"]["price"]
        w["passed"] = (row["withoutBest"] > 0 and price["trades"] > 0
                       and row["perTrade"] > price["perTrade"])
    passed = all(w["passed"] for w in windows)
    return dict(venue="Binance", market="perp", initial=700, planHash=PLAN, sklearn=sklearn.__version__,
                passed=passed, windows=windows, notes=[
                    "原方向仅用作对照。每次回踩，两种模型各自估计多空净额，仅放行较高且为正的一侧。估值可能出错。",
                    "主动成交组增用币安成交量中的主动买入量与成交笔数。只能看到已成交的汇总，无法识别交易者或挂单意图。",
                    "按 1 分钟撮合，单边手续费 0.10%，滑点 0.05%，另计报价取整与历史资金费。账户同时只持一仓。",
                    "放行后可能未触价或账户忙。单次方向比较使用独立 700 U，未成交记零，允许时段重叠，不能累加为账户收益。",
                    "全量方向诊断为查看结果后补做。忽略观望建议，取两侧中估值较高的一侧，平分时沿用参考方向。",
                    "两年价格曾用于历史研究。每年只用此前年度训练，未接入实盘或前向下单。"])


def markdown(data):
    lines = ["# 参考信号再判断", "",
             "两期均通过预设研究条件。" if data["passed"] else
             "未通过两期检验。没有足够证据表明引入主动成交后可以稳定盈利。", ""]
    for w in data["windows"]:
        lines += ["## " + w["label"], "", w["note"]+f" 共出现 {w['observations']} 次参考信号。", "",
                  "|策略|放行|反向|平仓|净额 U|每笔净额 U|去掉最大盈利单 U|回撤|",
                  "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for m in w["variants"].values():
            per = f"{m['perTrade']:+.2f}" if m["trades"] else "—"
            lines.append(f"|{m['label']}|{m['armed']}|{m['flips']}|{m['trades']}|{m['netPnl']:+.2f}|"
                         f"{per}|{m['withoutBest']:+.2f}|{m['maxDrawdownPct']:.2f}%|")
        p = w["paired"]
        if p["count"]:
            lines += ["", f"主动成交组放行且后续窗口完整的 {p['count']} 个点，按参考方向独立试单均值为 "
                      f"{p['publicMean']:+.4f} U，按模型方向为 {p['flowMean']:+.4f} U。"]
        d = w["directionAudit"]
        if d["count"]:
            values = "、".join(f"{LABELS[k]} {v:+.4f} U" for k,v in d["means"].items())
            lines += ["", f"忽略观望建议，在 {d['count']} 个完整时点逐个比较方向。两种模型有 "
                      f"{d['disagreements']} 次方向不同。单次均值为{values}。", ""]
    return "\n".join(lines + ["## 方法与限制", ""] + ["- " + text for text in data["notes"]]) + "\n"


def write(data, directory):
    directory.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    (directory/"flow-study.json").write_text(raw+"\n", encoding="utf-8")
    (directory/"flow-study.md").write_text(markdown(data), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--legacy-python", default=os.getenv("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("需要原版 ABU 的 Python 解释器。")
    check_plan()
    windows, batches = [], []
    for year in (2024, 2025, 2026):
        data = dataset(args.external_dir, year, args.legacy_python)
        if year > 2024:
            windows.append(evaluate(year, *data, batches))
        if year < 2026:
            batches.append(training(*data))
        del data
    write(report(windows), args.output_dir)


if __name__ == "__main__":
    main()
