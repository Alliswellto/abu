"""Reproducible 700 USDT entry comparison on public, already downloaded perpetual data."""
import argparse
import hashlib
import json
import os
from datetime import date
from math import isclose
from pathlib import Path

from . import contract_replay as engine
from . import shock_entry
from .abu_study import REPORTS
from .binance_archive import load_month
from .dual_strategy import SIGNS
from .entry_control import matched_random
from .entry_labels import trade_outcome
from .entry_points import fit, generate, inputs, points
from .naive_bench import buy_hold
from .native_factors import legacy_job
from .swing_study import DAY, SYMBOLS, fingerprint, midnight
from .timing import FIFTEEN, aggregate
from .timing_study import load_market, replay, stats


PLAN = "8875a469395d75b7913e8181d54de0d2d9987138cd6990f9b3852cf2adebcf04"
COST_PLAN = "cb80ac29ffe5b9beb81fa4cd9f5d4bbacb1748208afe152645d44f9d6c027ca9"
LABELS = {"model": "双向估值", "baseline": "原突破", "reclaim": "假突破回收",
          "pullback": "顺势回踩", "shock": "BTC 急跌反弹", "trail": "回踩跟随退出"}


def binance(cache, year, months, *, flow=False):
    samples = {}
    for s in SYMBOLS:
        chunks = [load_month(cache, s, year, m, flow=flow) for m in months]
        spec = dict(ctType="linear", ctValCcy=s, settleCcy="USDT", ctVal="1", ctMult="1",
                    minSz="0.001", lotSz="0.001", tickSz="0.1" if s=="BTC" else "0.01",
                    minNotional="100" if s=="BTC" else "20")
        sample = dict(start=chunks[0]["start"], end=chunks[-1]["end"], instrument=spec,
                      bars=[b for x in chunks for b in x["bars"]],
                      funding=[f for x in chunks for f in x["funding"]],
                      sha256={k:v for x in chunks for k,v in x["sha256"].items()})
        samples[s] = sample
    return samples, sample["start"] + 2*DAY, sample["end"]


def training(cache, year, executable):
    if year not in (2024, 2025):
        raise ValueError("仅允许用 2024 和 2025 年行情训练。")
    samples, start, end = binance(cache, year, range(1,13))
    five, fast, medium, runtime = inputs(samples, executable)
    market = engine._prepare(samples, start, end)
    rows = []
    for s in SYMBOLS:
        for pair in points(s, five, fast, medium, start, end):
            for point in pair:
                net = trade_outcome(market, s, point.event)
                if net is not None:
                    rows.append((point.event["time"], point.features, net))
    return dict(rows=rows, start=start, end=end, runtime=runtime,
                inputs={s: x["sha256"] for s, x in samples.items()})


def check_plan():
    for name, digest in (("entry-plan.md", PLAN), ("entry-cost-plan.md", COST_PLAN)):
        if hashlib.sha256((REPORTS / name).read_bytes()).hexdigest() != digest:
            raise ValueError("入场研究方案已改变，请确认使用的规则。")


def candidates(samples, start, end, model, executable):
    five, fast, medium, _ = inputs(samples, executable)
    orders = generate(model, five, fast, medium, start, end)
    orders["shock"] = shock_entry.events(samples, five, fast, medium)
    rules = {k: dict(timing="touch", events=v) for k, v in orders.items()}
    series = {s: aggregate(rows, FIFTEEN) for s, rows in five.items()}
    exits = legacy_job("_exit_legacy", dict(series=series, periodMs=FIFTEEN), executable)["series"]
    trailing = {s: {side: set(x[side]) for side in SIGNS} for s, x in exits.items()}
    rules["trail"] = dict(timing="trail", early_exits=trailing,
                          events={s: [dict(e, reasons=e["reasons"] + [
                              "保留原保护止损，以 15 分钟反向突破近 10 根收盘价退出。"]) for e in rows]
                                  for s, rows in orders["pullback"].items()})
    return rules


def audit(result):
    """Build gross from reference prices independently of the cost accounting."""
    gross = []
    erased = 0
    for t in result["trades"]:
        pnl = SIGNS[t["direction"]] * (t["exitReference"] - t["entryReference"]) * t["quantity"]
        net = pnl - t["slippage"] - t["fees"] + t["fundingCash"]
        if not isclose(net, t["netPnl"], abs_tol=1e-8):
            raise ValueError("单笔参考价差、滑点、手续费与资金费无法对账。")
        gross.append(pnl)
        erased += int(pnl > 0 and t["netPnl"] <= 0)
    m = result["metrics"]
    if not isclose(sum(gross) - m["slippage"] - m["fees"] + m["fundingCash"], m["netPnl"], abs_tol=1e-8):
        raise ValueError("整段交易无法对账。")
    return dict(grossPnl=sum(gross), grossWins=sum(p > 0 for p in gross), erased=erased,
                withoutBest=m["netPnl"] - max([0] + [t["netPnl"] for t in result["trades"]]))


