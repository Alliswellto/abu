"""Post-hoc volume confirmation and uninterrupted two-year portfolio simulation."""
import argparse
import hashlib
import json
import os
from math import fsum, isfinite
from pathlib import Path

from . import contract_replay as engine
from . import cycle_study, entry_points, refinement_study, rotation, rotation_study
from .entry_study import REPORTS, binance
from .timing import FIVE, FIFTEEN

PLAN = "d534c7eb219aac3a42dbcc7bc729c0d663336ac68010eb48af84b2bc9f9da80f"
SPAN = 202526
PERIODS = (rotation_study.CONTINUOUS, 2025, 2024, 2023, 2022, 2021, 2020, SPAN)
LABELS = dict(rising="放量与波动回升", agree="低波动突破放量", cool="放量与波动偏低",
              pulse=rotation.LABELS["pulse"], baseline=rotation.LABELS["baseline"])


def relative(rows, medium, signal, delay):
    start = signal - delay - 12*FIVE
    stamp = start - start % FIFTEEN
    j = (stamp - medium[0]["time"]) // FIFTEEN
    i = (start - rows[0]["end"]) // FIVE
    if j < 96 or j >= len(medium) or not 0 <= i < len(rows) or rows[i]["end"] != start:
        raise ValueError("波动比较缺少足够的历史。")
    values = []
    for index in range(j-96, j+1):
        sample = medium[index]
        end = stamp - (j-index)*FIFTEEN
        atr = sample["atr"]
        k = (end - rows[0]["end"]) // FIVE
        if (sample["time"] != end or k < 0 or rows[k]["end"] != end
                or atr is None or not isfinite(atr) or atr <= 0):
            raise ValueError("波动参考窗口不连续或无效。")
        if index < j:
            values.append(atr / rows[k]["c"])
    return medium[j]["atr"]/rows[i]["c"], fsum(values)/96


def partition(groups, five, medium, delay):
    out = {key: {s: [] for s in five} for key in ("agree","cool","rising")}
    for symbol, book in groups["pulse"].items():
        volume = {p["time"]:p for p in groups["volume"][symbol] if p["direction"] == "long"}
        for p in book:
            if p["direction"] == "short":
                for entries in out.values():
                    entries[symbol].append(p)
                continue
            t = p["time"]
            if t not in volume:
                continue
            at_start, average = relative(five[symbol], medium[symbol], t, delay)
            reasons = p["reasons"] + [volume[t]["reasons"][-1]]
            out["agree"][symbol].append(dict(p, reasons=reasons))
            key, relation = ("rising","高于") if at_start > average else ("cool","不高于")
            compare = f"这段涨幅开始时波动率为 {at_start:.4%}，{relation}此前 96 根完整 15 分钟线均值 {average:.4%}。"
            out[key][symbol].append(dict(p, reasons=reasons + [compare]))
    out.update(pulse=groups["pulse"], baseline=groups["baseline"])
    return out


def load(cache, year):
    if year != SPAN:
        return rotation_study.load(cache, year)
    samples, start, boundary = binance(cache, 2025, range(1,13))
    tail, _, end = refinement_study.inputs(cache, rotation_study.CONTINUOUS)
    for s, a in samples.items():
        b = tail[s]
        if boundary != b["start"]:
            raise ValueError("跨年行情不连续。")
        a["bars"].extend(b["bars"])
        a["funding"].extend(b["funding"])
        a["sha256"].update(b["sha256"])
        a["end"] = end
    interest, coverage = refinement_study.interest_inputs(cache, samples, year)
    return samples, start, end, interest, coverage


def window(cache, year, executable):
    samples, start, end, interest, coverage = load(cache, year)
    five, fast, medium, runtime = entry_points.inputs(samples, executable)
    market = engine._prepare(samples, start, end)
    del samples

    def orders(delay):
        candidates = rotation.books(five, fast, medium, interest, delay=delay)
        return partition(candidates, five, medium, delay)

    main, late = orders(FIVE), orders(FIFTEEN)
    del fast, medium, five
    variants, stresses = rotation_study.compare(market, main, late, LABELS, interest is None, joint=True)
    return dict(year=year, start=start, end=end, runtime=runtime, symbols=list(market.markets),
                coverage=coverage, variants=variants, stresses=stresses)


def check_span(span, earlier, latest):
    if span["start"] != earlier["start"] or span["end"] != latest["end"]:
        raise ValueError("跨年账户区间不匹配。")
    for key in LABELS:
        def prefix(w):
            return [f for f in w["variants"][key]["fills"] if f["exitTime"] < earlier["end"]]
        if prefix(earlier) != prefix(span):
            raise ValueError("新一年的数据改变了上一年的已完成交易。")


