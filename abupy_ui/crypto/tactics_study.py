"""Offline entry, exit and frequency comparison using a single USDT wallet."""
import argparse
import csv
import json
import os
from decimal import Decimal as D, ROUND_FLOOR
from pathlib import Path

from . import execution as ex, execution_study, monthly, opportunity_study as opportunities
from . import pivot_study, steady_study, stop_study, trade_path_audit
from .returns_study import CASES, TRAIN, RECENT
from .timing import MINUTE

LABELS = dict(base="原突破 3%", guard="仅收紧止损", full="首个目标全平",
              extra="补充触价", retest="补充等回踩", joint="补充回踩与收紧止损",
              pivot="前方有障碍等回踩", both="核心及补充遇障碍等回踩")
SELECTED = "joint"


def recoveries(origin, values, trend, lag):
    """Same multi-window impulse, with the peer leading and own 48h return lagging."""
    return opportunities.signals(origin, values, trend, lag-5, recovery_only=True)["recovery"]


def combine(core, extra, name):
    if name not in LABELS:
        raise ValueError("未知交易方案。")
    orders = {e["time"]: dict(e, pullback=name in ("pivot", "both") and e.get("obstacle", False))
              for e in core}
    if name in ("extra", "retest", "joint", "both"):
        for e in extra:
            wait = name in ("retest", "joint") or (name == "both" and e["obstacle"])
            orders.setdefault(e["time"], dict(e, pullback=wait))
    return sorted(orders.values(), key=lambda e: e["time"])


def enter(coin, event, hit, rule, delayed, end):
    """Reserve the wallet from trigger through fill or expiry. No intrabar retests."""
    if not event["pullback"]:
        return ex._entry(coin, event, hit, rule, delayed, end)
    side = ex.engine.SIGNS[event["direction"]]
    tick = coin.spec["tickSz"]
    raw = side*D(str(event["level"])) - D(str(event["atr"]))/3
    level = (raw/tick).to_integral_value(rounding=ROUND_FLOOR)*tick
    through = float(level-tick)
    o, h, low, _, v = coin.bars
    adverse = low if side > 0 else h
    first = hit+1+int(delayed)
    until = min(first+15, end)
    for i in range(first, until):
        if v[i] > 0 and side*adverse[i] <= through:
            return i, float(side*min(float(level), side*o[i])), i+1
    return None, None, until


def policy(name):
    opt = ex.Management(reinvest=True, quarters=4 if name == "full" else 2,
                        stop_mode="close5" if name in ("guard", "joint") else "atr")

    def plan(symbol, event):
        duration = 72 if (symbol, event["direction"]) == ("ETH", "short") else 24
        return duration*60, opt, D(".03") if event["source"] == "breakout" else D(".015")
    return plan


def annotate(market, symbol, event):
    i = market.index(event["time"])
    side = ex.engine.SIGNS[event["direction"]]
    level = event["level"]
    _, pivot = pivot_study.levels(market, symbol, event, i, level, 15)
    obstacle = pivot is not None and side*(pivot.price-level) < max(3*event["atr"], .009*level)
    return dict(event, obstacle=bool(obstacle))


def evaluate(market, data):
    results = {k: {} for k in LABELS}
    for lag in (5, 15):
        books = {}
        for symbol, (values, trend) in data.items():
            core = opportunities.signals(market.origin, values, trend, lag)["multi"]
            extra = recoveries(market.origin, values, trend, lag)
            books[symbol] = [[annotate(market, symbol, e) for e in events] for events in (core, extra)]
        for name, runs in results.items():
            orders = {s: combine(*pair, name) for s, pair in books.items()}
            lookup = {(s, e["time"]): e for s, events in orders.items() for e in events}
            for case in CASES:
                if (case in ("allShock", "late")) != (lag == 15):
                    continue
                r = stop_study.simulate(market, orders, case, "original",
                                        order_policy=policy(name), entry_model=enter)
                runs[case] = r
                if "unavailable" in r:
                    continue
                for t in r["trades"]:
                    event = lookup[t["symbol"], t["signal"]]
                    t.update(pullback=event["pullback"], obstacle=event["obstacle"],
                             trigger=event["level"])
                calendar = opportunities.calendar(r["trades"], market.start, market.end)
                r.update(zeroDays=calendar["zero"], multipleDays=calendar["multiple"])
                ref = results["base"][case]
                if "unavailable" not in ref:
                    r["compare"] = steady_study.compare(r, ref)
    return results


