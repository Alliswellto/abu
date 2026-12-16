"""Offline evaluation of lagged open interest on two linear USDT perpetuals."""
import argparse
import hashlib
import json
import os
from pathlib import Path

from . import contract_replay as engine
from . import cycle, entry_points, oi_archive
from .entry_study import REPORTS, audit, binance
from .naive_bench import buy_hold
from .native_factors import legacy_job
from .strategy import INITIAL
from .timing import FIVE, FIFTEEN, aggregate
from .timing_study import replay, stats

PLAN = "b97f18725d4a4205f52a229deb9eb745e0a2d32ce443f25ac11641cb94311d6c"
YEARS = (2026, 2025, 2024, 2023, 2022)
LABELS = {"aligned": "双币同向与持仓量", "alignedPrice": "双币同向无持仓量", **cycle.LABELS}


def compact(m):
    return {k: m[k] for k in ("trades", "netPnl", "maxDrawdownPct")}


def previous(market, context):
    orders = {}
    for symbol in market.markets:
        pairs = entry_points.points(symbol, *context, market.start, market.end)
        orders[symbol] = [p for pair in pairs if (p := entry_points.choose(pair, None, "pullback"))]
    result = replay(market, dict(timing="touch", events=orders))
    audit(result)
    return dict(compact(result["metrics"]), label="顺势回踩")


def pressure_test(market, main, delayed):
    stress = {}
    for name, orders, fee in (("fee", main, .0015), ("delay", delayed, engine.FEE_RATE)):
        result = cycle.replay(market, orders, fee_rate=fee)
        audit(result)
        stress[name] = compact(result["metrics"])
    return stress


def comparisons(cache, samples, start, end, context, exits):
    five, fast, medium = context
    data = {}
    delayed = {}
    coverage = {}
    for symbol, sample in samples.items():
        hashes = {}
        oi = oi_archive.load_period(cache, symbol, sample["start"], end, hashes=hashes)
        if len(hashes) != (end - sample["start"]) // oi_archive.DAY:
            raise ValueError(f"{symbol} 缺少未平仓量日档，请先核对缓存。")
        slots = (end - sample["start"]) // FIVE
        if len(oi) < .99 * slots:
            raise ValueError(f"{symbol} 未平仓量有效快照不足 99%。")
        manifest = json.dumps(hashes, sort_keys=True).encode()
        coverage[symbol] = dict(files=len(hashes), missing=slots-len(oi),
                                digest=hashlib.sha256(manifest).hexdigest(), prices=sample["sha256"])
        args = five[symbol], fast[symbol], medium[symbol], oi
        data[symbol] = cycle.events(*args)
        delayed[symbol] = cycle.events(*args, delay=FIFTEEN)["cycle"]
    market = engine._prepare(samples, start, end)
    books = {k: {s: v[k] for s, v in data.items()} for k in cycle.LABELS}
    books["aligned"] = cycle.aligned(books["cycle"], five)
    books["alignedPrice"] = cycle.aligned(books["control"], five)
    variants = {}
    for key, label in LABELS.items():
        orders = books[key]
        result = cycle.replay(market, orders)
        variants[key] = dict(stats(result, dict(events=orders), market, label), **audit(result))
    early = {s: {side: set(row[side]) for side in ("long", "short")} for s, row in exits.items()}
    reason = "另用 ABU 15 分钟反向突破近 10 根收盘价离场，确认后的下一分钟开盘执行。"
    orders = {s: [dict(p, reasons=p["reasons"]+[reason]) for p in entries]
              for s, entries in books["aligned"].items()}
    result = cycle.replay(market, orders, early_exits=early)
    variants["exit"] = dict(stats(result, dict(events=orders), market, "ABU 反向突破离场"), **audit(result))
    return dict(variants=variants, previous=previous(market, context), coverage=coverage,
                firstStress=pressure_test(market, books["cycle"], delayed),
                stress=pressure_test(market, books["aligned"], cycle.aligned(delayed, five, delay=FIFTEEN)))


def qualifies(variants, stress, *, aligned=True):
    main = variants["aligned" if aligned else "cycle"]
    references = ("cycle", "alignedPrice") if aligned else ("control",)
    return (main["withoutBest"] > 0 and main["netPnl"] > 0
            and all(main["netPnl"] > variants[k]["netPnl"] for k in references)
            and stress["fee"]["netPnl"] > 0 and stress["delay"]["netPnl"] > 0)


