"""Historical control experiment with the repository's original ABU factors. No private API."""
import argparse
import hashlib
import json
import os
from datetime import date, datetime, timezone
from pathlib import Path

from .contract_replay import contract_portfolio
from .cost_study import COOLDOWN, WINDOWS
from .naive_bench import buy_hold, random_directions, random_filter
from .native_factors import PERIOD, ROOT, adjudicate, events, frozen_training, judge, original, training_rows
from .strategy import INITIAL
from .swing_study import (REVIEW, SYMBOLS, fingerprint, hourly_signals, load_samples,
                          summarize_replay, validate_sample)

REPORTS = Path(__file__).with_name("reports")
PLAN_HASH = "8ca624b52e93beb7a19eefe4348ea4e15091c154b2491515cda739bf17edba46"
SEED = (date(2026, 9, 23), REVIEW[0])
PERIODS = (SEED, REVIEW, *reversed(WINDOWS))
LABELS = {"break": "突破", "maCross": "双均线", "union": "触发并集", "confirmed": "指标确认", "ump": "再加主裁"}


def half_hours(bars):
    if len(bars) % 6 or not bars or bars[0]["t"] % PERIOD:
        raise ValueError("必须使用完整、对齐的半小时数据。")
    result = []
    for i in range(0, len(bars), 6):
        group = bars[i:i+6]
        result.append(dict(t=group[0]["t"], end=group[-1]["end"], o=group[0]["o"],
                           h=max(b["h"] for b in group), l=min(b["l"] for b in group),
                           c=group[-1]["c"], v=sum(b["v"] for b in group), closed=True))
    return result


def replay(samples, signals, start, end):
    return contract_portfolio(samples, signals, start=start, end=end, initial=INITIAL,
                              cooldown_ms=COOLDOWN, swing=True, risk_pct=.75)


def evaluate(samples, start, end, bars, rows, history, executable, previous=None):
    def triggers(family):
        return {s: events(bars[s], rows[s], start, end, family) for s in samples}

    union = triggers("union")
    confirmed = {s: [p for p in group if p["confirmed"]] for s, group in union.items()}
    fills = replay(samples, confirmed, start, end)
    labels = training_rows(confirmed, fills["trades"])
    meta = dict(start=start, end=end, symbols=list(samples), fingerprints={s: fingerprint(v) for s, v in samples.items()},
                warmupStart=next(iter(samples.values()))["start"], newLabels=len(labels))
    if previous is None:
        return meta, labels

    points = [(s, p) for s, group in confirmed.items() for p in group]
    ump = judge(history, [p for _, p in points], start, executable)
    filtered = {s: [] for s in samples}
    annotated = adjudicate([p for _, p in points], ump)
    for (symbol, _), event in zip(points, annotated):
        if not event["blocks"]:
            filtered[symbol].append(event)
    rejected = ump.pop("blocked")
    ump.pop("clusters", None)
    ump.update(blocked=sum(rejected), candidates=len(points), lastLabel=max((h["exitTime"] for h in history), default=None))
    groups = {"break": triggers("break"), "maCross": triggers("maCross"), "union": union,
              "confirmed": confirmed, "ump": filtered}
    old = summarize_replay(replay(samples, previous, start, end), previous, start, end)
    variants = {"previous": dict(old, label="上版小时突破")}
    for name, signals in groups.items():
        result = fills if name == "confirmed" else replay(samples, signals, start, end)
        stats = summarize_replay(result, signals, start, end, .75 if name == "ump" else None)
        variants[name] = dict(stats, label=LABELS[name], signals=sum(map(len, signals.values())))
    hold = buy_hold(samples, start, end)
    hold.pop("bySymbol")
    random = random_directions(samples, filtered, start, end)
    pnl = variants["ump"]["netPnl"]
    thinning = random_filter(samples, confirmed, filtered, start, end)
    for control in (random, thinning):
        control["strictlyBeaten"] = sum(pnl > n for n in control["pnls"])
    return dict(meta, variants=variants, ump=ump, hold=hold, random=random, randomFilter=thinning, cashPnl=0), labels


