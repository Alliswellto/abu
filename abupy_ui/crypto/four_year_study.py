"""Continuous 700 USDT wallets. No resets of positions, cooldowns or indicators in January."""
import argparse
import csv
import json
import math
import os
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from . import execution as ex, execution_study, monthly, opportunity_study, steady_study
from . import stop_study, tactics_study as tactics, timing
from .timing import MINUTE

LABELS = {k: tactics.LABELS[k] for k in ("base", "joint", "pivot", "both")}
LABELS.update(low="同信号限风险 2%", original="仅设保证金上限")
PERIODS = dict(dev=("2021-01-01", "2025-01-01"), recent=("2022-12-14", "2026-12-14"))


def stamp(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()*1000)


def join(markets, origin):
    """Keep the warmup rows of *every* year and rebase all settlement indices."""
    if (not markets or not markets[0].origin <= origin <= markets[0].end or origin % monthly.DAY
            or any(a.end != b.origin for a, b in zip(markets, markets[1:]))):
        raise ValueError("跨年行情有间隔或重叠。")
    coins = {}
    for m in markets:
        if m.coins.keys() != markets[0].coins.keys():
            raise ValueError("跨年币种不一致。")
    for s, first_coin in markets[0].coins.items():
        bars, marks, funding = [], [], {}
        for m in markets:
            coin = m.coins[s]
            length = m.index(m.end)
            if (coin.spec != first_coin.spec or coin.bars.shape != (5, length)
                    or coin.marks.shape != (4, length) or set(coin.funding) != set(range(0, length, 480))):
                raise ValueError("合约规格、价格长度或资金费边界不匹配。")
            offset = (m.origin-origin)//MINUTE
            bars.append(coin.bars[:, max(0, -offset):])
            marks.append(coin.marks[:, max(0, -offset):])
            funding.update({i+offset: v for i, v in coin.funding.items() if i+offset >= 0})
        coins[s] = ex.Coin(np.concatenate(bars, axis=1), np.concatenate(marks, axis=1),
                           funding, first_coin.spec)
    return ex.Market(origin, origin, markets[-1].end, coins)


def indicators(market, executable):
    """Feed one continuous series per symbol and interval to original ABU."""
    data = {}
    for s, coin in market.coins.items():
        for size in (5, 15):
            o, h, low, c, v = coin.bars.reshape(5, -1, size)
            high, bottom, close = h.max(axis=1), low.min(axis=1), c[:, -1]
            vol = np.array([math.fsum(row) for row in v])
            rows = [dict(t=market.stamp(i*size), end=market.stamp((i+1)*size), closed=True,
                         o=float(o[i, 0]), h=float(high[i]), l=float(bottom[i]),
                         c=float(close[i]), v=float(vol[i])) for i in range(len(c))]
            factors = timing.indicators({s: rows}, size*MINUTE, executable)["series"][s]
            if size == 5:
                peer = market.coins["BTC" if s == "ETH" else "ETH"].bars[3, 4::5]
                values = np.array([high, bottom, close, vol, [f["maFast"] for f in factors], peer], float)
            else:
                trend = np.array([[f[k] for f in factors] for k in ("maSlow", "atr")], float)
                data[s] = (values, trend)
            del rows, factors
    return data


def first(trades, target):
    return next((t["exit"] for t in trades if t["balance"] >= target), None)