def candles(market, t):
    """UTC five-minute chart. Last bar stops at the actual exit."""
    coin = market.coins[t["symbol"]]
    first = max(0, market.index(t["entry"])//5*5-60)
    last = market.index(t["exit"])
    rows = []
    for i in range(first, last, 5):
        o, h, low, c, _ = coin.bars[:, i:min(last, i+5)]
        rows.append([market.stamp(i), float(o[0]), float(h.max()), float(low.min()), float(c[-1])])
    return rows


def report(market, results):
    base = results["base"]
    trades = base["base"]["trades"]
    return dict(selected=SELECTED, labels=LABELS, cases={k: ex.CASES[k] for k in CASES},
                assessment=steady_study.assess(results[SELECTED], base), results=results,
                audit=trade_path_audit.audit(market, trades), bars=[candles(market, t) for t in trades])


def export(data, output):
    output.mkdir(exist_ok=True, parents=True)
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    (output/"tactics.json").write_text(raw, encoding="utf-8")
    template = Path(__file__).with_name("tactics_template.html").read_text(encoding="utf-8")
    (output/"tactics.html").write_text(template.replace("__TACTICS__", raw.replace("<", r"\u003c")),
                                       encoding="utf-8")
    with (output/"tactics.csv").open("w", encoding="utf-8-sig", newline="") as f, \
            (output/"tactics-trades.csv").open("w", encoding="utf-8-sig", newline="") as g:
        summary, ledger = csv.writer(f), csv.writer(g)
        summary.writerow(["方案", "情景", "笔数", "日均", "无开仓天数", "多次开仓天数", "盈利笔数", "净额 U",
                          "最大回撤 %", "盈利完整月", "完整月收益率中位数 %", "强平", "去最佳五笔 U", "缺失原因",
                          "补充笔数", "补充净额 U", "补充去最佳三笔 U", "相对基准增量 U"])
        ledger.writerow(["方案", "情景", "币种", "方向", "来源", "遇到障碍", "等待回踩", "信号 UTC", "触价 UTC",
                         "入场 UTC", "出场 UTC", "触发价", "成交价", "合约数量", "初始止损", "第一目标", "减仓数量",
                         "减仓价", "退出价", "退出原因", "手续费 U", "已含滑点 U", "资金费净收 U", "净额 U", "余额 U"])
        for name, cases in data["results"].items():
            for case, r in cases.items():
                heading = [LABELS[name], ex.CASES[case]]
                summary.writerow([*heading, *[r.get(k) for k in ("n", "daily", "zeroDays", "multipleDays",
                                  "wins", "net", "dd", "positive", "medianMonth", "liquidations", "w5", "unavailable")],
                                  *[r.get("compare", {}).get(k) for k in ("extraN", "extraNet", "extraW3", "deltaNet")]])
                for t in r.get("trades", []):
                    ledger.writerow([*heading, *[t[k] for k in ("symbol", "direction", "source", "obstacle", "pullback")],
                                     *[monthly.utc(t[k]).isoformat() for k in ("signal", "hit", "entry", "exit")],
                                     *[t[k] for k in ("trigger", "price", "q", "stop", "target", "partQ", "partPrice",
                                                      "exitPrice", "reason", "fees", "slip", "funded", "net", "balance")]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请指定 ABU 原版指标解释器。")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for year in (*TRAIN, RECENT):
        market, data = execution_study.load(args.external_dir, year, args.legacy_python,
                                            build_books=steady_study.aligned)
        results = evaluate(market, data)
        if year == RECENT:
            data = report(market, results)
            export(data, args.output_dir)
            print(data["assessment"])
        else:
            (args.output_dir/f"tactics-{year}.json").write_text(
                json.dumps(results, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        del market, data, results


if __name__ == "__main__":
    main()
