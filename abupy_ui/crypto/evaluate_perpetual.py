"""Replay the frozen 5m candidate on two linear OKX swaps with one shared paper balance."""
import argparse
import json
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from .contract_data import EIGHT_HOURS, load_contract_sample
from .contract_replay import contract_portfolio
from .dual_gate import DIRECTIONS, accepts, decision_chart, evidence
from .dual_strategy import signal_candidates
from .evaluate_week import MINUTE, aggregate_five, validate_minutes
from .strategy import FEE, SLIPPAGE

SYMBOLS = ("BTC", "ETH")
DAY = 1440 * MINUTE
SIDE = {"long": "多", "short": "空"}


def midnight(day):
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()) * 1000


def audit(samples, start, end):
    study = evidence()
    if study is None:
        raise ValueError("冻结策略的版本与资格证据不匹配，无法复核。")
    if start < midnight(date.fromisoformat(study["asOf"])):
        raise ValueError("复核窗口须在策略冻结日期之后。")
    admitted, diagnostics = {}, {}
    for symbol in SYMBOLS:
        sample = samples[symbol]
        if sample["instId"] != symbol + "-USDT-SWAP" or sample["symbol"] != symbol:
            raise ValueError("输入行情的合约与复核标的不一致。")
        if (sample["start"], sample["end"]) != (start-DAY, end):
            raise ValueError("样本起止与预热窗口不一致。")
        stamps = [f["fundingTime"] for f in sample["funding"]]
        first = (start-DAY + EIGHT_HOURS-1)//EIGHT_HOURS * EIGHT_HOURS
        if sorted(stamps) != list(range(first, end, EIGHT_HOURS)):
            raise ValueError("资金结算时点不完整、重复或与本次核实的八小时安排不符。")
        minutes = validate_minutes(sample["bars"], start - DAY, end)
        candles = aggregate_five(minutes)
        candidates = signal_candidates(candles)
        diagnostics[symbol] = [c for c in candidates if start <= c["time"] < end
                               and accepts(c, study["directions"][c["direction"]]["policy"])]
        admitted[symbol] = decision_chart(candles, (symbol,"okx","perp","5m"))["signals"]
    research = contract_portfolio(samples, diagnostics, start=start, end=end)
    qualified = contract_portfolio(samples, admitted, start=start, end=end)
    return research, qualified


