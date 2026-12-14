"""Replay the same fixed OKX BTC perpetual rules on a complete seven-day UTC sample."""
import argparse
import hashlib
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from statistics import median

from .candles import OKX, _bar, _okx_rows, public_get
from .strategy import FEE, INITIAL, SLIPPAGE, analyze


MINUTE = 60000
WEEK = 7 * 24 * 60
WARMUP = 240
PAGE = 300


def window(end_date):
    end = int(datetime(end_date.year, end_date.month, end_date.day, tzinfo=timezone.utc).timestamp()) * 1000
    start = end - WEEK * MINUTE
    return start - WARMUP * MINUTE, start, end


def _page(cursor):
    for attempt in range(3):
        try:
            packet, as_of = public_get(OKX + "/history-candles", {
                "instId": "BTC-USDT-SWAP", "bar": "1m", "after": cursor, "limit": PAGE,
            })
            return _okx_rows(packet), as_of
        except (OSError, HTTPException, ValueError):
            if attempt == 2:
                raise
            time.sleep(1 + attempt)


def _batch(bounds):
    low, high = bounds
    cursor = high
    bars = []
    while cursor > low:
        rows, as_of = _page(cursor)
        if not rows:
            raise ValueError("OKX 未提供该日期的完整分钟线。")
        oldest = min(int(row[0]) for row in rows)
        if oldest >= cursor:
            raise ValueError("OKX 历史分页时间未向前推进。")
        for row in rows:
            t = int(row[0])
            if low <= t < high:
                bars.append(_bar(t, t + MINUTE, *row[1:6], closed=row[8] == "1" and t + MINUTE <= as_of))
        cursor = oldest
        time.sleep(0.35)  # Three workers stay below OKX's 20 requests per 2 seconds.
    return bars