def evaluate(market, data):
    outputs = {p: {name: {} for name in LABELS} for p in PERIODS}
    for case, lag in (("base", 5), ("allShock", 15)):
        events = {}
        for s, (values, trend) in data.items():
            core = opportunity_study.signals(market.origin, values, trend, lag)["multi"]
            extra = tactics.recoveries(market.origin, values, trend, lag)
            events[s] = [[tactics.annotate(market, s, e) for e in group if e["time"] < market.end]
                         for group in (core, extra)]
        for p, (a, b) in PERIODS.items():
            if market.origin > stamp(a)-7*monthly.DAY or market.end < stamp(b):
                raise ValueError("复核期或预热区间缺少行情。")
            window = replace(market, start=stamp(a), end=stamp(b))
            for name, results in outputs[p].items():
                core_only = name in ("low", "original")
                orders = {s: tactics.combine(*pair, "base" if core_only else name) for s, pair in events.items()}
                policy = steady_study.management(name) if core_only else tactics.policy(name)
                r = stop_study.simulate(window, orders, case, "original", order_policy=policy,
                                        entry_model=tactics.enter)
                results[case] = r
                if "unavailable" in r:
                    continue
                for threshold in (2100, 3000):
                    r["first"+str(threshold)] = first(r["trades"], threshold)
                r["ending"] = float(ex.CAPITAL)+r["net"]
                if (not math.isclose(sum(m["net"] for m in r["months"]), r["net"], abs_tol=1e-7)
                        or not math.isclose(math.fsum(t["net"] for t in r["trades"]), r["net"], abs_tol=1e-7)):
                    raise ValueError("逐笔与逐月净额不符。")
    return dict(periods={p: a+" 至 "+monthly.utc(stamp(b)-1).date().isoformat()
                         for p, (a, b) in PERIODS.items()}, labels=LABELS, results=outputs)


def export(data, output):
    output.mkdir(exist_ok=True, parents=True)
    (output/"four-year.json").write_text(json.dumps(data, allow_nan=False, ensure_ascii=False), encoding="utf8")
    with (output/"four-year-months.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["独立窗口 UTC", "方案", "条件", "月份", "完整月", "月初 U", "月末 U", "净额 U", "收益率 %",
                    "月内回撤 %", "笔数", "开仓天数", "缺失原因"])
        for p, groups in data["results"].items():
            for name, cases in groups.items():
                for case, r in cases.items():
                    for m in r.get("months", [{}]):
                        w.writerow([data["periods"][p], LABELS[name], ex.CASES[case], *[m.get(k) for k in
                                    ("month", "complete", "open", "close", "net", "pct", "dd", "entries", "activeDays")],
                                    r.get("unavailable")])
    with (output/"four-year-trades.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["独立窗口 UTC", "方案", "条件", "币种", "方向", "入场类型", "信号 UTC", "开仓 UTC", "平仓 UTC",
                    "入场价", "持仓量", "初始止损", "目标", "减仓量", "减仓价", "平仓价", "退出原因", "保证金比例 %",
                    "手续费 U", "已含滑点 U", "资金费净收 U", "净额 U", "平仓余额 U"])
        for p, groups in data["results"].items():
            for name, cases in groups.items():
                for case, r in cases.items():
                    for t in r.get("trades", []):
                        w.writerow([data["periods"][p], LABELS[name], ex.CASES[case], t["symbol"],
                                    t["direction"], t["source"],
                                    *[monthly.utc(t[k]).isoformat() for k in ("signal", "entry", "exit")],
                                    *[t[k] for k in ("price", "q", "stop", "target", "partQ", "partPrice",
                                                     "exitPrice", "reason", "marginPct", "fees", "slip",
                                                     "funded", "net", "balance")]])
    if (output/"tactics.json").is_file():
        report = json.loads((output/"tactics.json").read_text(encoding="utf8"))
        compact = {p: {name: {case: {k: v for k, v in r.items() if k != "trades"}
                              for case, r in cases.items()} for name, cases in groups.items()}
                   for p, groups in data["results"].items()}
        tactics.export(dict(report, four=dict(data, results=compact)), output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请指定原版 ABU 运行环境。")
    blocks = [execution_study.load_market(args.external_dir, y) for y in (2020, 2021, 2022, 2023, 2024, 202526)]
    market = join(blocks, stamp("2020-12-01"))
    del blocks
    export(evaluate(market, indicators(market, args.legacy_python)), args.output_dir)


if __name__ == "__main__":
    main()