def render(day, samples, research, qualified):
    stop = midnight(day)
    start = stop - 7 * DAY
    first = day - timedelta(days=7)
    q = qualified["metrics"]
    m = research["metrics"]
    trades = research["trades"]
    lines = [
        f"# BTC 和 ETH 永续合约成交复核 · {first} 至 {day - timedelta(days=1)} UTC", "",
        "在 OKX 的 BTC-USDT-SWAP、ETH-USDT-SWAP 上重放 5 分钟收盘信号，按 1 分钟行情处理模拟成交。"
        "两个合约共用一笔 700 USDT，名义仓位 1 倍，最多同时持有一仓。", "",
        f"**按 90% 放行规则**，开多和开空独立检查。该窗口放行账户已平仓 {q['trades']} 笔，"
        f"期末权益 {q['equity']:.2f} USDT。", "",
        "**候选成交测试**使用冻结的 BTC 多空入场筛选器，同一套参数也应用到 ETH。"
        "为检验张数、资金费和执行成本，下面统计假定候选均可成交时的结果。"
        "这段历史包含之前已用于复盘的 BTC 行情，未用于本次调参；本次短窗测试不授予 ETH 或 BTC 新的信号资格。", "",
        "| 已平仓 | 期末权益 / U | 价差盈亏（含滑点） / U | 手续费 / U | 净资金费收支 / U | 净盈亏 / U | 最大回撤 |",
        "|---:|---:|---:|---:|---:|---:|---:|",
        f"| {m['trades']} | {m['equity']:.2f} | {m['pricePnl']:+.2f} | {m['fees']:.2f} | "
        f"{m['fundingCash']:+.4f} | {m['netPnl']:+.2f} | {m['maxDrawdownPct']:.2f}% |", "",
        "净资金费为正表示收取，为负表示支付；各行属于同一个账户。", "",
        "| 合约 | 方向 | 净盈利 / 平仓 | 扣费及资金费后胜率 | 净资金费 / U | 净盈亏 / U |",
        "|---|---|---:|---:|---:|---:|"]
    held_settlements = sum(len(t["fundingEvents"]) for t in trades)
    grouped = defaultdict(list)
    for t in trades:
        grouped[t["symbol"],t["direction"]].append(t)
    for symbol in SYMBOLS:
        for side in DIRECTIONS:
            group = grouped[symbol,side]
            wins = sum(t["netPnl"] > 0 for t in group)
            rate = f"{100*wins/len(group):.2f}%" if group else "—"
            lines.append(f"| {symbol} | {SIDE[side]} | {wins} / {len(group)} | {rate} | "
                         f"{sum(t['fundingCash'] for t in group):+.4f} | {sum(t['netPnl'] for t in group):+.2f} |")
    lines.extend(["", f"共跨过 {held_settlements} 次持仓资金费结算。多头、空头结果分别按每笔净盈亏计数。", "",
                  "## 合约与结算口径", "",
                  "| 合约 | 每张面值 | 合约乘数 | 最小委托 / 张 | 张数步长 | 报价档距 / USDT | 窗口内结算次数 |",
                  "|---|---:|---:|---:|---:|---:|---:|"])
    for symbol in SYMBOLS:
        sample = samples[symbol]
        spec = sample["instrument"]
        count = sum(start <= f["fundingTime"] < stop for f in sample["funding"])
        lines.append(f"| {spec['instId']} | {spec['ctVal']} {spec['ctValCcy']} | {spec['ctMult']} | "
                     f"{spec['minSz']} | {spec['lotSz']} | {spec['tickSz']} | {count} |")
    lines.extend(["", f"- 使用采集时 OKX 公布的合约规格。名义本金和入场费受可用余额约束，按张数步长向下取整。"
                  f"测试手续费为每边 {FEE:.2%}，每边 {SLIPPAGE:.2%} 不利滑点后再向不利方向对齐报价档距。"
                  "这是假定费率，实际账户费率因等级而异。[OKX 合约规格](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-instruments)",
                  "- 资金费仅对跨结算时点持仓收付，使用已结算的费率，按所持币数与结算分钟的标记价格开盘值计价。"
                  "该标记分钟开盘价是对精确结算标记价的近似。[历史资金费率](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-funding-rate-history) · "
                  "[历史标记价格 K 线](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-mark-price-candlesticks-history)",
                  "- 同分钟发生两个候选时优先评分高的一方，同分时 BTC 优先。下一分钟开盘成交；止损、止盈、"
                  "120 分钟出场期限沿用冻结策略。分钟内双触先止损。盘口排队、部分成交和逐档强平未模拟。",
                  "", "## 逐笔成交", "", "UTC 时间，资金费与净盈亏单位为 USDT。", "",
                  "| 合约 | 方向 | 入场 UTC | 离场 UTC | 张数 | 成交入场价 | 成交出场价 | 手续费 | 净资金费 | 净盈亏 |",
                  "|---|---|---|---|---:|---:|---:|---:|---:|---:|"])
    def stamp(ms):
        return datetime.fromtimestamp(ms/1000, timezone.utc).strftime("%m-%d %H:%M")
    for t in trades:
        spec = samples[t["symbol"]]["instrument"]
        size_places = max(0, -Decimal(spec["lotSz"]).normalize().as_tuple().exponent)
        price_places = max(0, -Decimal(spec["tickSz"]).normalize().as_tuple().exponent)
        lines.append(f"| {t['symbol']} | {SIDE[t['direction']]} | {stamp(t['entryTime'])} | {stamp(t['exitTime'])} | "
                     f"{t['contracts']:.{size_places}f} | {t['entryPrice']:.{price_places}f} | {t['exitPrice']:.{price_places}f} | {t['fees']:.4f} | "
                     f"{t['fundingCash']:+.4f} | {t['netPnl']:+.4f} |")
    lines.extend(["", "复跑命令", "", "```sh", f"python3 -m abupy_ui.crypto.evaluate_perpetual --end {day}", "```", ""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="BTC/ETH 永续共用 700 USDT 合约回放")
    parser.add_argument("--end", type=date.fromisoformat, required=True, help="UTC 结束日期，不含该日")
    parser.add_argument("--cache-dir", type=Path, help="使用已抓取的同日期 OKX 样本")
    parser.add_argument("--output", type=Path, help="Markdown 报告路径")
    args = parser.parse_args()
    if args.end > datetime.now(timezone.utc).date():
        parser.error("结束日期必须是已到达的 UTC 零点。")
    end = midnight(args.end)
    start = end-7*DAY
    samples = {}
    for symbol in SYMBOLS:
        if args.cache_dir:
            path = args.cache_dir / f"abu-swap-audit-{args.end:%Y%m%d}-{symbol}.json"
            samples[symbol] = json.loads(path.read_text(encoding="utf-8"))
        else:
            samples[symbol] = load_contract_sample(symbol, start-DAY, end)
    report = render(args.end, samples, *audit(samples, start, end))
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
