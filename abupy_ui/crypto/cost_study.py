"""Compare fixed cost and trend filters on the same BTC/ETH paper executions."""

import argparse
import json
import math
from collections import deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import fmean

from .contract_data import EIGHT_HOURS, load_contract_sample
from .contract_replay import contract_portfolio
from .dual_gate import accepts, decision_chart, evidence
from .dual_strategy import FIVE, MINUTE, signal_candidates
from .evaluate_perpetual import DAY, SYMBOLS, midnight
from .evaluate_week import aggregate_five, validate_minutes
from .strategy import FEE, INITIAL, ROUND_TRIP_COST, SLIPPAGE

HOUR = 60 * MINUTE
COOLDOWN = 30 * MINUTE
MIN_ATR = 1.5 * ROUND_TRIP_COST
WINDOWS = ((date(2026, 12, 7), date(2026, 12, 14)), (date(2026, 11, 16), date(2026, 12, 7)))


def filter_context(bars):
    """Map a closed 5m signal time to prior ATR and the last complete UTC-hour trend."""
    ranges = deque(maxlen=14)
    closes = deque(maxlen=21)
    previous = None
    previous_end = None
    contiguous_since = None
    contexts = {}
    for bar in bars:
        if bar.get("closed") is not True:
            continue
        start, end = bar["t"], bar["end"]
        if start % FIVE or end != start + FIVE or (previous_end and start < previous_end):
            raise ValueError("需要依次提供 UTC 对齐的 5 分钟 K 线。")
        if start != previous_end:
            ranges.clear()
            closes.clear()
            contiguous_since = start
            previous = None
        if end % HOUR == 0 and end - contiguous_since >= HOUR:
            closes.append(bar["c"])
        if len(closes) == 21 and len(ranges) == 14:
            hours = list(closes)
            fast, slow, prior = fmean(hours[-5:]), fmean(hours[1:]), fmean(hours[:-1])
            trend = "neutral"
            if fast > slow > prior:
                trend = "long"
            elif fast < slow < prior:
                trend = "short"
            ratio = fmean(ranges) / previous
            contexts[end] = dict(atrRatio=ratio, atrPassed=ratio >= MIN_ATR or math.isclose(ratio, MIN_ATR),
                                 hourlyTrend=trend, hourlyEnd=end // HOUR * HOUR,
                                 ma5=fast, ma20=slow, previousMa20=prior)
        if previous is not None:
            ranges.append(max(bar["h"], previous) - min(bar["l"], previous))
        previous, previous_end = bar["c"], end
    return contexts


def _metrics(metrics):
    keys = ("trades", "wins", "winRate", "netPnl")
    result = {k: metrics[k] for k in (*keys, "equity", "fees", "slippage", "fundingCash", "maxDrawdownPct")}
    result["byDirection"] = {side: {k: m[k] for k in keys} for side, m in metrics["byDirection"].items()}
    return result


def cost_candidates(bars, study, start, end):
    """Return both entry sets for matched execution studies."""
    counts = dict(candidates=0, atrPassed=0, trendPassed=0)
    contexts = filter_context(bars)
    baseline, filtered = [], []
    for event in signal_candidates(bars):
        t, side = event["time"], event["direction"]
        if not start <= t < end or not accepts(event, study["directions"][side]["policy"]):
            continue
        baseline.append(event)
        counts["candidates"] += 1
        if contexts[t]["atrPassed"]:
            counts["atrPassed"] += 1
            if contexts[t]["hourlyTrend"] == side:
                counts["trendPassed"] += 1
                filtered.append(event)
    return baseline, filtered, counts


