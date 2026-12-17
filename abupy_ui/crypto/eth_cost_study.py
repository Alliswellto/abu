"""ETH fee attribution, independent repricing and out-of-time execution comparisons."""
import argparse
import csv
import json
import math
import os
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import numpy as np

from . import eth_box_study as box, eth_forward_study as forward, eth_turnover_study as turnover
from . import execution as ex, execution_study, four_year_study as four, monthly
from . import spot_pressure_study, stop_study

RATES = dict(half=ex.Costs(ex.engine.FEE_RATE/2, ex.engine.SLIP_RATE/2),
             noFee=ex.Costs(D(0), ex.engine.SLIP_RATE),
             noSlip=ex.Costs(ex.engine.FEE_RATE, D(0)), zero=ex.Costs(D(0), D(0)))
LABELS = dict(runner="突破留仓", session="时段突破", half="时段 · 费滑减半", noFee="时段 · 零手续费",
              noSlip="时段 · 零滑点", zero="时段 · 费滑归零", protect60="时段 · 0.6% 减半",
              protect90="时段 · 0.9% 减半", limitRetry="留仓 · 穿一档", queueRetry="留仓 · 穿 5 基点",
              admit30="留仓加时段 · 30 天", admit60="留仓加时段 · 60 天", admit90="留仓加时段 · 90 天")


def attribute(w, trade):
    """After closing only. Never include intraminute highs/lows or post-exit moves."""
    t = trade
    start = w.index(t["entry"])
    end = w.index(t["exit"]) - (not t["reason"].endswith("_gap"))
    closes = w.coins["ETH"].bars[3, start:end]
    side = ex.engine.SIGNS[t["direction"]]
    change = side * (closes / t["reference"] - 1) * 10000
    cost = t["fees"] + t["slip"] - t["funded"]
    gross = t["net"] + cost
    size = t["q"] * t["reference"]
    outcome = "win" if t["net"] > 0 else "costFlip" if gross > 0 else "grossLoss"
    return dict(gross=gross, costs=cost, grossBp=gross*10000/size, costBp=cost*10000/size,
                bestBp=float(change.max(initial=0)), outcome=outcome)


def admit(stamp, trades, days):
    """Use only prior closes from the independent session wallet, trim its best trade."""
    # box.past returns the sample count after trimming one trade.
    n, growth = box.past(stamp, trades, days, trim=1)
    return n >= 19 and growth is not None and growth > 0


def _targets(event, ref, bp):
    side = ex.engine.SIGNS[event["direction"]]
    px = D(str(ref))
    distance = max(3*D(str(event["atr"])), px*D(".009"))
    return px - side*distance, px + side*px*bp/10000


def _paired(w, orders, trades):
    """Change only partial exit timing. Never feed hypothetical P&L to the next order."""
    events = {e["time"]:e for e in orders}
    balance = ex.CAPITAL
    for t in trades:
        event = events[t["signal"]]
        hold, settings, risk = turnover._policy("ETH", event)
        for bp in (0, 60, 90):
            levels = _targets(event, t["reference"], bp) if bp else None
            replay = ex._trade(w, "ETH", event, w.index(t["hit"]), w.index(t["entry"]), t["reference"],
                               balance, float(balance), ex.engine.FEE_RATE, "floor", hold, risk, settings,
                               levels=levels)
            if not replay or replay[0]["stop"] != t["stop"] or float(replay[0]["q"]) != t["q"]:
                raise ValueError("减仓对照改变了原仓量或止损。")
            alt = replay[0]
            if bp:
                t[f"net{bp}"] = float(alt["net"])
            else:
                if alt["exit"] != t["exit"] or float(alt["net"]) != t["net"]:
                    raise ValueError("原成交无法逐笔复现。")
                actual = alt["balance"]
        balance = actual