def run(cache_dir, executable, extra=None):
    if hashlib.sha256((REPORTS/"abu-plan.md").read_bytes()).hexdigest() != PLAN_HASH:
        raise ValueError("实验方案已变化，请新建独立研究。")
    batches, series, history, windows = [], {}, [], []
    training, snapshot = None, None
    if extra:
        if extra[0] <= WINDOWS[0][1] or extra[1] <= extra[0] or extra[1] > datetime.now(timezone.utc).date():
            raise ValueError("只能追加 2026-12-15 起已完整结束的 UTC 自然日。")
        frozen = json.loads(frozen_training())
        if frozen["planHash"] != PLAN_HASH:
            raise ValueError("主裁训练方案不匹配。")
        history = frozen["history"]
        training = dict(frozenAsOf=frozen["asOf"], trained=len(history))
    for index, period in enumerate([extra] if extra else PERIODS):
        seed = period == SEED
        prefix = "factor" if seed or extra else None
        samples, start, end = load_samples(cache_dir, period, cache_prefix=prefix)
        previous = None if seed else {}
        batches.append((samples, start, end, previous))
        for symbol, sample in samples.items():
            five = validate_sample(sample, symbol, start, end)
            series[str(index)+symbol] = half_hours(five)
            if not seed:
                previous[symbol] = [dict(p, atr=p["hourAtr"]) for p in hourly_signals(five) if start <= p["time"] < end]
    output = original(series, executable)
    runtime = output["runtime"]
    source = "abupy/UmpBu/ABuUmpMainBase.py"
    runtime["umpSource"] = {source: hashlib.sha256((ROOT/source).read_bytes()).hexdigest()}
    for i, (samples, start, end, previous) in enumerate(batches):
        bars = {s: series[str(i)+s] for s in SYMBOLS}
        rows = {s: output["series"][str(i)+s] for s in SYMBOLS}
        window, labels = evaluate(samples, start, end, bars, rows, history, executable, previous)
        if previous is None:
            training = window
        else:
            windows.append(window)
            if not extra and i == len(batches)-1:
                snapshot = dict(planHash=PLAN_HASH, asOf=start, history=list(history))
        history.extend(labels)
    return (dict(initial=INITIAL, planHash=PLAN_HASH, venue="okx", market="perp", primary="ump",
                 runtime=runtime, training=training, windows=windows[::-1]), snapshot)


def _day(ts):
    return datetime.fromtimestamp(ts/1000, timezone.utc).date().isoformat()


