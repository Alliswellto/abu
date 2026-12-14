"""Chronological BTC perpetual strategy comparison on two non-overlapping 28-day periods."""
import argparse
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import mean

from .evaluate_week import MINUTE, aggregate_five, download_period, validate_minutes
from .strategy import FEE, INITIAL, SLIPPAGE, analyze

DAYS = 28
WARMUP = 360
PROFILES = {"baseline": "原三因子", "cost_breakout": "成本过滤突破", "pullback": "顺势回调"}


def bounds(end_date):
    end = int(datetime(end_date.year, end_date.month, end_date.day, tzinfo=timezone.utc).timestamp()) * 1000
    span = DAYS * 1440 * MINUTE
    return end - 2 * span, end - span, end


def period_results(minutes, start, end):
    first = start - WARMUP * MINUTE
    sample = [b for b in minutes if first <= b["t"] < end]
    sample = validate_minutes(sample, first, end)
    results = {}
    for interval, bars in [("1m", sample), ("5m", aggregate_five(sample))]:
        results[interval] = {}
        for profile in PROFILES:
            result = analyze(bars, interval, market="perp", strategy_profile=profile,
                             trade_after=start, now=end)
            metrics = result["metrics"]
            shorts = [tr for tr in result["trades"] if tr["direction"] == "short"]
            returns = [100 * tr["netPnl"] / (tr["entryPrice"] * tr["quantity"]) for tr in shorts]
            results[interval][profile] = dict(metrics, shortMean=mean(returns) if returns else None)
    return results


def qualifies(m):
    return m["byDirection"]["short"]["tradeCount"] >= 20 and m["pnl"] > 0 and m["shortMean"] > 0


def select_candidates(results):
    selected = {}
    for interval, group in results.items():
        eligible = [name for name in PROFILES if name != "baseline" and qualifies(group[name])]
        selected[interval] = max(eligible, key=lambda name: (group[name]["pnl"], -group[name]["maxDrawdownPct"]),
                                 default=None)
    return selected


def rate(side):
    n = side["tradeCount"]
    return f"{side['winRate']:.2f}%（{side['wins']}/{n}）" if n else "—（0/0）"


def make_report(end_date, minutes):
    start, split, end = bounds(end_date)
    training = period_results(minutes, start, split)
    selected = select_candidates(training)
    holdout = period_results(minutes, split, end)
    first_day = end_date - timedelta(days=2*DAYS)
    split_day = end_date - timedelta(days=DAYS)
    lines = ["# BTC 永续策略复核", "",
             f"在 {first_day} 至 {split_day - timedelta(days=1)} UTC 的 28 天比较候选，在 "
             f"{split_day} 至 {end_date - timedelta(days=1)} UTC 的后 28 天验证。"
             "两个阶段分别以 700 USDT 起步，窗前 360 根分钟线只预热因子，阶段之间不带入持仓。",
             "", "## 筛选方法", "",
             "两个周期分别比较。候选须在比较期同时取得正净收益、至少 20 笔已平空单，"
             "且平均每笔空单扣费收益率为正。满足条件时选总净收益较高的一组，平手时选回撤较小的一组。"
             "验证期使用冻结的规则，表内也列出全部对照组。两个阶段都达到这些条件才记为通过这次复核。",
             "", "固定出场、仓位和交易成本后，测试以下入场规则。", "",
             "- **原三因子**要求 20 根高低通道突破、MA5 和 MA20 方向确认、量能确认。",
             "- **成本过滤突破**要求原三因子成立，另须满足过去 20 根的高低价差达到前收的 0.90%，"
             "收盘和 MA60 斜率也须支持突破方向。0.90% 是假定往返成本的三倍，通道宽度只度量已发生的波动。",
             "- **顺势回调**在同一成本门槛下等 MA20 和 MA60 显示同向趋势，"
             "并要求价格回调后重新穿过 MA5 且成交量确认。做空用镜像条件。",
             "", "两种新规则借用 ABU 的双均线和长短趋势思路，对分钟数据使用固定周期。"
             "[ABU 双均线](../../../abupy/FactorBuyBu/ABuFactorBuyDM.py) · "
             "[ABU 长短趋势](../../../abupy/FactorBuyBu/ABuFactorBuyTrend.py)"]
    for title, rows in [("比较期", training), ("独立验证期", holdout)]:
        lines.extend(["", f"## {title}", "",
                      "| 周期 | 策略 | 期末权益 / USDT | 净收益 / USDT | 最大回撤 | 手续费 / USDT | 多单胜率（胜/平仓） | 空单胜率（胜/平仓） | 每笔空单平均净收益率 |",
                      "|---|---|---:|---:|---:|---:|---:|---:|---:|"])
        for interval, group in rows.items():
            for profile, m in group.items():
                side = m["byDirection"]
                avg = f"{m['shortMean']:+.3f}%" if m["shortMean"] is not None else "—"
                lines.append(f"| {interval} | {PROFILES[profile]} | {m['equity']:.2f} | {m['pnl']:+.2f} | "
                             f"{m['maxDrawdownPct']:.2f}% | {m['fees']:.2f} | {rate(side['long'])} | "
                             f"{rate(side['short'])} | {avg} |")
    lines.extend(["", "## 复核结论", ""])
    for interval, candidate in selected.items():
        if candidate:
            passed = qualifies(holdout[interval][candidate])
            verdict = "达到本次验证门槛" if passed else "未达到本次验证门槛"
            lines.append(f"- {interval} 比较期选中{PROFILES[candidate]}，{verdict}。")
        else:
            lines.append(f"- {interval} 比较期无候选同时满足三项条件。")
    lines.extend(["", "## 数据和计算口径", "",
                  f"两个阶段共 {2*DAYS*1440:,} 根 OKX BTC-USDT-SWAP 已收盘分钟线。"
                  "5 分钟线由同一批分钟线按 UTC 聚合，并在回放前校验缺口、重复与收盘状态。"
                  "信号使用当时已收盘的数据，在下一根连续 K 线开盘价计入滑点后成交。"
                  "持仓通过 2 ATR 止损或 10 根反向通道离场。[OKX 历史 K 线](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-candlesticks-history)",
                  "", f"全仓 1 倍，每次成交收 {FEE:.2%} 手续费和 {SLIPPAGE:.2%} 不利滑点。"
                  "期末权益按最后收盘价给持仓估值；胜率与空单平均收益只用已平仓交易，"
                  "每笔空单净收益率用该笔扣费净盈亏除以入场名义金额。资金费与盘口深度未计。"
                  "胜率描述这段历史中的交易结果，尚需之后的新行情验证。",
                  "", "复跑命令", "", "```sh",
                  f"python3 -m abupy_ui.crypto.validate_strategies --end {end_date}", "```", ""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="两段各 28 天的固定规则对比")
    parser.add_argument("--end", type=date.fromisoformat, required=True, help="不含该日的 UTC 日期")
    parser.add_argument("--minutes", type=Path, help="复用同格式的本地已收盘分钟线")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.end > datetime.now(timezone.utc).date():
        parser.error("截止日期不能超过今天的 UTC 零点。")
    start, _, end = bounds(args.end)
    minutes = (json.loads(args.minutes.read_text()) if args.minutes
               else download_period(start - WARMUP * MINUTE, end))
    report = make_report(args.end, minutes)
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
