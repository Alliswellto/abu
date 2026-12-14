"""Predefined hourly breakout experiment on closed OKX candles. No account access."""
import argparse
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from statistics import fmean, median

from .contract_data import EIGHT_HOURS, load_contract_sample
from .contract_replay import contract_portfolio
from .cost_study import COOLDOWN, HOUR, WINDOWS, cost_candidates
from .dual_gate import evidence, summarize
from .dual_strategy import FIVE, MINUTE
from .entry_audit import analyze_entries, analyze_exits
from .evaluate_perpetual import DAY, SYMBOLS, midnight
from .evaluate_week import aggregate_five, validate_minutes
from .strategy import INITIAL, _checked

REVIEW = (date(2026, 10, 12), date(2026, 11, 16))
RISK_PCT = .75
PLAN = Path(__file__).with_name("reports") / "swing-plan.md"
PLAN_HASH = "43a7bb50ac372a622dce93837aec73400b0d3ccbef5d1e84d3071da497ebff17"
# Entry, exit, risk sizing. Each row is reported, including underperforming controls.
VARIANTS = (
    ("base", "上轮过滤", False, False, None),
    ("entry", "只换入场", True, False, None),
    ("exit", "只换退出", False, True, None),
    ("both", "入场和退出", True, True, None),
    ("sized", "再限单笔风险", True, True, RISK_PCT),
)
PRIMARY = "sized"


def validate_sample(sample, symbol, start, end):
    first = sample["start"]
    if (sample["symbol"] != symbol or sample["instId"] != symbol + "-USDT-SWAP"
            or sample.get("source") != "OKX" or sample["end"] != end
            or first > start - DAY or first % DAY or start % DAY or end % DAY):
        raise ValueError("样本标的、来源、时间或预热期不匹配。")
    if sorted(f["fundingTime"] for f in sample["funding"]) != list(range(first, end, EIGHT_HOURS)):
        raise ValueError("资金费结算缺失或重复。")
    return aggregate_five(validate_minutes(sample["bars"], first, end))


def _hours(rows):
    """Aggregate validated 5m bars. Never turn a partial hour into a trigger."""
    if not rows:
        return []
    if rows[0]["t"] % HOUR:
        raise ValueError("小时输入须从 UTC 整点起算。")
    for i, b in enumerate(rows):
        if (b.get("closed") is not True or b["t"] != rows[0]["t"] + i*FIVE or b["end"] != b["t"] + FIVE):
            raise ValueError("小时信号需要完整连续的已收盘 5 分钟线。")
        _checked(b, FIVE)
    result = []
    for stop in range(12, len(rows)+1, 12):
        group = rows[stop-12:stop]
        result.append(dict(end=group[-1]["end"], c=group[-1]["c"], v=sum(b["v"] for b in group),
                           h=max(b["h"] for b in group), l=min(b["l"] for b in group)))
    return result


def _atr(rows):
    return fmean(max(b["h"], a["c"]) - min(b["l"], a["c"]) for a, b in zip(rows, rows[1:]))


def attach_hourly_atr(rows, entries):
    hours = _hours(rows)
    available = {hours[i]["end"]: _atr(hours[i-14:i+1]) for i in range(14, len(hours))}
    # Strictly before the signal: an entry at 11:00 uses volatility through 10:00.
    result = []
    for event in entries:
        cutoff = (event["time"] - 1) // HOUR * HOUR
        if cutoff not in available:
            raise ValueError("缺少信号之前的小时波幅。")
        result.append(dict(event, hourAtr=available[cutoff]))
    return result


def hourly_signals(rows):
    hours = _hours(rows)
    result = []
    for i in range(20, len(hours)):
        history, current = hours[i-20:i], hours[i]
        close = current["c"]
        upper, lower = max(h["h"] for h in history), min(h["l"] for h in history)
        prior_ma = fmean(h["c"] for h in history)
        ma = fmean(h["c"] for h in hours[i-19:i+1])
        if close > upper and ma > prior_ma:
            side, boundary = "long", upper
        elif close < lower and ma < prior_ma:
            side, boundary = "short", lower
        else:
            continue
        typical = median(h["v"] for h in history)
        if current["v"] < typical or current["v"] <= 0:
            continue
        end = current["end"]
        stop = (i+1) * 12
        atr = _atr(rows[stop-15:stop])
        hour_atr = _atr(hours[i-15:i])
        if min(atr, hour_atr) <= 0:
            continue
        condition = "突破前 20 小时高点" if side == "long" else "跌破前 20 小时低点"
        reasons = [f"小时收盘 {close:.8g}，{condition} {boundary:.8g}",
                   f"小时 MA20 从 {prior_ma:.8g} 变至 {ma:.8g}",
                   f"本小时成交 {current['v']:.8g} 张，前 20 小时中位数 {typical:.8g} 张",
                   f"触发前小时 ATR14 为 {hour_atr:.8g}"]
        result.append(dict(t=end-FIVE, time=end, direction=side, score=3, price=close,
                           atr=atr, hourAtr=hour_atr, reasons=reasons))
    return result