def render(report):
    runtime = report["runtime"]
    windows = sorted(report["windows"], key=lambda w: w["start"])
    main = [w["variants"]["ump"] for w in windows]
    old = [w["variants"]["previous"] for w in windows]
    total = sum(m["netPnl"] for m in main)
    previous = sum(m["netPnl"] for m in old)
    lines = [
        "# ABU 原版因子与简单策略的合约回放", "",
        f"各段净盈亏相加，原版组合 {total:+.2f} USDT，上版小时突破 {previous:+.2f} USDT，"
        f"差额 {total-previous:+.2f} USDT。各段独立从 700 USDT 开始，金额之和仅用于比较，未连续复投。",
        f"共平仓 {sum(m['trades'] for m in main)} 笔，其中 {sum(m['wins'] for m in main)} 笔扣费后盈利。"
        "本组仅作研究，未获得多空 90% 验证资格。", "",
        "## 每段用相同数据比较", "",
        "金额为扣费后净盈亏，单位 USDT。日期为 UTC，包含起止日。持有组以 BTC、ETH 永续各 350 USDT 的预算建多仓，"
        "一直持有到期末。持有组的持仓时间和风险敞口不同。空仓的对照值为 0。", "",
        "| 区间 | 原版组合 | 上版小时突破 | 等额持有 | 原版回撤 | 上版回撤 | 持有回撤 |",
        "|---|---:|---:|---:|---:|---:|---:|"]
    for w, m, v in zip(windows, main, old):
        h = w["hold"]
        lines.append(f"| {_day(w['start'])} 至 {_day(w['end']-1)} | {m['netPnl']:+.2f} | {v['netPnl']:+.2f} | "
                     f"{h['netPnl']:+.2f} | {m['maxDrawdownPct']:.2f}% | {v['maxDrawdownPct']:.2f}% | "
                     f"{h['maxDrawdownPct']:.2f}% |")
    lines.extend(["", "## 方向与成本", ""])
    for name, side in (("多", "long"), ("空", "short")):
        rows = [m["byDirection"][side] for m in main]
        lines.append(f"- {name}单累计 {sum(r['wins'] for r in rows)} 胜 / {sum(r['trades'] for r in rows)} 笔，"
                     f"净盈亏 {sum(r['netPnl'] for r in rows):+.2f} USDT。")
    lines.extend(["", "手续费假设单边 0.10%，不利滑点单边 0.05%。按采集时的合约规格取整，"
                  "资金费按已结算费率及结算分钟标记价开盘值估算。逐分钟检查止损，最大回撤包含持仓估值。",
                  "", "| 结束日 | 笔数 | 参考价盈亏 | 手续费 | 滑点与取整 | 资金费收支 | 扣费净额 |",
                  "|---|---:|---:|---:|---:|---:|---:|"])
    for w, m in zip(windows, main):
        gross = m["netPnl"] + m["fees"] + m["slippage"] - m["fundingCash"]
        lines.append(f"| {_day(w['end']-1)} | {m['trades']} | {gross:+.2f} | {-m['fees']:.2f} | "
                     f"{-m['slippage']:.2f} | {m['fundingCash']:+.2f} | {m['netPnl']:+.2f} |")
    lines.extend(["", "## 各层贡献与对照", "",
                  "主方案固定为指标确认后加主裁。主裁只训练以前区间已经自然平仓的确认组交易。"
                  "每组均重新撮合，过滤会改变后续可成交的时点。", "",
                  "| 结束日 | 突破 | 双均线 | 并集 | 指标确认 | 再加主裁 | 训练笔数 | 否决 / 确认候选 |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|"])
    for w in windows:
        cells = " | ".join(f"{w['variants'][k]['netPnl']:+.2f}" for k in LABELS)
        judge = w["ump"]
        status = str(judge["trained"]) if judge["enabled"] else "未启用"
        lines.append(f"| {_day(w['end']-1)} | {cells} | {status} | {judge['blocked']} / {judge['candidates']} |")
    lines.extend(["", "随机多空只改变主裁放行候选的方向。另加一项事后诊断，按每个币和方向随机筛选相同数量的候选，"
                  "检查主裁相对减少交易本身的效果。该诊断需要整段的通过数量，无法用于真实决策。"
                  "两种对照都重新撮合 100 轮，胜出仅指净额严格高于对照的次数。各轮使用相同行情，不能当成未来胜率。",
                  "", "| 结束日 | 对照 | 中位数 | 第 10 至 90 百分位 | 主方案胜出 |",
                  "|---|---|---:|---:|---:|"])
    for w in windows:
        for key, name in (("random", "随机多空"), ("randomFilter", "随机筛选")):
            r = w[key]
            lines.append(f"| {_day(w['end']-1)} | {name} | {r['medianPnl']:+.2f} | "
                         f"{r['p10Pnl']:+.2f} 至 {r['p90Pnl']:+.2f} | {r['strictlyBeaten']} / {r['runs']} |")
    lines.extend(["", "## 复核", "",
                  f"运行原库 ABU {runtime['abupy']}，Python {runtime['python']}，pandas {runtime['pandas']}，"
                  f"NumPy {runtime['numpy']}，指标后端 {runtime['indicatorBackend']}。", "",
                  "复用原版突破和双均线的触发逻辑、MA、MACD、RSI、ATR14，以及 Ump 的 GMM 聚类与否决函数。"
                  "将半小时线映射为一个交易步，将双均线卖出死叉转为空向观察。特征、组合筛选及合约成交由交易台适配。"
                  "当前图表使用最近一批已收盘 K 线初始化因子，预热与冷却起点可能与历史回放不同。", "",
                  "部分历史数据曾用于早期研究。样本哈希、原库文件哈希、每轮随机结果和主方案逐笔理由见同名 JSON。"
                  "本次方案哈希为 `" + report["planHash"] + "`。", ""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--extra", nargs=2, type=date.fromisoformat, metavar=("START", "END"),
                        help="使用图表固定训练集单独复核后续完整 UTC 自然日，结束日期不含。")
    parser.add_argument("--legacy-python", default=os.getenv("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请配置 ABU_LEGACY_PYTHON 指向安装了原库依赖的 Python。")
    report, snapshot = run(args.cache_dir, args.legacy_python, args.extra)
    if not args.output_dir:
        print(render(report))
        return
    args.output_dir.mkdir(exist_ok=True, parents=True)
    basename = "study" if not args.extra else "study-{}-{}".format(*args.extra)
    (args.output_dir/f"abu-{basename}.md").write_text(render(report), encoding="utf-8")
    for name, data in ((basename, report), ("training", snapshot)):
        if data is None:
            continue
        (args.output_dir/f"abu-{name}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()