def compare(samples, start, end):
    study = evidence()
    if not study:
        raise ValueError("冻结规则版本校验失败。")
    if start < midnight(date.fromisoformat(study["asOf"])):
        raise ValueError("对照窗口须晚于策略冻结时间。")
    baseline, filtered, admitted = {}, {}, {}
    counts = dict(candidates=0, atrPassed=0, trendPassed=0)
    for symbol in SYMBOLS:
        sample = samples[symbol]
        if sample["symbol"] != symbol or sample["instId"] != symbol + "-USDT-SWAP":
            raise ValueError("样本合约不匹配。")
        if (sample["start"], sample["end"]) != (start - DAY, end):
            raise ValueError("样本起止与预热窗口不一致。")
        settlements = sorted(f["fundingTime"] for f in sample["funding"])
        if settlements != list(range(start - DAY, end, EIGHT_HOURS)):
            raise ValueError("样本缺少资金费结算时刻或存在重复。")
        minutes = validate_minutes(sample["bars"], start - DAY, end)
        bars = aggregate_five(minutes)
        chart = decision_chart(bars, (symbol, "okx", "perp", "5m"))
        admitted[symbol] = [s for s in chart["signals"] if start <= s["time"] < end]
        baseline[symbol], filtered[symbol], tally = cost_candidates(bars, study, start, end)
        for key, value in tally.items():
            counts[key] += value
    original = contract_portfolio(samples, baseline, start=start, end=end, initial=INITIAL)["metrics"]
    gated = contract_portfolio(samples, filtered, start=start, end=end, initial=INITIAL,
                               cooldown_ms=COOLDOWN)["metrics"]
    qualified = contract_portfolio(samples, admitted, start=start, end=end, initial=INITIAL)["metrics"]
    counts["skippedCooldown"] = gated["skippedCooldown"]
    counts["qualifiedSignals"] = sum(map(len, admitted.values()))
    counts["minutesPerSymbol"] = (end - start) // MINUTE
    counts["fundingPerSymbol"] = (end - start) // EIGHT_HOURS
    return dict(start=_utc_date(start), end=_utc_date(end), baseline=_metrics(original),
                filtered=_metrics(gated), qualified=_metrics(qualified), counts=counts)


def _utc_date(ms):
    return datetime.fromtimestamp(ms/1000, timezone.utc).date().isoformat()


def _rate(m):
    return f"{m['winRate']:.2f}%（{m['wins']}/{m['trades']}）" if m["trades"] else "—（无平仓）"


