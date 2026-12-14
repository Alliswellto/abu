"""Train, select, calibrate and evaluate the frozen, direction-specific BTC study."""
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from .dual_gate import DIRECTIONS, MAX_DRAWDOWN, MIN_TRADES, SCOPE, STUDY, TARGET, accepts, passed, rule_fingerprint, summarize
from .dual_strategy import replay, signal_candidates
from .evaluate_week import MINUTE, aggregate_five, download_period, validate_minutes

DATES = ("2026-05-01", "2026-06-01", "2026-07-01", "2026-08-01", "2026-10-11")
BOUNDS = [int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp()) * 1000 for d in DATES]
WARMUP = 1440 * MINUTE
LABEL = {"long": "多", "short": "空"}


def segment(minutes, start, end):
    history = [b for b in minutes if start - WARMUP <= b["t"] < end]
    events = signal_candidates(aggregate_five(history))
    return history[1440:], [e for e in events if start <= e["time"] < end]


def fit_model(events, trades):
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler

    labels = [int(t["netPnl"] > 0) for t in trades]
    if len(set(labels)) < 2:
        return None
    rows = {e["time"]: e["features"] for e in events}
    x = [rows[t["signalTime"]] for t in trades]
    scale = StandardScaler().fit(x)
    model = LogisticRegression(C=1.0, solver="lbfgs", max_iter=500).fit(scale.transform(x), labels)
    return dict(mean=scale.mean_.tolist(), scale=scale.scale_.tolist(),
                coef=model.coef_[0].tolist(), intercept=float(model.intercept_[0]))


def label(policy):
    if policy["kind"] == "score":
        return f"规则至少 {policy['threshold']} 分"
    return f"逻辑回归评分 ≥ {policy['threshold']:.0%}"


def run_policy(data, events, bounds, direction, policy):
    selected = [e for e in events if e["direction"] == direction and accepts(e, policy)]
    return replay(data, selected, start=bounds[0], end=bounds[1], direction=direction, min_score=0)


def select(rows):
    # Rank only June results. If no supported filter passes, keep one for audit.
    supported = [r for r in rows if r[1]["trades"] >= MIN_TRADES]
    if not supported:
        return max(rows, key=lambda r: r[1]["trades"])
    qualifying = [r for r in supported if passed(r[1])]
    if qualifying:
        return max(qualifying, key=lambda r: (r[1]["trades"], r[1]["netPnl"]))
    return max(supported, key=lambda r: (r[1]["lower95"], r[1]["netPnl"]))


