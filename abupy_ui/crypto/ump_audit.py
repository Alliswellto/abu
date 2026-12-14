"""Frozen ABu GMM veto audit on two independent 28-day OKX BTC-USDT-SWAP replays."""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from statistics import fmean

from .evaluate_week import MINUTE, aggregate_five, download_period, validate_minutes
from .strategy import analyze
from .native_factors import legacy_job


END = int(datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp()) * 1000
WINDOW = 28 * 1440 * MINUTE
PREHEAT = 360 * MINUTE


def baseline_rows(minutes, start, stop, period):
    span = [bar for bar in minutes if start - PREHEAT <= bar["t"] < stop]
    bars = span if period == "1m" else aggregate_five(span)
    account = analyze(bars, period, market="perp", trade_after=start, now=stop)
    signals = {signal["time"]: signal for signal in account["signals"] if signal["type"] == "entry"}
    entry_signals = {f["time"]: signals[f["signalTime"]] for f in account["fills"] if f["type"] == "entry"}
    prior_closes = {b["end"]: a["c"] for a, b in zip(bars, bars[1:])}
    rows = []
    for trade in account["trades"]:
        signal = entry_signals[trade["entryTime"]]
        f = signal["factors"]
        price = signal["price"]
        sign = -1 if trade["direction"] == "short" else 1
        # Every feature is known by signal close, strictly before fill observation.
        features = [
            (f["upper20"] - f["lower20"]) / prior_closes[signal["time"]],
            f["atr14"] / price,
            sign * (f["ma5"] - f["ma20"]) / price,
            f["volume"] / f["volumeMedian20"],
        ]
        entry_notional = trade["entryPrice"] * trade["quantity"]
        rows.append(
            dict(
                entry=trade["entryTime"],
                direction=trade["direction"],
                net=trade["netPnl"] / entry_notional,
                win=int(trade["netPnl"] > 0),
                features=features,
            )
        )
    return rows


def _legacy(payload, executable):
    return legacy_job("_ump_legacy", payload, executable)


def run(input_path, legacy_python):
    low = END - 2 * WINDOW - PREHEAT
    if input_path is None:
        minutes = download_period(low, END)
    else:
        minutes = validate_minutes(json.loads(input_path.read_bytes()), low, END)
    digest = hashlib.sha256(json.dumps(minutes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    payload, tests = {}, {}
    for period in ("1m", "5m"):
        train = baseline_rows(minutes, END - 2 * WINDOW, END - WINDOW, period)
        test = baseline_rows(minutes, END - WINDOW, END, period)
        tests[period] = [r for r in test if r["direction"] == "short"]
        payload[period] = dict(
            trainLabels=[r["win"] for r in train],
            trainFeatures=[r["features"] for r in train],
            testFeatures=[r["features"] for r in tests[period]],
        )
    fitted = _legacy(payload, legacy_python)
    return render(tests, fitted, digest)


def _rate(rows):
    return f"{sum(r['win'] for r in rows)}/{len(rows)}" if rows else "0/0"


def _mean(rows):
    if not rows:
        return "—"
    return f"{fmean(r['net'] for r in rows):+.4%}"


def render(tests, fitted, digest):
    results = fitted["results"]
    groups = []
    clusters = []
    details = []
    for period, test in tests.items():
        model = results[period]
        if len(test) != len(model["clusters"]):
            raise ValueError("Ump 样本数与预测数不一致")
        passed = [r for r, c in zip(test, model["clusters"]) if c not in model["veto"]]
        veto = "、".join(map(str, model["veto"])) or "无"
        training = model["training"]
        clusters.append(
            f"- **{period}** 训练平仓 {sum(c['count'] for c in training)} 笔，各簇亏损或持平笔数 / 样本数为 "
            + "，".join(f"簇 {c['cluster']}（{c['losses']}/{c['count']}）" for c in training)
            + f"。否决簇为 {veto}。"
        )
        groups.append(f"| {period} | {_rate(test)} | {_rate(passed)} | {_mean(test)} | {_mean(passed)} |")
        details.append(f"### {period} · 通过 {len(passed)} 笔\n")
        if passed:
            details += [
                "<details>",
                "<summary>展开全部入场时间与逐笔净回报（UTC）</summary>",
                "",
                "| 入场时间 | 净回报 |",
                "| --- | ---: |",
            ]
            for r in passed:
                stamp = datetime.fromtimestamp(r["entry"] / 1000, timezone.utc).strftime("%m-%d %H:%M")
                details.append(f"| {stamp} | {r['net']:+.4%} |")
            details.extend(["", "</details>", ""])
        else:
            details.extend(["该周期没有通过裁定的样本外空单。", ""])
    lines = [
        "# ABu 主裁对 BTC 永续空单的样本外筛选",
        "",
        "OKX BTC-USDT-SWAP。训练区间为 2026-10-12 至 11-08，验证区间为 11-09 至 12-06，均为 UTC 自然日。"
        "每段从 700 USDT 独立回放原三因子基线，先取 360 根历史分钟线预热。仅纳入该段内已平仓交易，训练集包含多单和空单。",
        "",
        "| 周期 | 基线盈利空单 / 全部空单 | 通过筛选的盈利空单 / 通过空单 | 基线平均每笔净回报 | 通过后平均每笔净回报 |",
        "| --- | ---: | ---: | ---: | ---: |",
        *groups,
        "",
        "回报以入场名义金额为分母，与同期策略对照报告一致。价格含单边 0.05% 不利滑点，收益已扣双边各 0.10% 手续费。"
        "筛选只对原基线成交记录打标，不补单，未模拟否决后再投资或真实账户成交。通过样本为零时，胜率与平均收益均无定义。",
        "",
        "每个周期单独拟合。输入依次为前 20 根高低通道宽 / 前收盘价、ATR14 / 信号收盘价、"
        "方向符号 ×（MA5 − MA20）/ 信号收盘价、信号成交量 / 前 20 根中位成交量。四项均取入场信号收盘时可见的数据。"
        "StandardScaler 仅在训练成交上拟合。直接调用仓库原版 _do_gmm_cluster，以 4 簇、随机种子 3、"
        "亏损或持平比例严格大于 65% 且簇样本量严格大于训练笔数的 1/1000 为否决条件。",
        "",
        *clusters,
        "",
        "原算法与运行版本见 [ABuUmpMainBase.py](../../../abupy/UmpBu/ABuUmpMainBase.py)。"
        f"本次 Python {fitted['python']}，scikit-learn {fitted['sklearn']}，pandas {fitted['pandas']}，NumPy {fitted['numpy']}。",
        "",
        f"81,000 根分钟线按时间排列、JSON 键排序并紧凑编码后的 SHA-256 为 {digest}。",
        "",
        "在仓库根目录运行下列命令。可加 --input 指定同批已收盘分钟线 JSON；省略时重新读取 OKX 历史接口。",
        "",
        "```bash",
        "python3 -m abupy_ui.crypto.ump_audit --legacy-python /path/to/legacy/bin/python",
        "```",
        "",
        *details,
    ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--legacy-python", default=sys.executable)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = run(args.input, args.legacy_python)
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    else:
        print(report)


if __name__ == "__main__":
    main()