def window(cache, year, executable):
    samples, start, end = binance(cache, year, range(1, 12 if year == 2026 else 13))
    five, fast, medium, runtime = entry_points.inputs(samples, executable)
    series = {s: aggregate(rows, FIFTEEN) for s, rows in five.items()}
    exits = legacy_job("_exit_legacy", dict(series=series, periodMs=FIFTEEN), executable)
    runtime["sources"].update(exits["runtime"]["sources"])
    data = comparisons(cache, samples, start, end, (five, fast, medium), exits["series"])
    hold = compact(buy_hold(samples, start, end))
    passed = qualifies(data["variants"], data["stress"])
    first_passed = qualifies(data["variants"], data["firstStress"], aligned=False)
    test = year in (2022, 2026)
    status = ("本段用于开发双币同向条件，不能作为检验。" if not test else
              "本段通过历史研究条件。" if passed else "本段未通过历史研究条件。")
    first_status = {2024: "第一轮开发期。", 2022: "第一轮规则的追加回看。"}.get(
        year, "本段通过第一轮条件。" if first_passed else "本段未通过第一轮条件。")
    gaps = "、".join(f"{s} {d['missing']} 条" for s, d in data["coverage"].items())
    note = f"年初两天预热。持仓量缺测 {gaps}，跳过依赖这些时点的信号。"
    return dict(data, year=year, start=start, end=end,
                symbols=list(samples), runtime=runtime, hold=hold, passed=passed if test else None,
                firstPassed=first_passed if year in (2023, 2025, 2026) else None,
                firstNote=first_status + note, note=status + note)


def with_reference(row, previous_flow):
    """Attach a prior study only for identical markets, input archives and dates."""
    year = row["year"]
    label = f"币安 · {year} 年" + (" 1 至 11 月" if year == 2026 else "")
    window = dict(row, label=label)
    if previous_flow["initial"] != INITIAL or previous_flow["market"] != "perp" or previous_flow["venue"] != "Binance":
        return window
    for old in previous_flow["windows"]:
        if (old["start"], old["end"]) != (row["start"], row["end"]):
            continue
        if old["inputs"] != {symbol: item["prices"] for symbol, item in row["coverage"].items()}:
            continue
        baseline = compact(old["variants"]["flow"])
        window["previousFlow"] = baseline
        text = f"同期上版主动成交模型共 {baseline['trades']} 笔，扣费净额 {baseline['netPnl']:+.2f} U。"
        for key in ("firstNote", "note"):
            window[key] += text
        break
    return window


def report(windows):
    if [w["year"] for w in windows] != list(YEARS):
        raise ValueError("须完整保留所有检验年份和开发年份。")
    prior = json.loads((REPORTS/"flow-study.json").read_bytes())
    windows = [with_reference(w, prior) for w in windows]
    passed = all(w["passed"] for w in windows if w["year"] in (2022, 2026))
    return dict(venue="Binance", market="perp", primary="aligned", initial=INITIAL, passed=passed,
                planHash=PLAN, windows=windows, notes=[
                    "第一轮增仓跟随、减仓反转。第二轮再要求 BTC、ETH 过去 48 小时的涨跌同时与交易方向一致。各组独立从 700 USDT 起步，不可相加。",
                    "最近持仓量和对应价格均滞后 5 分钟。按已收盘的 ABU 5 分钟 MA5、15 分钟 MA20 判断，接下来 5 分钟触价成交。",
                    "ABU 反向突破离场组在第二轮基础上，额外检查 15 分钟收盘是否反向突破近 10 根收盘价。该组只作退出对照。",
                    "两币同时最多一仓，最高 1 倍敞口，计划风险 0.75%。止损取 4 倍 15 分钟 ATR14 与 1.2% 中的较大者。最多持有 24 小时，同币平仓后冷却 12 小时。",
                    "单边手续费 0.10%、滑点 0.05%，另计档位取整和历史资金费。资金费按结算分钟开盘价估算，未模拟订单排队、深度或强平。",
                    "第一轮使用 2024 年选参。第二轮考察过 2023 至 2025 年，已见 2026 年第一轮结果。2022 年为追加的早期检验。均为历史回放，不发单，不代表未来收益。"])