def cost_gate(result, start, end):
    m = result["metrics"]
    check = audit(result)
    passed = check["withoutBest"] > 0
    reason = (f"币安 2025 年 {m['trades']} 笔，扣费后 {m['netPnl']:+.2f} U，"
              f"去掉最大盈利单后 {check['withoutBest']:+.2f} U。")
    reason += "通过历史成本检验，仍需独立验证。" if passed else "未通过历史成本检验，拦截。"
    return dict(start=start, end=end, passed=passed, reason=reason, trades=m["trades"],
                netPnl=m["netPnl"], fees=m["fees"], slippage=m["slippage"], **check)


def calibration(archive, batch, executable):
    samples, start, end = binance(archive, 2025, range(1, 13))
    rules = candidates(samples, start, end, fit([batch]), executable)
    market = engine._prepare(samples, start, end)
    return {key: cost_gate(replay(market, rule), start, end) for key, rule in rules.items()}


def screened(rule, gate, start):
    if gate["end"] > start:
        raise ValueError("检验窗口不得使用未来的成本表现。")
    return rule if gate["passed"] else dict(rule, events={s: [] for s in rule["events"]})


def review(samples, start, end, source, label, note, model, executable, gates):
    check_plan()
    rules = candidates(samples, start, end, model, executable)
    market = engine._prepare(samples, start, end)
    variants = {}
    for key, rule in rules.items():
        gate = gates[key]
        allowed = screened(rule, gate, start)
        result = replay(market, rule)
        filtered = result if allowed is rule else replay(market, allowed)
        m = stats(result, rule, market, LABELS[key])
        m.update(**audit(result), gate=gate, screened={k:filtered["metrics"][k] for k in ("trades","netPnl")})
        m["random"] = None
        if key != "trail" and m["trades"]:
            try:
                m["random"] = matched_random(market, result)
            except ValueError as exc:
                m["randomError"] = str(exc)
        if source == "OKX":
            m["feeScenarios"] = []
            for fee, name in (("0.0005", "单边手续费 0.05%"), ("0", "零手续费")):
                alt = replay(market, dict(rule, fee_rate=fee))
                audit(alt)
                a = alt["metrics"]
                m["feeScenarios"].append(dict(label=name, netPnl=a["netPnl"], trades=a["trades"],
                                               fees=a["fees"], slippage=a["slippage"], fundingCash=a["fundingCash"]))
        variants[key] = m
    hold = buy_hold(samples, start, end)
    hold.pop("bySymbol")
    return dict(label=label, start=start, end=end, source=source, note=note, hold=hold,
                symbols=list(samples), variants=variants,
                inputs={s: x.get("sha256") or fingerprint(x) for s,x in samples.items()})


def window(key, cache, archive, model, executable, gates):
    if key == "okx":
        samples = load_market(cache)
        return review(samples, midnight(date(2026,10,12)), midnight(date(2026,12,14)), "OKX",
                      "OKX · 原 63 天", "已用于旧策略研究。不能视为独立检验。", model, executable, gates)
    if key == "first":
        samples, start, end = binance(archive, 2026, range(1,5))
        return review(samples, start, end, "Binance", "币安 · 1 月 3 日至 4 月底",
                      "未参与训练，和此前 OKX 回测日期分开。", model, executable, gates)
    if key == "later":
        samples, _, end = binance(archive, 2026, range(4,12))
        return review(samples, midnight(date(2026,5,1)), end, "Binance", "币安 · 5 至 11 月",
                      "未参与训练，部分日期与 OKX 研究重叠。", model, executable, gates)
    raise ValueError("未知检验区间。")


def report(batches, windows):
    import sklearn
    return dict(venue="Binance / OKX", market="perp", initial=700, primary="model",
                planHash=PLAN, costPlanHash=COST_PLAN, sklearn=sklearn.__version__,
                training=[dict(samples=len(b["rows"]), **{k:v for k,v in b.items() if k != "rows"})
                          for b in batches],
                windows=windows, notes=[
                    "主方案用 2024、2025 年币安数据训练。模型按两侧触发后的净额估值，预测值可能高估收益。",
                    "成本检验、跟随退出和费率重算是查看原始结果后增加的分析。2025 年检验模型只用 2024 年训练。",
                    "默认单边手续费 0.10%，单边滑点 0.05%，另计报价取整和资金费。没有读取账户费率。",
                    "等额持有用两币永续各半，无单笔止损。模拟不计排队、冲击、延迟和强平。",
                    "随机组打乱成交时间，保留币种、方向及相对波幅。间隔至少 65 分钟，未模拟波动聚集。",
                    "受最小成交金额限制时不提供不完整的对照。跟随退出无固定时限，不适用此随机组。"])