def render(result):
    lines = ["# 永续合约交易成本过滤对照", "",
             "OKX BTC 和 ETH 的 USDT 永续合约共用 700 USDT。每个时间窗口、每种策略独立重置一次本金，"
             "按 1 倍敞口、同时最多一仓复投。所有日期为 UTC。", "",
             "前次七天回放已用于发现频繁交易的成本问题。本次先固定过滤条件，再复算这七天和之前连续三周。"
             "两段都属于历史研究。交易台仍按各方向 90% 的独立验证门槛放行。", "",
             "## 固定规则", "",
             f"- 沿用冻结的 BTC 候选规则，并将同一规则应用于 ETH。要求信号前一根已收盘 5 分钟 K 线的 ATR14 与其收盘价之比达到 {MIN_ATR:.2%}。"
             f"门槛为往返费用和滑点 {ROUND_TRIP_COST:.2%} 的 1.5 倍。ATR 衡量历史波幅。",
             "- 截至信号收盘，最近完整 UTC 小时的 MA5 高于 MA20 且 MA20 上升才保留多单，"
             "MA5 低于 MA20 且 MA20 下降才保留空单。该币上次离场后 30 分钟内跳过其新开仓。",
             "- 使用相同的 5 分钟信号、1 分钟开平仓路径、止盈止损和最长 120 分钟持仓条件。"
             f"单边手续费假设为 {FEE:.2%}，不利滑点 {SLIPPAGE:.2%}，按当次采集的合约面值、数量步长和报价档距处理。"
             "资金费按已结算费率和结算分钟标记开盘价近似计算，未模拟盘口深度、部分成交或强制平仓。"
             " [OKX 交易数据](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-candlesticks-history)"
             " · [资金费结算](https://www.okx.com/help/perps-funding-fee-mechanism)"]
    for window in result["windows"]:
        last = date.fromisoformat(window["end"]) - timedelta(days=1)
        counts = window["counts"]
        q = window["qualified"]
        lines.extend(["", f"## {window['start']} 至 {last}", "",
                      f"每币检查 {counts['minutesPerSymbol']:,} 根连续分钟线和 {counts['fundingPerSymbol']} 个资金费结算时点。"
                      "另使用前一天预热指标。"
                      f"按 90% 门槛放行的信号共 {counts['qualifiedSignals']} 个，平仓 {q['trades']} 笔，期末权益 {q['equity']:.2f} USDT。"
                      "下表比较两种模拟候选账户。", "",
                      "| 入场规则 | 平仓 | 期末权益 | 净盈亏 | 手续费 | 滑点成本 | 资金费净收支 | 最大回撤 |",
                      "|---|---:|---:|---:|---:|---:|---:|---:|"])
        rules = (("baseline", "原候选"), ("filtered", "成本过滤"))
        for key, label in rules:
            m = window[key]
            lines.append(f"| {label} | {m['trades']} | {m['equity']:.2f} | {m['netPnl']:+.2f} | "
                         f"{m['fees']:.2f} | {m['slippage']:.2f} | {m['fundingCash']:+.4f} | {m['maxDrawdownPct']:.2f}% |")
        lines.extend(["", "金额单位为 USDT。净盈亏已扣手续费，滑点已计入成交价格。资金费为正表示净收取。", "",
                      "| 入场规则 | 多单胜率（净赢 / 平仓） | 多单净盈亏 | 空单胜率（净赢 / 平仓） | 空单净盈亏 |",
                      "|---|---:|---:|---:|---:|"])
        for key, label in rules:
            sides = window[key]["byDirection"]
            lines.append(f"| {label} | {_rate(sides['long'])} | {sides['long']['netPnl']:+.2f} | "
                         f"{_rate(sides['short'])} | {sides['short']['netPnl']:+.2f} |")
        lines.extend(["", f"两币合计 {counts['candidates']} 个候选，{counts['atrPassed']} 个达到波幅门槛，"
                      f"{counts['trendPassed']} 个同时通过小时趋势确认。空仓时另有 {counts['skippedCooldown']} 个候选因冷却期跳过。"
                      "持仓中和同一时点冲突的候选也会被跳过，因此信号数与成交笔数可不同。"])
        base, gated = window["baseline"], window["filtered"]
        if base["trades"] and gated["trades"]:
            lines.extend(["", f"过滤后手续费与滑点合计变化 {gated['fees'] + gated['slippage'] - base['fees'] - base['slippage']:+.2f} USDT。"
                          f"每笔平均净盈亏从 {base['netPnl']/base['trades']:+.2f} 变为 {gated['netPnl']/gated['trades']:+.2f} USDT。"])
    if all(w["filtered"]["netPnl"] < 0 for w in result["windows"]):
        lines.extend(["", "**结论**　两个窗口中，过滤策略扣除成本后仍然亏损。减少交易只能解释部分盈亏变化，"
                      "本次结果无法支持将过滤策略用于实盘。"])
    lines.extend(["", "在项目根目录复跑时会重新读取 OKX 的公开数据。", "", "```sh",
                  "python3 -m abupy_ui.crypto.cost_study", "```", ""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path, help="读取已有合约样本，文件名为 abu-swap-audit-YYYYMMDD-币种.json")
    parser.add_argument("--output-dir", type=Path, help="输出 cost-study.md 及 cost-study.json，省略时向终端输出报告")
    args = parser.parse_args()
    windows = []
    for first, stop in WINDOWS:
        start, end = midnight(first), midnight(stop)
        samples = {}
        for symbol in SYMBOLS:
            if args.cache_dir:
                path = args.cache_dir / f"abu-swap-audit-{stop:%Y%m%d}-{symbol}.json"
                samples[symbol] = json.loads(path.read_text(encoding="utf-8"))
            else:
                samples[symbol] = load_contract_sample(symbol, start - DAY, end)
        windows.append(compare(samples, start, end))
    result = dict(venue="okx", market="perp", symbols=SYMBOLS, interval="5m", initial=INITIAL,
                  minAtrRatio=MIN_ATR, cooldownMinutes=COOLDOWN//MINUTE, windows=windows)
    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        (args.output_dir / "cost-study.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)+"\n", encoding="utf-8")
        (args.output_dir / "cost-study.md").write_text(render(result), encoding="utf-8")
    else:
        print(render(result), end="")


if __name__ == "__main__":
    main()
