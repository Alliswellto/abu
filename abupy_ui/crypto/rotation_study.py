"""Rolling, prior-only selection of BTC/ETH long criteria. No exchange access."""
import argparse
import hashlib
import json
import os
from pathlib import Path

from . import contract_replay as engine
from . import cycle, cycle_study, entry_points, refinement, refinement_study, rotation
from .dual_gate import MAX_DRAWDOWN, MIN_TRADES, TARGET
from .entry_study import REPORTS, audit, binance
from .timing import FIFTEEN, MINUTE
from .timing_study import stats

PLAN = "eb9a1ad889a7d3da127bf5dc9369e470c815129bc347dd50e3caccaa03fa1b37"
CONTINUOUS = refinement_study.CONTINUOUS
PERIODS = (2022, 2023, 2024, 2025, CONTINUOUS, 2021, 2020)
ROLLING = (2025, CONTINUOUS)


def read_previous():
    if hashlib.sha256((REPORTS/"rotation-plan.md").read_bytes()).hexdigest() != PLAN:
        raise ValueError("第四轮试验方案校验失败。")
    data = json.loads((REPORTS/"cycle-study.json").read_bytes())
    if data["refinement"]["planHash"] != refinement_study.PLAN:
        raise ValueError("需要对应的第三轮研究报告。")
    data.pop("confirmation", None)  # Later trials must be recalculated against this report.
    return data


def load(cache, year):
    if year not in PERIODS:
        raise ValueError("未知的第四轮研究年份。")
    if year in (2020, 2021):
        samples, start, end = binance(cache, year, range(1,13))
        return samples, start, end, None, {s: dict(prices=x["sha256"]) for s,x in samples.items()}
    samples, start, end = refinement_study.inputs(cache, year)
    interest, coverage = refinement_study.interest_inputs(cache, samples, year)
    return samples, start, end, interest, coverage


def evaluate(market, context, interest):
    orders = rotation.books(*context, interest)
    delayed = rotation.books(*context, interest, delay=FIFTEEN)
    return compare(market, orders, delayed, rotation.LABELS, interest is None)


def compare(market, orders, delayed, labels, only_longs, *, joint=False):
    variants, stresses = {}, {}

    def replay(points, fee=engine.FEE_RATE):
        trial = cycle.replay(market, points, profit_lock=True, fee_rate=fee)
        for trade in trial["trades"]:
            i = (trade["entryTime"] - market.start)//MINUTE
            if market.markets[trade["symbol"]][i]["v"] <= 0:
                raise ValueError("入场分钟没有成交量。")
        return trial, audit(trial)

    for key, label in labels.items():
        events = orders[key]
        result, accounting = replay(events)
        if only_longs and key == "baseline":
            label = "第三轮原多单"
        row = stats(result, dict(events=events), market, label)
        row.update(accounting)
        refinement.annotate(row, result)
        variants[key] = row
        # Open gaps still precede intraminute touches. Only change the tie break.
        reverse = {s: [dict(e, score=2 if s == "ETH" else 1) for e in book] for s, book in events.items()}
        runs = {}
        scenarios = [("fee", events, .0015), ("delay", delayed[key], engine.FEE_RATE),
                     ("reverse", reverse, engine.FEE_RATE)]
        if joint:
            scenarios.append(("joint", delayed[key], .0015))
        for name, book, fee in scenarios:
            trial, _ = replay(book, fee)
            runs[name] = cycle_study.compact(trial["metrics"])
        stresses[key] = runs
    return variants, stresses


def window(cache, year, executable):
    samples, start, end, interest, coverage = load(cache, year)
    five, fast, medium, runtime = entry_points.inputs(samples, executable)
    market = engine._prepare(samples, start, end)
    del samples
    variants, stresses = evaluate(market, (five, fast, medium), interest)
    label = "2026 年至 12 月 13 日 · 连续账户" if year == CONTINUOUS else f"{year} 年"
    if interest is None:
        label += " · 仅多单"
    return dict(year=year, label="币安 · " + label, start=start, end=end, runtime=runtime,
                symbols=list(five), coverage=coverage, variants=variants, stresses=stresses)


def checks(row, stress, benchmark):
    profit = (row["netPnl"] > max(0, benchmark) and row["maxDrawdownPct"] <= MAX_DRAWDOWN
              and rotation.floor(row, stress) > 0)
    directions = all(d["trades"] >= MIN_TRADES and d["winRate"] >= TARGET
                     and d["lower95"] >= TARGET and d["netPnl"] > 0
                     for d in (row["byDirection"][k] for k in ("long", "short")))
    return dict(profit=profit, directions=directions)


def verify(w, old):
    if any(w[k] != old[k] for k in ("start", "end", "coverage")):
        raise ValueError("第三轮归档或时间窗口不一致。")
    row, previous = w["variants"]["baseline"], old["variants"]["lock"]
    if any(row[k] != previous[k] for k in ("fills","netPnl","trades","fees","fundingCash","slippage","maxDrawdownPct")):
        raise ValueError("无法复现第三轮逐笔成交或成本。")
    if any(w["stresses"]["baseline"][k] != old["lockStress"][k] for k in ("fee","delay")):
        raise ValueError("无法复现第三轮压力测试。")


