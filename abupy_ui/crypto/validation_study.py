"""Publish auditable comparisons, preserving the original research windows and account boundaries."""
import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from . import timing_study, trend_study, regime_study
from .abu_study import REPORTS
from .strategy import INITIAL
from .swing_study import DAY


def comparison(primary, channel, source, label, note):
    if primary["start"] != channel["start"] or primary["end"] != channel["end"]:
        raise ValueError("对比仅限相同起止时间的账户。")
    variants = dict(regime=dict(primary["metrics"],label="每段趋势一次"),
                    channel=dict(channel["metrics"],label="72 小时突破"))
    return dict(source=source, label=label, start=primary["start"],end=primary["end"],symbols=["BTC","ETH"],
                variants=variants, hold=primary["hold"], note=note)


def combine(trend, regime, earlier):
    if regime["planHash"] != regime_study.PLAN or trend["planHash"] != trend_study.PLAN:
        raise ValueError("研究方案与输入不一致。")
    windows = []
    for a, b in zip(regime["development"],trend["development"]):
        days = (a["end"]-a["start"]) // DAY
        windows.append(comparison(a,b,"OKX",f"OKX · 2026 年 {days} 天",
                                  "开发区间，已看过历史结果。28 天包含在 63 天内。留意盈利是否依赖个别大单。"))
    quarters = []
    for year, data in ((2025,regime),(2024,earlier)):
        if len(data["validation"]) != 4:
            raise ValueError("跨市场复核缺少季度。")
        for label, w, dest in [(f"{year} 年连续账户",data["annual"],windows)] + [
                (f"{year} 年第 {i} 季度", w, quarters) for i,w in enumerate(data["validation"],1)]:
            dest.append(comparison(w, dict(start=w["start"],end=w["end"],metrics=w["channel"]),
                                   "Binance", "Binance · "+label,
                                   "首七天预热。年度账户连续持仓，季度账户分别重置。币安以结算分钟成交开盘价近似标记价。"))
    return dict(venue="multi",market="perp",initial=INITIAL,windows=windows+quarters,
                plans={"channel":trend["planHash"],"regime":regime["planHash"]})


def _day(t):
    return datetime.fromtimestamp(t/1000,timezone.utc).date().isoformat()