def fingerprint(sample):
    inputs = {k: sample[k] for k in ("instrument", "bars", "funding")}
    normalized = json.dumps(inputs, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(normalized.encode()).hexdigest()


def risk_audit(fills, risk_pct):
    """Compare the uncapped realized loss, including funding, with the budget at entry."""
    equity = Decimal(str(INITIAL))
    fraction = Decimal(str(risk_pct)) / 100
    worst = Decimal(0)
    for fill in fills:
        budget = equity * fraction
        net = Decimal(str(fill["netPnl"]))
        loss = max(Decimal(0), -net)
        loss_pct = loss * 100 / equity
        fill.update(budget=float(budget), actualLossPct=float(loss_pct), overBudget=loss > budget)
        worst = max(worst, loss_pct)
        equity += net
    return dict(breaches=sum(t["overBudget"] for t in fills), maxLossPct=float(worst))


def _replay(samples, entries, start, end, swing, risk_pct):
    orders = {symbol: [dict(event, atr=event["hourAtr"]) if swing else event for event in events]
              for symbol, events in entries.items()}
    result = contract_portfolio(samples, orders, start=start, end=end, initial=INITIAL,
                                cooldown_ms=COOLDOWN, swing=swing, risk_pct=risk_pct)
    return summarize_replay(result, entries, start, end, risk_pct)


def summarize_replay(result, entries, start, end, risk_pct=None):
    m, trades = result["metrics"], result["trades"]
    row = {k: m[k] for k in ("trades", "wins", "winRate", "netPnl", "maxDrawdownPct",
                             "fees", "slippage", "fundingCash", "equity", "skippedMinSize")}
    row["byDirection"] = {}
    for side, stats in m["byDirection"].items():
        summary = summarize(stats)
        row["byDirection"][side] = {k: summary[k] for k in ("trades", "wins", "winRate", "lower95", "netPnl")}
    row["perTrade"] = m["netPnl"]/len(trades) if trades else None
    row["exits"] = analyze_exits(trades)
    balance = INITIAL
    curve = [[start, balance]]
    for trade in trades:
        balance += trade["netPnl"]
        curve.append([trade["exitTime"], round(balance, 6)])
    if curve[-1][0] < end:
        curve.append([end, round(balance, 6)])
    row["closedCurve"] = curve
    if risk_pct is not None:
        signals = {(coin, e["time"]): e for coin, events in entries.items() for e in events}
        keys = ("symbol", "direction", "entryTime", "exitTime", "entryPrice", "exitPrice",
                "contracts", "exitReason", "stopPrice", "targetPrice", "plannedRisk", "fees",
                "slippage", "fundingCash", "netPnl")
        row["fills"] = [dict({k: t[k] for k in keys}, reasons=signals[t["symbol"], t["entryTime"]]["reasons"])
                        for t in trades]
        row["risk"] = risk_audit(row["fills"], risk_pct)
    return row


def evaluate(samples, start, end):
    study = evidence()
    if not study or start < midnight(date.fromisoformat(study["asOf"])):
        raise ValueError("原过滤策略版本或研究日期不匹配。")
    filtered, breakout = {}, {}
    for coin, sample in samples.items():
        bars = validate_sample(sample, coin, start, end)
        _, signals, _ = cost_candidates(bars, study, start, end)
        filtered[coin] = attach_hourly_atr(bars, signals)
        breakout[coin] = [s for s in hourly_signals(bars) if start <= s["time"] < end]
    variants = {}
    for key, label, hourly, swing, risk_pct in VARIANTS:
        entries = breakout if hourly else filtered
        row = _replay(samples, entries, start, end, swing, risk_pct)
        variants[key] = dict(row, label=label)
    horizons = {key: analyze_entries(samples, entries, start, end)
                for key, entries in (("base", filtered), ("hourly", breakout))}
    return dict(start=start, end=end, symbols=list(samples), variants=variants, horizons=horizons,
                fingerprints={coin: fingerprint(sample) for coin, sample in samples.items()})


def load_samples(cache_dir, period, *, cache_prefix=None):
    first, stop = period
    start, end = midnight(first), midnight(stop)
    warm = 1 if period in WINDOWS else 2
    prefix = cache_prefix or {WINDOWS[0]: "swap-audit", WINDOWS[1]: "cost-study", REVIEW: "swing"}.get(period, "swing")
    samples = {}
    for symbol in SYMBOLS:
        if cache_dir:
            path = cache_dir / f"abu-{prefix}-{stop:%Y%m%d}-{symbol}.json"
            sample = json.loads(path.read_text(encoding="utf-8"))
        else:
            sample = load_contract_sample(symbol, start-warm*DAY, end)
        if sample["start"] != start-warm*DAY:
            raise ValueError("预热时间与实验方案不一致。")
        samples[symbol] = sample
    return samples, start, end


def run(cache_dir=None, extra=None):
    if hashlib.sha256(PLAN.read_bytes()).hexdigest() != PLAN_HASH:
        raise ValueError("实验方案版本已变更，请核对后另立研究。")
    results = []
    if extra and (extra[0] <= WINDOWS[0][1] or extra[1] <= extra[0] or
                  extra[1] > datetime.now(timezone.utc).date()):
        raise ValueError("新增检验需使用 2026-12-15 起完整结束的 UTC 自然日。")
    periods = [extra] if extra else [*WINDOWS, REVIEW]
    for period in periods:
        samples, start, end = load_samples(cache_dir, period)
        results.append(evaluate(samples, start, end))
        if period == REVIEW:
            results.append(evaluate({"ETH": samples["ETH"]}, start, end))
    return dict(venue="okx", market="perp", initial=INITIAL, riskPct=RISK_PCT, primary=PRIMARY,
                planHash=PLAN_HASH, windows=results)


EXIT_LABELS = {"stop": "止损", "stop_gap": "跳空止损", "target": "止盈", "target_gap": "跳空止盈",
               "window_end": "区间结束", "timeout": "到时"}


def _day(timestamp):
    return datetime.fromtimestamp(timestamp / 1000, timezone.utc).date()


def _fmt(n):
    return f"{n:+.2f}" if n is not None else "—"


def render(report):
    context = ("本次只检验方案确定之后的新日期，每笔按相同规则和成本假设回放。"
               if len(report["windows"]) == 1 else
               "12 月 7–13 日与 11 月 16 日–12 月 6 日是原有样本。10 月 12 日–11 月 15 日为更早时段的复核，"
               "其中 BTC 曾用于其他研究，ETH 另做单币复核。11 月 15 日也是上一轮的预热日。"
               "单币复核和双币组合共享 ETH 行情，不能把两者相加。")
    lines = [
        "# 小时突破、退出与风险预算的合约复核", "",
        "先固定[实验方案](swing-plan.md)，主检验组为最后一组，其他四组用于拆解影响。"
        "每组独立从 700 USDT 开始，最多持有一仓，按实际合约张数约束回放。"
        "日期为 UTC，金额单位为 USDT。此研究不会向前向账本或真实账户发送信号。", "",
        context, "",
        "每边手续费假设 0.10%，每边不利滑点 0.05%，加上不利方向的报价取整。"
        "资金费使用历史已结算费率与对应分钟的标记开盘价估算，规格取自采集时的快照。"
        "未模拟订单延迟、盘口冲击、部分成交或强平。最大回撤按分钟收盘和成交等估值点计算。"
        "计划风险包含手续费、滑点和报价取整，实际损失仍可能因资金费和跳空扩大。"
        " [OKX 历史行情](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-candlesticks-history)"
        " · [资金费机制](https://www.okx.com/help/perps-funding-fee-mechanism)", "",
        "基准沿用上轮成本过滤。换入场组改用小时通道突破、均线与量能。换退出组采用小时波幅、"
        "两倍止盈距离及 12 小时上限。最后一组把正常止损的计划损失控制在当时权益的 0.75% 以内。"
        "收盘突破前 20 小时通道时已隐含 MA20 同向变化，因此不把均线斜率重复计为独立证据。"
    ]
    for w in report["windows"]:
        name = " + ".join(w["symbols"])
        lines.extend(["", f"## {name} · {_day(w['start'])} 至 {_day(w['end']) - timedelta(days=1)}", "",
                      "| 规则 | 平仓 | 扣费净盈亏 | 每笔净盈亏 | 期末权益 | 手续费与滑点 | 资金费收支 | 最大回撤 |",
                      "|---|---:|---:|---:|---:|---:|---:|---:|"])
        for m in w["variants"].values():
            lines.append(f"| {m['label']} | {m['trades']} | {m['netPnl']:+.2f} | {_fmt(m['perTrade'])} | "
                         f"{m['equity']:.2f} | {m['fees'] + m['slippage']:.2f} | {m['fundingCash']:+.4f} | "
                         f"{m['maxDrawdownPct']:.2f}% |")
        primary = w["variants"][report["primary"]]
        lines.extend(["", "### 主检验组", "", "| 方向 | 净赢 / 平仓 | 扣费胜率 | 95% 单侧下限 | 净盈亏 |",
                      "|---|---:|---:|---:|---:|"])
        for side, label in (("long","多"), ("short","空")):
            m = primary["byDirection"][side]
            pct = f"{m['winRate']:.2f}% | {m['lower95']:.2f}%" if m["trades"] else "— | —"
            lines.append(f"| {label} | {m['wins']} / {m['trades']} | {pct} | {m['netPnl']:+.2f} |")
        lines.extend(["", f"超预算 {primary['risk']['breaches']} 笔，最大单笔实际亏损为入场前权益的 "
                      f"{primary['risk']['maxLossPct']:.4f}%。",
                      "", "离场拆解　" + ("，".join(
            f"{EXIT_LABELS[r['reason']]} {r['trades']} 笔合计 {r['netPnl']:+.2f}" for r in primary["exits"]) or "暂无平仓") + "。",
            "", "### 相同入场固定持有", "",
            "仅纳入有完整后续 12 小时的信号。每笔按独立 1 倍敞口测算，允许持仓重叠，忽略止盈止损与冷却。"
            "分母为实际入场名义金额，1 基点为 0.01%。平均值不代表组合收益。", "",
            "| 入场 | 持有 | 样本 | 方向正确 | 扣费净赢 | 毛均值 / 基点 | 净均值 / 基点 |",
            "|---|---:|---:|---:|---:|---:|---:|"])
        for key, label in (("base", "上轮过滤"), ("hourly", "小时突破")):
            for h in w["horizons"][key]:
                lines.append(f"| {label} | {h['hours']} 小时 | {h['samples']} | {h['grossWins']} | {h['netWins']} | "
                             f"{_fmt(h['grossBps'])} | {_fmt(h['netBps'])} |")
    if len(report["windows"]) > 1 and all(w["variants"][PRIMARY]["netPnl"] < 0 for w in report["windows"]):
        lines.extend(["", "## 结论", "", "主方案在全部检验中扣费后亏损。对比入场和退出相同的两组，限制仓位降低了总损失。"
                      "对比上轮基准，五周双币复核中的回撤更高。仅换退出组在该段盈利，在另外两段亏损。"
                      "这次结果没有证明入场判断具备稳定优势。"])
    lines.extend(["", "## 复现说明", "",
                  "下限采用单侧 Wilson 估计，仅作样本规模参照。市场交易之间可能相关，历史胜率不能推断单次获利概率。"
                  "本轮没有执行交易资格放行流程。逐笔成交、触发理由及样本校验值见[数据文件](swing-study.json)。", "",
                  "在项目根目录执行 python3 -m abupy_ui.crypto.swing_study 可读取公开数据并打印报告。"
                  "可添加 --cache-dir 指定已保存样本的目录。数据源滚动保留历史，重新采集时合约规格和可用区间可能变化。", ""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path, help="本地原始样本目录")
    parser.add_argument("--output-dir", type=Path, help="生成 Markdown 及 JSON 报告")
    parser.add_argument("--extra", nargs=2, type=date.fromisoformat, metavar=("START", "END"),
                        help="只复核规则冻结后的新区间，UTC 起日含，结束日不含")
    args = parser.parse_args()
    report = run(args.cache_dir, tuple(args.extra) if args.extra else None)
    if not args.output_dir:
        print(render(report), end="")
        return
    args.output_dir.mkdir(parents=True, exist_ok=True)
    name = "swing-study" if not args.extra else f"swing-{args.extra[0]}-{args.extra[1]}"
    plan_copy = args.output_dir / PLAN.name
    if not plan_copy.exists():
        plan_copy.write_bytes(PLAN.read_bytes())
    data = json.dumps(report, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    (args.output_dir / (name+".json")).write_text(data+"\n", encoding="utf-8")
    (args.output_dir / (name+".md")).write_text(render(report).replace("swing-study.json", name+".json"), encoding="utf-8")


if __name__ == "__main__":
    main()