def quarters(row):
    from datetime import datetime, timezone
    changes = [0.] * 8
    for f in row["fills"]:
        day = datetime.fromtimestamp(f["exitTime"]/1000, timezone.utc)
        if day.year not in (2025, 2026):
            raise ValueError("平仓时间超出跨年样本。")
        changes[4*(day.year-2025)+(day.month-1)//3] += f["netPnl"]
    return changes


def report(windows, original):
    if [w["year"] for w in windows] != list(PERIODS) or original["rotation"]["planHash"] != rotation_study.PLAN:
        raise ValueError("需要完整的放量复核及对应的滚动研究。")
    reference = {w["year"]:w for w in original["rotation"]["windows"]}
    lookup = {w["year"]:w for w in windows}
    check_span(lookup[SPAN], lookup[2025], lookup[rotation_study.CONTINUOUS])
    output = []
    for w in windows:
        y = w["year"]
        for key in LABELS:
            if set(w["stresses"][key]) != set(rotation.SHOCKS) | {"joint"}:
                raise ValueError("放量复核缺少压力对照。")
        note = "看过第四轮数据后追加，未独立验证。"
        extra = {}
        if y == SPAN:
            label = "币安 · 2025 年至 2026 年 12 月 13 日 · 跨年账户"
            note += "只投入一次 700 U，跨年不重置资金、持仓或冷却时间，与年度账户不可累加。"
            extra["quarters"] = {k: quarters(v) for k,v in w["variants"].items()}
        else:
            old = reference[y]
            if any(w[k] != old[k] for k in ("start","end","coverage")):
                raise ValueError("与第四轮数据不一致。")
            for key in ("baseline", "pulse"):
                if (w["variants"][key] != old["variants"][key]
                        or any(w["stresses"][key][k] != old["stresses"][key][k] for k in rotation.SHOCKS)):
                    raise ValueError("与第四轮的对照成交或压力结果不一致。")
            label = old["label"]
            if y in (2020,2021):
                note += "两币仅做多，不使用持仓量。"
        output.append(dict(w, label=label, note=note, primary="rising", selection=None, **extra))
    return dict(planHash=PLAN, windows=output, notes=[
        "探索组与放量确认组均使用第四轮低波动突破，同时要求最近 1 小时均量达到此前 24 小时均量的 2 倍。第五轮不参加滚动评分。",
        "波动回升指涨幅观察开始时，已完成 15 分钟 ATR14 占价格的比例高于过去 96 根完整 15 分钟线的均值。否则划入波动偏低组。各组重新撮合，收益不可相加。",
        "每组从 700 USDT 开始，双币最多同时持有一仓，1 倍敞口，计划风险 0.75%。沿用第三轮空单盘中保护，前两年仅做多。",
        "单边手续费 0.10%，滑点 0.05%，另计不利取整和历史资金费。1 分钟模拟未考虑盘口深度。联合压力同时提高费率和延迟参考数据。"])


def markdown(data):
    span = data["windows"][-1]
    lines = ["# 第五轮 · 放量复核（追加探索）", "",
             "看到第四轮结果后追加。仅为模拟，未在新行情独立验证。[试验经过和限制](confirmation-plan.md)", "",
             "## 2025 年 1 月 3 日至 2026 年 12 月 13 日 UTC 连续账户", "",
             "各组仅投入一次 700 USDT，年初不重置资金、仓位、指标和冷却时间。不能再加上下面的年度结果。", "",
             "|方案|笔数|多单净额|空单净额|价差|手续费|滑点及取整|资金费|净盈亏|每笔|期末|最大回撤|",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for v in span["variants"].values():
        d = v["byDirection"]
        lines.append(f"|{v['label']}|{v['trades']}|{d['long']['netPnl']:+.2f}|{d['short']['netPnl']:+.2f}|"
                     f"{v['grossPnl']:+.2f}|{v['fees']:.2f}|{v['slippage']:.2f}|{v['fundingCash']:+.3f}|"
                     f"{v['netPnl']:+.2f}|{v['perTrade']:+.2f}|{v['equity']:.2f}|{v['maxDrawdownPct']:.2f}%|")
    lines += ["", "按 UTC 平仓时间计入整笔净盈亏，不反映季度末浮盈浮亏。第一季从 1 月 3 日起，末季截至 12 月 13 日。", "",
              "|方案|2025 Q1|Q2|Q3|Q4|2026 Q1|Q2|Q3|Q4|",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for k, changes in span["quarters"].items():
        lines.append("|"+span["variants"][k]["label"]+"|"+"|".join(f"{n:+.2f}" for n in changes)+"|")
    lines += [""] + ["- "+n for n in data["notes"]]
    lines += ["", "## 扣费净盈亏和压力对照（USDT）",
              "", "除剔除最佳一笔外均重新撮合。单项压力分别为单边费率提高至 0.15%、参考行情滞后 15 分钟、同分钟同类触价优先 ETH。联合压力同时加费和增加延迟。"]
    for w in [span, *data["windows"][:-1]]:
        lines += ["", "### "+w["label"], "",
                  "|方案|笔数|多单胜/总|空单胜/总|净额|回撤|去最佳单|加费|延迟|ETH 优先|联合压力|",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for k, v in w["variants"].items():
            outcomes = "|".join(f"{v['byDirection'][s]['wins']}/{v['byDirection'][s]['trades']}" for s in ("long","short"))
            values = "|".join(f"{w['stresses'][k][s]['netPnl']:+.2f}" for s in (*rotation.SHOCKS,"joint"))
            lines.append(f"|{v['label']}|{v['trades']}|{outcomes}|{v['netPnl']:+.2f}|{v['maxDrawdownPct']:.2f}%|"
                         f"{v['withoutBest']:+.2f}|{values}|")
    return "\n".join(lines)+"\n\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--legacy-python", default=os.getenv("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请设置原版 ABU 解释器。")
    if hashlib.sha256((REPORTS/"confirmation-plan.md").read_bytes()).hexdigest() != PLAN:
        raise ValueError("第五轮方案校验失败。")
    data = rotation_study.read_previous()
    windows = []
    for year in PERIODS:
        w = window(args.external_dir, year, args.legacy_python)
        windows.append(w)
        print(year, {k:round(v["netPnl"],2) for k,v in w["variants"].items()}, flush=True)
    data["confirmation"] = report(windows, data)
    cycle_study.write(data, args.output_dir)


if __name__ == "__main__":
    main()
