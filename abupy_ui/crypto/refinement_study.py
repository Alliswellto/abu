"""Re-evaluate the asymmetric strategy, retaining the two frozen cycle rounds."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path

from . import contract_replay as engine
from . import cycle, cycle_study, december_archive, entry_points, oi_archive, refinement
from .dual_gate import MIN_TRADES
from .entry_study import REPORTS, audit, binance
from .timing import FIVE, FIFTEEN
from .timing_study import stats


PLAN = "6cd4cda7878b918a3eefa6fd074c178acd24f8479a99dabf88626d6ed786f395"
DECEMBER = 202612
CONTINUOUS = 202600
PERIODS = (CONTINUOUS, 2026, DECEMBER, 2025, 2024, 2023, 2022, 2021)
EXTRA = (2021, DECEMBER)


def inputs(cache, year):
    if year not in PERIODS:
        raise ValueError("未知的多空复核区间。")
    if year not in (DECEMBER, CONTINUOUS):
        return binance(cache, year, range(1, 12 if year == 2026 else 13))
    # The December-only sample warms up for November. The continuous book
    # carries its original January warmup through the December boundary.
    months = [11] if year == DECEMBER else range(1, 12)
    samples, first, boundary = binance(cache, 2026, months)
    start = boundary if year == DECEMBER else first
    for symbol, sample in samples.items():
        more = december_archive.load_december(cache, symbol)
        if boundary != more["start"] or more["end"] != december_archive.END:
            raise ValueError("跨月行情未接续。")
        sample["bars"].extend(more["bars"])
        sample["funding"].extend(more["funding"])
        sample["sha256"].update(more["sha256"])
        sample["end"] = more["end"]
    return samples, start, december_archive.END


def interest_inputs(cache, samples, year):
    interest, coverage = {}, {}
    for s, sample in samples.items():
        coverage[s] = dict(prices=sample["sha256"])
        if year == 2021 and s == "ETH":
            continue
        start, end = sample["start"], sample["end"]
        manifest = {}
        snapshots = oi_archive.load_period(cache, s, start, end, hashes=manifest)
        slots = (end-start)//FIVE
        if len(manifest) != (end-start)//oi_archive.DAY or len(snapshots) < .99*slots:
            raise ValueError(f"{s} 持仓量归档缺失或有效快照不足 99%。")
        digest = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        coverage[s].update(files=len(manifest), missing=slots-len(snapshots), digest=digest)
        interest[s] = snapshots
    return interest, coverage


def evaluate(market, context, interest):
    books = refinement.books(*context, interest)
    variants = {}
    for key, label in refinement.LABELS.items():
        events = books[key]
        result = cycle.replay(market, events, short_guard=key in ("split", "guard"), profit_lock=key == "lock")
        row = stats(result, dict(events=events), market, label)
        row.update(audit(result))
        refinement.annotate(row, result)
        variants[key] = row

    delayed = refinement.books(*context, interest, delay=FIFTEEN)

    def stress(key):
        checks = {}
        for name, orders, fee in (("fee", books[key], .0015), ("delay", delayed[key], engine.FEE_RATE)):
            trial = cycle.replay(market, orders, short_guard=key=="split", profit_lock=key=="lock", fee_rate=fee)
            audit(trial)
            checks[name] = cycle_study.compact(trial["metrics"])
        return checks

    return variants, stress("split"), stress("lock")


def checks(variants, stress):
    main = variants["split"]
    return dict(samples=all(d["trades"] >= MIN_TRADES for d in main["byDirection"].values()),
                positive=main["netPnl"] > 0, withoutBest=main["withoutBest"] > 0,
                beatsPrevious=main["netPnl"] > variants["baseline"]["netPnl"],
                fee=stress["fee"]["netPnl"] > 0, delay=stress["delay"]["netPnl"] > 0)


def window(cache, year, executable):
    samples, start, end = inputs(cache, year)
    interest, coverage = interest_inputs(cache, samples, year)
    five, fast, medium, runtime = entry_points.inputs(samples, executable)
    market = engine._prepare(samples, start, end)
    del samples
    variants, stress, lock_stress = evaluate(market, (five, fast, medium), interest)
    evidence = checks(variants, stress)
    if year == CONTINUOUS:
        note = "补充连续回放。1 月 3 日从 700 U 开始，12 月 1 日保留持仓、余额及冷却状态。与两个分段重叠，不能相加。"
    elif year == 2021:
        note = "追加历史检验。ETH 缺少全年持仓量，只交易 BTC，ETH 价格用于方向确认。"
    elif year == DECEMBER:
        note = "追加短期观察。11 月仅预热，12 月 1 日从空仓开始，未和前一段接续资金。"
    elif year in (2025, 2026):
        note = "已查看过第二轮结果，以下为历史复核。"
    else:
        note = "用于条件探索的历史数据，不能作为独立验证。"
    if not evidence["samples"]:
        note += f"多空至少一侧未满 {MIN_TRADES} 笔，样本不足。"
    label = {CONTINUOUS: "2026 年至 12 月 13 日 · 连续账户",
             2021: "2021 年 · 仅 BTC", 2026: "2026 年 1 至 11 月", DECEMBER: "2026 年 12 月 1 至 13 日"}
    return dict(year=year, start=start, end=end, symbols=list(interest), runtime=runtime,
                coverage=coverage, variants=variants, stress=stress, lockStress=lock_stress, checks=evidence,
                label="币安 · " + label.get(year, f"{year} 年"), note=note)


def verify_comparison(w, old):
    """Refuse to claim a change when even the baseline cannot be reproduced."""
    if (w["start"], w["end"], w["coverage"]) != (old["start"], old["end"], old["coverage"]):
        raise ValueError("两次回放的区间或数据指纹不同。")
    new = w["variants"]["baseline"]
    baseline = old["variants"]["aligned"]
    if (new["fills"] != baseline["fills"] or new["trades"] != baseline["trades"]
            or not all(math.isclose(new[k], baseline[k], abs_tol=1e-8)
                       for k in ("netPnl", "maxDrawdownPct", "fees", "slippage", "fundingCash"))):
        raise ValueError("第二轮成交未能逐笔重现。")


def verify_continuity(groups):
    full, earlier, later = (groups[k] for k in (CONTINUOUS, 2026, DECEMBER))
    if (earlier["end"] != later["start"] or full["start"] != earlier["start"]
            or full["end"] != later["end"]):
        raise ValueError("年度和 12 月分段区间不匹配。")
    for key in refinement.LABELS:
        cutoff = earlier["end"]
        def prefix(w):
            return [t for t in w["variants"][key]["fills"] if t["exitTime"] < cutoff]
        if prefix(full) != prefix(earlier):
            raise ValueError("补充 12 月数据后改变了之前的已完成交易。")


def report(windows, original):
    if [w["year"] for w in windows] != list(PERIODS) or original["planHash"] != cycle_study.PLAN:
        raise ValueError("多空复核区间不全或历史报告版本不一致。")
    previous = {w["year"]: w for w in original["windows"]}
    passed = True
    for w in windows:
        if w["year"] in EXTRA:
            passed &= all(checks(w["variants"], w["stress"]).values())
        elif w["year"] != CONTINUOUS:
            verify_comparison(w, previous[w["year"]])
    verify_continuity({w["year"]: w for w in windows})
    return dict(primary="split", windows=windows, planHash=PLAN, passed=passed, notes=[
        "按 5 分钟已收盘信号设置触发价，下一根 5 分钟触价执行。BTC 和 ETH 最近 48 小时须与入场同向。参考价格和持仓量均滞后 5 分钟。",
        "多单要求 1 小时涨幅至少 2% 或 12 小时涨幅至少 4%，收盘高于 ABU 5 分钟 MA5，且高于 15 分钟 MA20 超过 3 倍 ATR14。多单不设持仓量门槛。",
        "空单保留第二轮入场。15 分钟收盘估计净利润达到一轮交易成本后，若后续收盘估计净利润不再为正，下一分钟开盘回补。价格跳空仍可能亏损。",
        "盘中保护组是看过结果后追加的探索。在同样的启动时点设回补触发价，目标保留半轮成本的净利润。跳空、滑点和后续资金费可能导致亏损。",
        "每组独立从 700 USDT 开始，最多一仓、1 倍敞口、0.75% 计划风险。最长持有 24 小时，同币冷却 12 小时。费用、滑点、档位与资金费沿用第二轮。",
        "单边手续费 0.10%、滑点 0.05%，资金费按结算分钟开盘价估算。历史模拟没有订单排队或深度。未接入交易账户。"])


def markdown(data):
    lines = ["# 第三轮 · 多空分开", "",
             "追加两期达到研究条件。" if data["passed"] else "追加两期未同时达到研究条件。未放行交易。",
             "下表为各组独立账户的扣费净额，单位 USDT。各年 1 月 3 日起，2026 年另列 12 月短期观察。连续账户与分段重叠，不能相加。", "",
             "|区间|第二轮|仅加空单保护|仅强动量多单|第三轮|多单胜/总|空单胜/总|每笔|最大回撤|去掉最佳一笔|加费|延迟|",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for w in data["windows"]:
        v, stress = w["variants"], w["stress"]
        row = v["split"]
        sides = "|".join(f"{d['wins']}/{d['trades']}" for d in (row["byDirection"][k] for k in ("long","short")))
        pnl = "|".join(f"{v[k]['netPnl']:+.2f}" for k in ("baseline","guard","longOnly","split"))
        mean = f"{row['perTrade']:+.2f}" if row["trades"] else "—"
        lines.append(f"|{w['label']}|{pnl}|{sides}|{mean}|{row['maxDrawdownPct']:.2f}%|{row['withoutBest']:+.2f}|"
                     f"{stress['fee']['netPnl']:+.2f}|{stress['delay']['netPnl']:+.2f}|")
    lines += ["", "仅加空单保护组仍用第二轮的多单规则。加费和延迟分别将单边手续费升至 0.15%、将信号参考数据改为 15 分钟前。",
              "", "## 第三轮成本与方向", "",
              "|区间|多单净额|空单净额|参考价差|手续费|滑点及取整|资金费|期末权益|",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for w in data["windows"]:
        r = w["variants"]["split"]
        d = r["byDirection"]
        lines.append(f"|{w['label']}|{d['long']['netPnl']:+.2f}|{d['short']['netPnl']:+.2f}|"
                     f"{r['grossPnl']:+.2f}|{r['fees']:.2f}|{r['slippage']:.2f}|{r['fundingCash']:+.4f}|{r['equity']:.2f}|")
    lines += ["", "## 盘中利润保护 · 追加探索", "",
              "查看过各期结果后设计，只改变已启动保护的空单的退出方式。以下各期均未独立验证。",
              "", "|区间|笔数|多单净额|空单净额|合计净额|每笔|最大回撤|去掉最佳一笔|加费|延迟|",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for w in data["windows"]:
        r, stress = w["variants"]["lock"], w["lockStress"]
        d = r["byDirection"]
        avg = f"{r['perTrade']:+.2f}" if r["trades"] else "—"
        lines.append(f"|{w['label']}|{r['trades']}|{d['long']['netPnl']:+.2f}|{d['short']['netPnl']:+.2f}|"
                     f"{r['netPnl']:+.2f}|{avg}|{r['maxDrawdownPct']:.2f}%|{r['withoutBest']:+.2f}|"
                     f"{stress['fee']['netPnl']:+.2f}|{stress['delay']['netPnl']:+.2f}|")
    return "\n".join(lines+[""]+["- "+n for n in data["notes"]])+"\n\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--legacy-python", default=os.getenv("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请设置原版 ABU 解释器。")
    if hashlib.sha256((REPORTS/"refinement-plan.md").read_bytes()).hexdigest() != PLAN:
        raise ValueError("第三轮方案校验失败。")
    data = json.loads((REPORTS/"cycle-study.json").read_bytes())
    data.pop("rotation", None)
    data.pop("confirmation", None)
    windows = []
    for year in PERIODS:
        w = window(args.external_dir, year, args.legacy_python)
        windows.append(w)
        print(w["label"], {k:round(v["netPnl"], 2) for k,v in w["variants"].items()}, flush=True)
    data["refinement"] = report(windows, data)
    cycle_study.write(data, args.output_dir)


if __name__ == "__main__":
    main()