def study(minutes):
    first, june, july, august, end = BOUNDS
    minutes = validate_minutes(minutes, first-WARMUP, end)
    train, train_events = segment(minutes, first, june)
    search, search_events = segment(minutes, june, july)
    rows = {}
    for side in DIRECTIONS:
        base = replay(train, train_events, start=first, end=june, direction=side, min_score=0)
        model = fit_model(train_events, base["trades"])
        policies = [dict(kind="score", threshold=k) for k in range(4)]
        if model is not None:
            policies += [dict(kind="logistic", threshold=t, model=model) for t in (0.60, 0.75, 0.90)]
        candidates = [(p, summarize(run_policy(search, search_events, (june,july), side, p)["metrics"]))
                      for p in policies]
        policy, selection = select(candidates)
        rows[side] = dict(policy=policy, selection=selection, trainingTrades=base["metrics"]["trades"],
                          comparisons=[dict(rule=label(p), metrics=m) for p, m in candidates])

    calibration, cal_events = segment(minutes, july, august)
    for side, row in rows.items():
        row["calibration"] = summarize(run_policy(calibration, cal_events, (july,august),
                                                  side, row["policy"])["metrics"])
    preregistered = {side for side,r in rows.items() if passed(r["selection"]) and passed(r["calibration"])}
    # The final window is accessed only after each direction's rule and eligibility are frozen.
    holdout, test_events = segment(minutes, august, end)
    for side, row in rows.items():
        row["validation"] = summarize(run_policy(holdout, test_events, (august,end), side, row["policy"])["metrics"])
    allowed_events = [e for e in test_events if e["direction"] in preregistered
                      and accepts(e, rows[e["direction"]]["policy"])]
    shared = replay(holdout, allowed_events, start=august, end=end, direction="both", min_score=0)
    for side, row in rows.items():
        deals = [t for t in shared["trades"] if t["direction"] == side]
        pnl = [t["netPnl"] for t in deals]
        parts = summarize(dict(trades=len(pnl), wins=sum(p > 0 for p in pnl), netPnl=sum(pnl),
                               grossProfit=sum(max(0.,p) for p in pnl), grossLoss=sum(max(0.,-p) for p in pnl),
                               maxDrawdownPct=shared["metrics"]["maxDrawdownPct"]))
        row["portfolioPassed"] = side in preregistered and passed(parts) and shared["metrics"]["netPnl"] > 0
        row["portfolioSide"] = parts
        row["passed"] = row["portfolioPassed"] and passed(row["validation"])
        if row["passed"]:
            reason = "该方向已达到本次历史验收门槛，等待新的收盘触发条件。"
        else:
            failed = [name for name,key in [("筛选期","selection"),("校验期","calibration"),("最终检验","validation")]
                      if not passed(row[key])]
            reason = "观望 · " + ("、".join(failed) if failed else "共用账户检验") + "未达到放行门槛。"
        row["reason"] = reason
    encoded = json.dumps(minutes, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return dict(study=STUDY, scope=list(SCOPE), asOf=DATES[-1], target=TARGET,
                directions=rows, shared=shared["metrics"], minuteCount=len(minutes)-1440,
                dataHash=hashlib.sha256(encoded).hexdigest(), ruleHash=rule_fingerprint())


def percent(value):
    return "—" if value is None else f"{value:.2f}%"


def report(result):
    text = ["# BTC 永续 5 分钟多空独立验收", "",
            "目标为多单和空单各自的扣费胜率达到 90%。每次最多一仓，每组初始 700 USDT、1 倍敞口。",
            "", "## 放行结论", ""]
    for side, row in result["directions"].items():
        text.append(f"- **{LABEL[side]}单**　{row['reason']}　冻结规则为{label(row['policy'])}。")
    shared = result["shared"]
    text.extend(["", f"只有 6 月与 7 月均已达到门槛的方向才可进入最终共用账户。最终期间该账户平仓 "
                 f"{shared['trades']} 笔，期末权益 {shared['equity']:.2f} USDT。"
                 "下表另列每个冻结候选独立运行时的结果，包括被拒绝的候选。",
                 "", "| 方向 | 阶段 | 净盈利 / 平仓 | 扣费胜率 | 95% 单侧下限 | 扣费净收益 / U | 最大回撤 | 平均盈利 / 平均亏损金额 |",
                 "|---|---|---:|---:|---:|---:|---:|---:|"])
    for side, row in result["directions"].items():
        for stage, title in [("selection","6 月筛选"), ("calibration","7 月校验"), ("validation","最终检验")]:
            m = row[stage]
            amounts = " / ".join("—" if m[key] is None else f"{m[key]:.2f}" for key in ("avgWin","avgLoss"))
            text.append(f"| {LABEL[side]} | {title} | {m['wins']} / {m['trades']} | {percent(m['winRate'])} | "
                        f"{percent(m['lower95'])} | {m['netPnl']:+.2f} | {percent(m['maxDrawdownPct'])} | {amounts} |")
    text.extend(["", "## 数据、规则与执行", "",
                 f"使用 OKX BTC-USDT-SWAP 的 {result['minuteCount']:,} 根已收盘 1 分钟 K 线和此前 1,440 根预热线。"
                 "分钟线按 UTC 合成 5 分钟，2026 年 5 月训练，6 月选门槛，7 月校验，8 月 1 日至 10 月 10 日最终检验。"
                 "这些数据早于上轮 10 月 12 日开始的比较区间。各段独立从现金开始，在期末平仓。"
                 "[OKX 历史 K 线](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-candlesticks-history)",
                 "", "趋势用 MA20 与 MA60 的位置和 MA60 六根斜率判定，等待价格回调至短均线附近，随后收盘突破前一根高点或低点。"
                 "量能、均线间距和收盘位置最多给三分。另一组筛选器为按方向训练的 L2 逻辑回归，"
                 "特征为趋势强度、长均线斜率、相对 ATR、量比、顺势收盘位置和突破幅度，均在信号收盘时可见。"
                 "模型和标准化只使用 5 月各方向原始候选中实际平仓的交易；预测分值仅用于筛选。",
                 "", "6 月对比最低评分 0/1/2/3 和逻辑回归分值 0.60/0.75/0.90。达标时优先选样本多的一档；"
                 "全不达标时保留至少 30 笔里胜率下限最高的一档供后续诊断，样本均不足则保留笔数最多的一档。"
                 "6 月后固定阈值。", "",
                 f"各方向在 6 月、7 月和最终段分别至少 {MIN_TRADES} 笔、净盈利、回撤不超过 {MAX_DRAWDOWN:g}%，"
                 "且扣费胜率及其 95% 单侧 Wilson 下限均达到 90%。共用 700 USDT 的组合还须净盈利，"
                 "各放行方向在组合内也须通过相同的胜率、样本和成本检查。Wilson 下限基于二项近似；交易间相关性会影响其解释。"
                 "[NIST 比例区间](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm)",
                 "", "下一分钟开盘价成交，每边 0.10% 费用和 0.05% 不利滑点。止损距离取 ATR14 和入场参考价 0.5% 的较大者；"
                 "止盈额外覆盖往返成本，使触及目标后的计划净盈利至少等于触及止损后的计划净亏损。开盘跳空按开盘价处理，"
                 "同一分钟同时触及止盈止损时先算止损，最长持仓 120 分钟。最大回撤按估值与成交记录计算，未计资金费、"
                 "撮合延迟、盘口深度、合约数量取整与维持保证金规则。此处的胜率描述历史成交。",
                 "", "## 6 月全量候选", "", "| 方向 | 入场筛选 | 净盈利 / 平仓 | 净收益 / U |",
                 "|---|---|---:|---:|"])
    for side, row in result["directions"].items():
        for item in row["comparisons"]:
            m = item["metrics"]
            text.append(f"| {LABEL[side]} | {item['rule']} | {m['wins']} / {m['trades']} | {m['netPnl']:+.2f} |")
    text.extend(["", f"规范化行情 SHA-256 为 `{result['dataHash']}`。", "",
                 "在项目根目录运行以下命令可重新下载并计算。训练阶段需 scikit-learn。", "",
                 "```sh", "python3 -m abupy_ui.crypto.evaluate_dual", "```", ""])
    return "\n".join(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minutes", type=Path, help="已取得的同区间分钟线 JSON")
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    minutes = json.loads(args.minutes.read_text()) if args.minutes else download_period(BOUNDS[0]-WARMUP, BOUNDS[-1])
    result = study(minutes)
    if args.json_output:
        args.json_output.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)+"\n")
    output = report(result)
    if args.report:
        args.report.write_text(output)
    else:
        print(output, end="")


if __name__ == "__main__":
    main()