def _run(w, orders, case, name):
    def policy(symbol, event):
        hold, settings, risk = turnover._policy(symbol, event)
        if name in ("limitRetry", "queueRetry") and event["source"] == "breakout":
            settings = replace(settings, take_profit=name)
        return hold, settings, risk

    def levels(symbol, event, i, ref, fee):
        ok, targets = forward._filter(symbol, event, i, ref, fee)
        if ok and name in ("protect60", "protect90"):
            targets = _targets(event, ref, 60 if name == "protect60" else 90)
        return ok, targets

    r = stop_study.simulate(w, {"ETH":orders}, case, "original", entry_levels=levels,
                            order_policy=policy, costs=RATES.get(name))
    if "unavailable" in r:
        return r
    spot_pressure_study._costs(r)
    trades = r["trades"]
    if not math.isclose(r["net"], math.fsum(m["net"] for m in r["months"]), abs_tol=1e-7):
        raise ValueError("扣费后净额与逐月账本不一致。")
    for t in trades:
        t.update(attribute(w, t))
    if case == "base" and name == "session":
        _paired(w, orders, trades)
    size = math.fsum(t["q"] * t["reference"] for t in trades)
    cost = r["fees"] + r["slip"] - r["funded"]
    r.update(notional=size, costs=cost,
             grossBp=r["gross"]*10000/size if size else None,
             costBp=cost*10000/size if size else None,
             netBp=r["net"]*10000/size if size else None,
             activeDays=len({t["entry"]//monthly.DAY for t in trades}),
             noGrossN=sum(t["outcome"] == "grossLoss" for t in trades),
             costFlip=sum(t["outcome"] == "costFlip" for t in trades),
             lostAfter60=sum(t["net"] < 0 and t["bestBp"] >= 60 for t in trades),
             reductions=sum(t["partAt"] is not None for t in trades),
             fallback=sum(bool(t.get("fallback")) for t in trades))
    return r


def evaluate(market, data):
    values, trend = data["ETH"]
    if any(not np.array_equal(values[row], market.coins[s].bars[3,4::5])
           for row,s in ((2,"ETH"), (5,"BTC"))):
        raise ValueError("5 分钟参照行情未对齐。")
    windows = {}
    for key, (start,end) in box.SPANS.items():
        w = replace(market, start=four.stamp(start), end=four.stamp(end))
        if w.end > market.end or w.index(w.start) < 8*1440:
            raise ValueError("回放历史或预热区间不足。")
        n = w.index(w.end)
        high, low = w.coins["ETH"].bars[1:3, w.index(w.start):n].reshape(2, -1, 1440)
        ranges = high.max(axis=1)/low.min(axis=1)-1
        results = {name:{} for name in LABELS}
        for lag in (5, 15):
            orders = turnover.session(w, values[:,:n//5], trend[:,:n//15], lag)
            for case, _, books in forward.cases(w, values, trend, lag, runner=True):
                core = books["runner"]
                for name in ("runner", "limitRetry", "queueRetry"):
                    results[name][case] = _run(w, core, case, name)
                for name in ("session", "protect60", "protect90"):
                    results[name][case] = _run(w, orders, case, name)
                if case == "base":
                    for name in RATES:
                        results[name][case] = _run(w, orders, case, name)
                shadow = results["session"][case]
                for days in (30, 60, 90):
                    name = f"admit{days}"
                    if "unavailable" in shadow:
                        results[name][case] = dict(unavailable=shadow["unavailable"])
                        continue
                    extra = [e for e in orders if admit(e["time"], shadow["trades"], days)]
                    results[name][case] = _run(w, box.combine(core, extra), case, name)
        windows[key] = dict(start=start, end=end, days=len(ranges),
                            rangeAbove30=int((ranges > .003).sum()), results=results)
    return dict(windows=windows, labels=LABELS)


def export(data, path):
    path.mkdir(parents=True, exist_ok=True)
    summary = {}
    with (path/"eth-cost-summary.csv").open("w", newline="", encoding="utf-8-sig") as f, \
            (path/"eth-cost-trades.csv").open("w", newline="", encoding="utf-8-sig") as g:
        rows, details = csv.writer(f), csv.writer(g)
        fields = ("n","activeDays","wins","notional","gross","fees","slip","funded","costs","net","dd",
                  "liquidations","reductions","fallback","noGrossN","costFlip","lostAfter60",
                  "grossBp","costBp","netBp")
        rows.writerow(["区间","方案","成交条件","成交数","开仓天数","净赢笔数","累计开仓参考名义金额 U","毛价差 U",
                       "手续费 U","滑点及取整 U","资金费收支 U","总成本 U","净额 U","最大回撤 %","强平数",
                       "减仓数","补救市价数","无毛利且未赢","毛利被成本抵消","曾有 60 基点仍净亏",
                       "加权毛价差 bp","加权成本 bp","加权净额 bp","无效原因"])
        details.writerow(["区间","方案","开仓 UTC","平仓 UTC","方向","原因","参考价","数量 ETH","毛价差 U",
                          "手续费 U","滑点及取整 U","资金费收支 U","净额 U","毛价差 bp","成本 bp",
                          "离场前最大顺向收盘 bp","分类","固定仓量 0.6% 减半净额 U","固定仓量 0.9% 减半净额 U"])
        for key, w in data["windows"].items():
            out = {k:v for k,v in w.items() if k != "results"}
            summary[key] = dict(out, results={})
            for name, cases in w["results"].items():
                result = summary[key]["results"][name] = {}
                for case, r in cases.items():
                    result[case] = {k:v for k,v in r.items() if k not in ("trades","drawdown")}
                    rows.writerow([key, LABELS[name], ex.CASES[case]] + [r.get(k) for k in fields]
                                  + [r.get("unavailable")])
                    if case != "base" or name not in ("runner","session"):
                        continue
                    for t in r.get("trades", []):
                        details.writerow([key, LABELS[name], monthly.utc(t["entry"]).isoformat(),
                                          monthly.utc(t["exit"]).isoformat()] + [t.get(k) for k in
                                         ("direction","reason","reference","q","gross","fees","slip","funded",
                                          "net","grossBp","costBp","bestBp","outcome","net60","net90")])
    (path/"eth-cost-summary.json").write_text(json.dumps(dict(windows=summary, labels=LABELS),
                                                         ensure_ascii=False, allow_nan=False), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", required=True, type=Path)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("需要 ABU 解释器。")
    market = four.join([execution_study.load_market(args.external_dir, y)
                        for y in (2020,2021,2022,2023,2024,202526)], four.stamp("2020-12-01"))
    export(evaluate(market, four.indicators(market, args.legacy_python)), args.output_dir)


if __name__ == "__main__":
    main()