def report(windows, previous):
    if [w["year"] for w in windows] != list(PERIODS):
        raise ValueError("滚动回放必须包含全部七个指定区间。")
    old = {w["year"]:w for w in previous["refinement"]["windows"]}
    history = {}
    for w in windows:
        y = w["year"]
        if y >= 2022:
            verify(w, old[y])
        elif any(v["byDirection"]["short"]["trades"] for v in w["variants"].values()):
            raise ValueError("早期多单回溯期出现空单。")
        for k in rotation.LABELS:
            if set(w["stresses"][k]) != set(rotation.SHOCKS):
                raise ValueError("缺少完整的压力对照。")
        decision, status, primary = None, None, "fast"
        if y in ROLLING:
            decision = rotation.select(2026 if y == CONTINUOUS else y, history)
            primary = decision["selected"]
            status = checks(w["variants"][primary], w["stresses"][primary], w["variants"]["baseline"]["netPnl"])
            note = "仅用前三年评分选组。已见过该年旧策略表现，属于历史复核。"
            note += "通过当年收益检验。" if status["profit"] else "未通过当年收益检验。"
            if not status["directions"]:
                note += "多空样本或胜率未达标。"
        elif y >= 2022:
            note = "候选开发期，参考组为一小时突破，未做当年滚动选择。"
        else:
            note = ("新增早期参考期。" if y == 2020 else "旧研究使用过部分数据。")
            note += "双币仅做多，不使用持仓量。预先指定一小时突破为参考组，不参与年度评分。"
        history[y] = dict(w, primary=primary, selection=decision, checks=status, note=note)
    outcomes = [history[y]["checks"] for y in ROLLING]
    return dict(planHash=PLAN, windows=[history[k] for k in sorted(history, reverse=True)],
                profitPassed=all(c["profit"] for c in outcomes), passed=all(all(c.values()) for c in outcomes),
                notes=[
                    "每个账户独立从 700 USDT 开始，前两天预热。BTC 和 ETH 最多同时持有一仓，敞口上限 1 倍，单笔计划风险 0.75%。各组及各年结果不能相加。",
                    "用双币 48 小时同向与 ABU 5 分钟 MA5、15 分钟 MA20 及 ATR14 筛选突破。低波动突破要求 1 小时上涨至少 2%，此前 ATR14 占价格的比例低于 0.45%。",
                    "放量组要求近一小时均量至少为此前 24 小时的两倍。低波动放量组另要求此前 ATR14 占比低于 0.30%。空单沿用第三轮盘中利润保护，早期两年仅做多。",
                    "信号收盘后下一根 5 分钟内触价执行，按 1 分钟行情撮合。最长持有 24 小时，同币冷却 12 小时。单边手续费 0.10%、滑点 0.05%，另计不利取整与资金费。",
                    "收益检验要求超过基准、扣除最大盈利单及三项压力下仍盈利，且最大回撤不超过 15%。候选从多个历史试验中选取，资金费参考结算分钟开盘价，未模拟排队和盘口深度。"])


def markdown(data):
    lines = ["# 第四轮 · 滚动筛选", "",
             "两年均通过收益复核。" if data["profitPassed"] else "两年未能同时通过收益复核。",
             "仅作历史研究，未连接交易账户。详见[第四轮试验方案](rotation-plan.md)。", "",
             "## 年度选择与复核", "",
             "|年度|组别|前三年评分|多单胜/总|多单净额|空单胜/总|空单净额|合计净额|期末|最大回撤|",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for w in data["windows"]:
        if not w["selection"]:
            continue
        key = w["primary"]
        v = w["variants"][key]
        d = v["byDirection"]
        sides = "|".join(f"{d[k]['wins']}/{d[k]['trades']}|{d[k]['netPnl']:+.2f}" for k in ("long","short"))
        lines.append(f"|{w['label']}|{v['label']}|{w['selection']['scores'][key]:.2f}|{sides}|"
                     f"{v['netPnl']:+.2f}|{v['equity']:.2f}|{v['maxDrawdownPct']:.2f}%|")
    lines.extend([""] + ["- "+note for note in data["notes"]])
    for w in data["windows"]:
        lines.extend(["", "### "+w["label"], "", w["note"], ""])
        if w["selection"]:
            dec = w["selection"]
            lines.extend(["评分期为 " + "、".join(map(str,dec["years"])) + " 年。年度评分取四项检验最低净额，再跨年平均。"
                          "三年合计至少 30 笔多单的组可参加筛选。", ""])
        lines.extend(["|方案|历史评分|笔数|净额|每笔|最大回撤|去最佳单|手续费 0.15%|延迟 15 分钟|ETH 优先|",
                      "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
        for key, row in w["variants"].items():
            score = f"{w['selection']['scores'][key]:+.2f}" if w["selection"] else "—"
            name = row["label"]
            if key == w["primary"]:
                name += "（选中）" if w["selection"] else "（参考）"
            stress = "|".join(f"{w['stresses'][key][k]['netPnl']:+.2f}" for k in rotation.SHOCKS)
            mean = f"{row['perTrade']:+.2f}" if row["trades"] else "—"
            lines.append(f"|{name}|{score}|{row['trades']}|{row['netPnl']:+.2f}|{mean}|{row['maxDrawdownPct']:.2f}%|"
                         f"{row['withoutBest']:+.2f}|{stress}|")
    return "\n".join(lines)+"\n\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--legacy-python", default=os.getenv("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请设置原版 ABU 解释器。")
    data = read_previous()
    windows = []
    for year in PERIODS:
        w = window(args.external_dir, year, args.legacy_python)
        windows.append(w)
        print(w["label"], {k:round(v["netPnl"], 2) for k,v in w["variants"].items()}, flush=True)
    data["rotation"] = report(windows, data)
    cycle_study.write(data, args.output_dir)


if __name__ == "__main__":
    main()