def markdown(data):
    lines = ["# 合约持仓量与波段复核", "",
             "双币同向组达到两段预设研究条件。" if data["passed"] else "双币同向组未能同时通过两段研究检验。",
             "第一轮依据 2024 年选择增仓延续与减仓反转规则。第二轮根据 2023 至 2025 年的历史成交加入双币同向限制，另用 2022 年和已知首轮结果的 2026 年复核。",
             "详见[试验方案](cycle-plan.md)。以下各年均从 1 月 3 日 UTC 开始，2026 年止于 11 月底。", "",
             "|区间|方案|平仓|多单净额|空单净额|参考价差|手续费|滑点及取整|资金费|扣费净额|每笔|去掉最大盈利单|最大回撤|",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for w in data["windows"]:
        for v in w["variants"].values():
            long, short = (v["byDirection"][k] for k in ("long", "short"))
            avg = f"{v['perTrade']:+.2f}" if v["trades"] else "—"
            lines.append(f"|{w['year']}|{v['label']}|{v['trades']}|{long['netPnl']:+.2f}|{short['netPnl']:+.2f}|"
                         f"{v['grossPnl']:+.2f}|{v['fees']:.2f}|{v['slippage']:.2f}|{v['fundingCash']:+.4f}|"
                         f"{v['netPnl']:+.2f}|{avg}|{v['withoutBest']:+.2f}|{v['maxDrawdownPct']:.2f}%|")
    lines += ["", "## 双币同向与持仓量的压力测试及同期对照", "",
              "金额均为 USDT。加费和延迟各自重新回放，前者只将单边手续费增至 0.15%，后者将参考的持仓量和同期价格滞后至 15 分钟。", "",
              "|年份|期末权益|多单胜/总|空单胜/总|加费净额|延迟净额|顺势回踩净额|等额持有净额|",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for w in data["windows"]:
        row = w["variants"][data["primary"]]
        sides = "|".join(f"{d['wins']}/{d['trades']}" for d in row["byDirection"].values())
        lines.append(f"|{w['year']}|{row['equity']:.2f}|{sides}|{w['stress']['fee']['netPnl']:+.2f}|"
                     f"{w['stress']['delay']['netPnl']:+.2f}|{w['previous']['netPnl']:+.2f}|{w['hold']['netPnl']:+.2f}|")
    lines += ["", "## 第一轮原组合的压力测试", "", "|年份|加费净额|延迟净额|", "|---|---:|---:|"]
    for w in data["windows"]:
        stress = w["firstStress"]
        lines.append(f"|{w['year']}|{stress['fee']['netPnl']:+.2f}|{stress['delay']['netPnl']:+.2f}|")
    lines += ["", "## 双币同向组检验记录", ""] + [f"- {w['year']} 年。{w['note']}" for w in data["windows"]]
    content = "\n".join(lines + ["", "## 口径与限制", ""] + ["- " + n for n in data["notes"]]) + "\n"
    if "refinement" in data:
        from .refinement_study import markdown as refinement_markdown
        content = refinement_markdown(data["refinement"]) + content
    if "rotation" in data:
        from .rotation_study import markdown as rotation_markdown
        content = rotation_markdown(data["rotation"]) + content
    if "confirmation" in data:
        from .confirmation_study import markdown as confirmation_markdown
        content = confirmation_markdown(data["confirmation"]) + content
    return content


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--legacy-python", default=os.getenv("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请提供原版 ABU 的 Python 解释器。")
    if hashlib.sha256((REPORTS/"cycle-plan.md").read_bytes()).hexdigest() != PLAN:
        raise ValueError("持仓量试验方案校验失败。")
    windows = []
    for year in YEARS:
        w = window(args.external_dir, year, args.legacy_python)
        windows.append(w)
        print(w["label"], w["note"], flush=True)
    data = report(windows)
    write(data, args.output_dir)


def write(data, directory):
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    directory.mkdir(parents=True, exist_ok=True)
    (directory/"cycle-study.json").write_text(raw+"\n", encoding="utf-8")
    (directory/"cycle-study.md").write_text(markdown(data), encoding="utf-8")


if __name__ == "__main__":
    main()