def markdown(data):
    w = data["windows"][0]
    p = w["variants"]["pullback"]
    groups = {"扣费后仍盈利": [], "价差为正但扣费后未盈利": [], "价差不为正": []}
    for fill in p["fills"]:
        net = fill["netPnl"]
        gross = net + fill["fees"] + fill["slippage"] - fill["fundingCash"]
        group = "扣费后仍盈利" if net > 0 else "价差为正但扣费后未盈利" if gross > 1e-8 else "价差不为正"
        groups[group].append(net)
    lines = [
        "# 触价入场与交易成本复核", "",
        f"OKX 63 天顺势回踩从 700 U 变成 {p['equity']:.2f} U，共 {p['trades']} 笔。"
        f"其中 {p['grossWins']} 笔在参考价上盈利，{p['erased']} 笔在计入交易成本与资金费后未能保住利润，"
        f"最终净赚的有 {p['wins']} 笔。", "",
        f"按全部成交平均，参考价差 {p['grossPnl']/p['trades']:+.2f} U，手续费 "
        f"{p['fees']/p['trades']:.2f} U，滑点和取整 {p['slippage']/p['trades']:.2f} U，"
        f"净额 {p['perTrade']:+.2f} U。ATR 衡量近期波幅，不能衡量能赚到的平均价差。", "",
        "|顺势回踩的平仓结果|笔数|净额（U）|", "|---|---:|---:|",
        *[f"|{k}|{len(v)}|{sum(v):+.2f}|" for k, v in groups.items()], "",
        "## 成本检验", "",
        "用 2025 年币安历史表现检验各组能否覆盖成本，另要求剔除最大盈利单后仍盈利。"
        "被拦截组在筛选模拟中没有订单，收益为零。下表及实验室保留未筛选的回放，展示每组实际问题。", ""]
    lines.extend(f"- {m['label']}。{m['gate']['reason']}" for m in w["variants"].values())
    for window_data in data["windows"]:
        hold = window_data["hold"]
        lines.extend(["", "## " + window_data["label"] + " · 2026 年", "",
                      window_data["note"] + f"等额持有净额 {hold['netPnl']:+.2f} U，最大回撤 {hold['maxDrawdownPct']:.2f}%。",
                      "", "|方案|平仓|价差|手续费|滑点及取整|资金费|净额|每笔净额|最大回撤|扣除最大盈利单|随机中位数|",
                      "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
        for m in window_data["variants"].values():
            median = f"{m['random']['medianPnl']:+.2f}" if m["random"] else "—"
            avg = f"{m['perTrade']:+.2f}" if m["trades"] else "—"
            lines.append(f"|{m['label']}|{m['trades']}|{m['grossPnl']:+.2f}|{m['fees']:.2f}|{m['slippage']:.2f}|"
                         f"{m['fundingCash']:+.4f}|{m['netPnl']:+.2f}|{avg}|{m['maxDrawdownPct']:.2f}%|"
                         f"{m['withoutBest']:+.2f}|{median}|")
    lines += ["", "## OKX 顺势回踩费率重算", "",
              "每次重新算仓位与账户余额，维持单边 0.05% 滑点，资金费按新仓位结算。"
              "单边 0.05% 采用 [OKX 文档的吃单示例](https://www.okx.com/help/how-to-calculate-the-contract-transaction-fee)。", ""]
    lines.extend(f"- {a['label']}，{a['trades']} 笔，净额 {a['netPnl']:+.2f} U。" for a in p["feeScenarios"])
    lines += ["", "## 限制", "", "各段独立从 700 USDT 开始。不能将不同期间或方案相加。每笔按开平参考价和实际数量复算，"
              "净额等于价差减手续费、减滑点及取整、加资金费。小数显示经四舍五入。", ""]
    lines.extend("- " + n for n in data["notes"])
    return "\n".join(lines) + "\n"


def write(data, directory):
    directory.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    (directory/"entry-study.md").write_text(markdown(data), encoding="utf-8")
    (directory/"entry-study.json").write_text(raw+"\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path, required=True, help="OKX 历史分钟线缓存目录")
    parser.add_argument("--external-dir", type=Path, required=True, help="币安 2024 至 2026 年 11 月归档")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--legacy-python", default=os.getenv("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("需要提供原版 ABU 的 Python 解释器。")
    check_plan()
    exe, archive = args.legacy_python, args.external_dir
    batches = [training(archive, year, exe) for year in (2024, 2025)]
    gates = calibration(archive, batches[0], exe)
    model = fit(batches)
    windows = [window(k, args.cache_dir, archive, model, exe, gates) for k in ("okx", "first", "later")]
    write(report(batches, windows), args.output_dir)


if __name__ == "__main__":
    main()