def render(validation, timing, trend):
    lines = [
        "# 交易时机与净收益复核", "",
        "每段、每组单独投入 700 USDT。BTC 和 ETH 永续合约共用该笔资金，最多一仓。每笔从开仓算到平仓。"
        "所有组都计入手续费、滑点、报价取整和资金费。空仓组净额和回撤均为 0。下表金额单位为 USDT。", "",
        "## 盘中触发与等收盘", "",
        "每 5 分钟根据已收盘的 15 分钟均线方向确定观察方向。盘中触价和收盘确认使用同一个预设突破位。"
        "跟随组改用 15 分钟波幅和趋势离场，波段组用 4 小时原版突破。每段事前从四组的双向、只多、只空共十二种组合中选择。"
        "选择仅看训练期，未达门槛则留现金。选择机制没有通过实盘验证。", "",
    ]
    for w in timing["windows"]:
        lines.extend([f"### OKX · {w['label']}", "", w["selector"]+w["note"], "",
                      "| 规则 | 笔数 | 净额 | 每笔 | 手续费与滑点 | 回撤 |",
                      "|---|---:|---:|---:|---:|---:|"])
        for m in w["variants"].values():
            unit = "—" if m["perTrade"] is None else f"{m['perTrade']:+.2f}"
            lines.append(f"| {m['label']} | {m['trades']} | {m['netPnl']:+.2f} | {unit} | "
                         f"{m['fees']+m['slippage']:.2f} | {m['maxDrawdownPct']:.2f}% |")
        lines.append("")
    lines.extend(["## 减少重复入场后能否持续盈利", "",
                  "查看前一轮 OKX 结果后增加两种探索方案。每段趋势一次使用原版 15 分钟日均线和周均线的相对位置，"
                  "只尝试该趋势内首次触及前一小时高点或低点的机会。72 小时突破使用 15 分钟趋势和前三日高低点。"
                  "两者均在 5 分钟窗口内触价，按 4 小时波幅限制风险。前者在均线反转时退出，后者按原版反向通道退出。", "",
                  "表中括号内为剔除最大一笔盈利后的净额，保持其余交易不变。这是敏感性检查。"
                  "年度账户和季度账户各自预热七天，年度账户不中断，季度结果不能相加。2024 年另作同规则复核。", "",
                  "| 市场及 UTC 区间 | 趋势一次 | 回撤 | 72 小时突破 | 回撤 | 等额持有 | 持有回撤 |",
                  "|---|---:|---:|---:|---:|---:|---:|"])
    for w in validation["windows"]:
        label = f"{w['source']} {_day(w['start'])} 至 {_day(w['end']-1)}"
        values = " | ".join(f"{m['netPnl']:+.2f}（{m['withoutBest']:+.2f}） | {m['maxDrawdownPct']:.2f}%"
                            for m in w["variants"].values())
        lines.append(f"| {label} | {values} | {w['hold']['netPnl']:+.2f} | {w['hold']['maxDrawdownPct']:.2f}% |")
    lines.extend(["", "### 保留原 4 天预热对照", "",
                  "原通道实验用每季度前四天预热。按这一口径，2025 年币安四季的通道净额依次为 " +
                  "、".join(f"{w['metrics']['netPnl']:+.2f}" for w in trend["validation"]) + " USDT。", "",
                  "## 成本和限制", "",
                  "- 单边手续费假设 0.10%，不利滑点单边 0.05%。按成交档位取整。单笔计划止损预算为开仓权益的 0.75%，"
                  "实际损失可能因跳空和资金费增加。没有为改善表现而加杠杆。",
                  "- OKX 使用采集时合约快照和结算分钟标记开盘价。Binance 使用 0.001 币模拟步长，"
                  "BTC、ETH 价格步长分别假设为 0.1、0.01，最小名义金额分别假设为 100、20 USDT，"
                  "使用历史费率与结算分钟成交开盘价近似资金费，未还原历年规则调整。",
                  "- 触价分钟只知道高低点，不能确定分钟内的真实顺序。模拟按不利触碰优先。"
                  "未计排队、手工反应、流动性冲击、部分成交和强平。",
                  "- 63 天和 28 天复用过去的 OKX 数据。额外 ETH 的 5 天样本较短，4 小时因子要积累足够行情才能触发。"
                  "跨市场历史回放和未来实盘有差异。模拟没有接入真实交易或放宽原有验证门槛。", "",
                  "行情来自 [OKX 公开历史行情](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-candlesticks-history) "
                  "和 [Binance 官方公开归档](https://github.com/binance/binance-public-data)。", ""])
    return "\n".join(lines)


def publish(folder, timing, trend, regime, earlier):
    data = combine(trend,regime,earlier)
    folder.mkdir(parents=True, exist_ok=True)
    for stem, results in (("timing",timing),("trend",trend),("regime",regime),("validation",data)):
        (folder/f"{stem}-study.json").write_text(json.dumps(results, ensure_ascii=False, allow_nan=False,
                                                           separators=(",",":"))+"\n", encoding="utf-8")
    (folder/"timing-study.md").write_text(render(data,timing,trend),encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir",type=Path)
    parser.add_argument("--external-dir",type=Path,required=True)
    parser.add_argument("--output-dir",type=Path,required=True)
    parser.add_argument("--legacy-python",default=os.getenv("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    executable = args.legacy_python
    if not executable:
        parser.error("请设置 ABU_LEGACY_PYTHON。")
    timing = timing_study.run(args.cache_dir,executable)
    trend = dict(planHash=trend_study.PLAN,development=trend_study.diagnostics(args.cache_dir,executable),
                 validation=[trend_study.external(args.external_dir,executable,q) for q in range(1,5)])
    regime = regime_study.run(args.cache_dir,args.external_dir,executable)
    earlier = regime_study.validate_year(args.external_dir,executable,2024)
    publish(args.output_dir,timing,trend,regime,earlier)


if __name__ == "__main__":
    main()