def download_period(low_ms, end_ms):
    """Fetch and validate consecutive closed one-minute bars in [low_ms, end_ms)."""
    if (type(low_ms) is not int or type(end_ms) is not int or not 0 < low_ms < end_ms
            or low_ms % MINUTE or end_ms % MINUTE or end_ms > time.time() * 1000):
        raise ValueError("起止时间须为已到达的 UTC 整分钟，且结束时间须晚于起始时间。")
    batches = [(max(low_ms, top - PAGE * MINUTE), top)
               for top in range(end_ms, low_ms, -PAGE * MINUTE)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        bars = [bar for chunk in pool.map(_batch, batches) for bar in chunk]
    return validate_minutes(bars, low_ms, end_ms)


def download(end_date):
    low, _, end = window(end_date)
    return download_period(low, end)


def validate_minutes(bars, start, end):
    ordered = sorted(bars, key=lambda bar: bar["t"])
    if len(ordered) != (end-start)//MINUTE:
        raise ValueError("输入分钟线的根数与 UTC 评测窗口不符。")
    for expected, bar in zip(range(start, end, MINUTE), ordered):
        if bar["t"] != expected or bar["end"] != expected + MINUTE or bar["closed"] is not True:
            raise ValueError("分钟线有缺口、重复时间、错误边界或未收盘数据。")
    return ordered


def aggregate_five(minutes):
    if len(minutes) % 5 or not minutes or minutes[0]["t"] % (5 * MINUTE):
        raise ValueError("输入未对齐完整的 UTC 五分钟窗口。")
    result = []
    for i in range(0, len(minutes), 5):
        group = minutes[i:i+5]
        result.append(_bar(group[0]["t"], group[-1]["end"], group[0]["o"], max(b["h"] for b in group),
                           min(b["l"] for b in group), group[-1]["c"], math.fsum(b["v"] for b in group), True))
    return result


def _win_rate(row):
    count, wins = row["tradeCount"], row["wins"]
    rate = f"{100*wins/count:.2f}%" if count else "—"
    return f"{rate}（{wins}/{count}）"


def short_attribution(trades):
    shorts = [tr for tr in trades if tr["direction"] == "short"]
    favorable = eaten = 0
    for tr in shorts:
        # The same completed trade before applying our adverse fill slippage.
        entry = tr["entryPrice"] / (1 - SLIPPAGE)
        exit_price = tr["exitPrice"] / (1 + SLIPPAGE)
        if entry - exit_price > entry * 1e-12:
            favorable += 1
            eaten += int(tr["netPnl"] <= 0)
    holding = median((tr["exitTime"] - tr["entryTime"]) / MINUTE for tr in shorts) if shorts else None
    return len(shorts), favorable, eaten, holding


def summarize(end_date, minutes):
    low, start, end = window(end_date)
    minutes = validate_minutes(minutes, low, end)
    results = []
    attribution = {}
    for interval, bars in [("1m", minutes), ("5m", aggregate_five(minutes))]:
        for label, confirm in [("三因子", True), ("仅突破", False)]:
            replay = analyze(bars, interval, market="perp", currency="USDT", mode="replay", now=end,
                             trade_after=start, confirm_factors=confirm)
            results.append((interval, label, replay["metrics"]))
            if confirm:
                attribution[interval] = short_attribution(replay["trades"])

    start_date = end_date - timedelta(days=7)
    profitable = sum(metrics["pnl"] > 0 for _, _, metrics in results)
    edge_1m = results[0][2]["equity"] - results[1][2]["equity"]
    edge_5m = results[2][2]["equity"] - results[3][2]["equity"]
    lines = [
        f"# OKX BTC-USDT 永续合约七日历史回放 · {start_date} 至 {end_date - timedelta(days=1)}",
        "",
        f"评测从 {start_date} 00:00 UTC 开始，到 {end_date} 00:00 UTC 截止。每组模拟账户以 {INITIAL:g} USDT 起步，"
        "使用全部可用保证金按 1 倍名义敞口开仓，同一时刻只持有一个方向。",
        "",
        f"四组回放中有 {profitable} 组取得正净收益。三因子相对仅突破的期末权益差额为 "
        f"1m {edge_1m:+.2f} USDT、5m {edge_5m:+.2f} USDT。",
        "",
        "## 期末权益与成本", "",
        "金额单位为 USDT。手续费已从账户扣除，滑点已体现在成交价中。", "",
        "| 周期 | 入场规则 | 期末权益 | 净收益 | 收益率 | 最大回撤 | 手续费 | 滑点成本 |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for interval, label, m in results:
        lines.append(f"| {interval} | {label} | {m['equity']:.2f} | {m['pnl']:+.2f} | "
                     f"{100*m['pnl']/INITIAL:+.2f}% | {m['maxDrawdownPct']:.2f}% | "
                     f"{m['fees']:.2f} | {m['slippage']:.2f} |")
    lines.extend(["", "## 已平仓交易", "",
                  "括号内为净盈利笔数与平仓笔数。期末持仓按最后一根 K 线收盘价估值，仅计入权益。",
                  "", "| 周期 | 入场规则 | 平仓笔数 | 总胜率 | 多单胜率 | 空单胜率 | 期末仓位 |",
                  "|---|---|---:|---:|---:|---:|---|"])
    for interval, label, m in results:
        pos = m["position"]
        side = {"long":"持有多单", "short":"持有空单"}[pos["direction"]] if pos else "无持仓"
        lines.append(f"| {interval} | {label} | {m['tradeCount']} | {_win_rate(m)} | "
                     f"{_win_rate(m['byDirection']['long'])} | {_win_rate(m['byDirection']['short'])} | {side} |")
    lines.extend(["", "## 原三因子空单复盘", "",
                  "对每笔已平空单还原入场和出场的滑点前参考价格。方向正确指持仓期间参考价格严格下跌，"
                  "持仓时间按模拟开平仓时间计算。", "",
                  "| 周期 | 已平空单 | 方向正确 | 走对但扣费未盈利 | 持仓中位数 |",
                  "|---|---:|---:|---:|---:|"])
    for interval, (n, favorable, eaten, holding) in attribution.items():
        duration = f"{holding:g} 分钟" if holding is not None else "—"
        lines.append(f"| {interval} | {n} | {favorable} | {eaten} | {duration} |")
    canonical = json.dumps(minutes, separators=(",", ":"), allow_nan=False).encode()
    digest = hashlib.sha256(canonical).hexdigest()
    lines.extend(["", "## 数据与成交假设", "",
                  f"- 使用 {WEEK:,} 根已收盘的 1 分钟 K 线，另取窗口前 {WARMUP} 根预热。逐分钟校验时间和收盘状态。"
                  "5 分钟数据按 UTC 从同一份 1 分钟数据聚合，成交量按合约张数求和。"
                  " [OKX 历史 K 线接口](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-candlesticks-history)",
                  "- 两组均以收盘价突破前 20 根最高价或跌破最低价作为入场条件。三因子做多还要求 MA5 高于 MA20 且 MA20 上升，"
                  "做空要求 MA5 低于 MA20 且 MA20 下降。两个方向的成交量均须大于零并达到前 20 根中位数。两组沿用同一套 10 根通道和 2 ATR 收盘止损离场规则。",
                  f"- 信号收盘后在下一根开盘价模拟成交，每次成交收取 {100*FEE:g}% 手续费，并向不利方向计入 "
                  f"{100*SLIPPAGE:g}% 滑点。资金费率、盘口深度、撮合等待和合约张数取整未计入。",
                  "- 1m 和 5m 分别按各自的 K 线收盘信号回放。同样的 20 根对应 20 分钟和 100 分钟。"
                  "回撤按策略引擎记录的成交及收盘估值计算，逐笔成交路径和分钟内波动无法从这些数据还原。",
                  "", f"输入数据 SHA-256 为 `{digest}`。", "",
                  "在项目根目录复跑本次评测。", "",
                  "```sh", f"python3 -m abupy_ui.crypto.evaluate_week --end {end_date}", "```", ""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="OKX BTC-USDT 永续固定规则七日历史回放")
    parser.add_argument("--end", type=date.fromisoformat, required=True, help="UTC 截止日期（不含），YYYY-MM-DD")
    parser.add_argument("--output", type=Path, help="Markdown 文件位置，省略时输出到终端")
    args = parser.parse_args()
    if args.end > datetime.now(timezone.utc).date():
        parser.error("截止日期必须是已经到达的 UTC 零点。")
    report = summarize(args.end, download(args.end))
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
