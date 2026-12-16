"""Compare BTC/ETH breakout wallets and separately test spot taker flow after shocks."""
import argparse
import csv
import json
import math
import os
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import numpy as np

from . import execution as ex, execution_study, four_year_study as four, monthly
from . import opportunity_study, portfolio_replay, steady_study, stop_study
from .paper import TRADE_SYMBOLS
from .returns_study import CASES
from .timing import FIVE, MINUTE

SPANS = {"dev": ("2021-01-01", "2025-01-01"), "review": ("2025-01-03", "2026-12-14")}
HORIZONS = (15, 60, 240, 1440)
LABELS = {"base": "原突破 3%", "event": "单独做现货方向", "mix": "原突破加现货方向", "reduce": "现货逆向时降低原风险"}
SOURCES = {"aligned": "同向顺势", "opposed": "异向反转"}
MAIN = 240
PER_DAY = 96
CAP = steady_study.management("cap")
FOCUS = {"eth": "仅 ETH", "btc": "仅 BTC", "shared": "BTC、ETH 择一", "dual": "BTC、ETH 最多同持两币"}


def limits(absolute):
    """One threshold per UTC day from the preceding 30 *complete* days only."""
    if len(absolute) % PER_DAY:
        raise ValueError("分位数需要整日的 15 分钟变化。")
    out = np.full(len(absolute), np.nan)
    for start in range(30*PER_DAY, len(absolute), PER_DAY):
        past = absolute[start-30*PER_DAY:start]
        if np.isfinite(past).all():
            out[start:start+PER_DAY] = np.quantile(past, .99)
    return out


def flow(blocks):
    """Last axis is three closed five-minute buckets in base currency."""
    total, buy = blocks[1], blocks[2]
    valid = (np.isfinite(blocks).all(axis=(0, -1)) & (blocks[0] > 0).all(axis=-1)
             & (total > 0).all(axis=-1) & ((buy >= 0) & (buy <= total)).all(axis=-1))
    return np.where(valid, 2*buy.sum(axis=-1)/np.where(valid, total.sum(axis=-1), 1)-1, np.nan)


def events(origin, spot, perp, atr):
    if (origin % monthly.DAY or spot.shape != perp.shape or perp.shape != (3, 3*len(atr))):
        raise ValueError("现货、永续与 ABU 指标不在同一 UTC 时间轴。")
    close = perp[0, 2::3]
    change = np.r_[np.nan, close[1:]/close[:-1]-1.]
    cutoff = limits(np.abs(change))
    cash = flow(spot.reshape(3, -1, 3))
    future = flow(perp.reshape(3, -1, 3))
    valid = ((np.abs(change) >= cutoff) & (change*future > 0) & np.isfinite(cash) & (cash != 0)
             & np.isfinite(atr) & (atr > 0))
    result = []
    for i in np.flatnonzero(valid):
        result.append(dict(time=origin+(int(i)+1)*3*FIVE, price=float(close[i]), atr=float(atr[i]),
                           direction="long" if cash[i] > 0 else "short", score=1,
                           source="aligned" if cash[i]*change[i] > 0 else "opposed",
                           move=float(change[i]), threshold=float(cutoff[i]),
                           spotFlow=float(cash[i]), perpFlow=float(future[i])))
    return result


def schedule(event, stress):
    # The replay itself adds one more execution minute under allShock.
    return dict(event, marketAt=event["time"]+(11 if stress else 1)*MINUTE)


def against(origin, spot, event, lag):
    stop = (event["time"]-origin)//FIVE - lag//5
    if not 3 <= stop <= spot.shape[1]:
        return False
    net = flow(spot[:, stop-3:stop])
    return bool(np.isfinite(net) and ex.engine.SIGNS[event["direction"]]*net < 0)


def outcome(coin, start, hold, side):
    """One unit, unconstrained price diagnostic. All rates are bp of raw entry notional."""
    last = start+hold-1
    if start < 0 or hold < 1 or last >= coin.bars.shape[1] or side not in (-1, 1):
        raise ValueError("无效的诊断时间或方向。")
    if coin.bars[4, start] <= 0 or coin.bars[4, last] <= 0:
        return None
    p, q = D(str(coin.bars[0, start])), D(str(coin.bars[3, last]))
    tick = coin.spec["tickSz"]
    entry = ex.engine._fill_price(p, side > 0, tick)
    exit_price = ex.engine._fill_price(q, side < 0, tick)
    funded = D(0)
    for z in range((start//480+1)*480, last+1, 480):
        if z not in coin.funding or not coin.funding[z].is_finite():
            raise ValueError("缺少诊断窗口内的资金费。")
        funded -= side*coin.funding[z]
    fee = (entry+exit_price)*ex.engine.FEE_RATE
    gross, filled = side*(q-p), side*(exit_price-entry)
    return {k: float(10000*v/p) for k, v in dict(gross=gross, fee=fee, slip=gross-filled,
                                                  funding=funded, net=filled-fee+funded).items()}


def measurements(market, signals):
    """Use the same events for all three directional choices. No bankroll is implied."""
    rows = []
    for symbol, group in signals.items():
        coin = market.coins[symbol]
        for e in group:
            if not market.start <= e["time"] < market.end:
                continue
            start = market.index(e["time"])+1
            trend = 1 if e["move"] > 0 else -1
            for hold in HORIZONS:
                if market.stamp(start+hold) > market.end:
                    continue
                follow = outcome(coin, start, hold, trend)
                fade = outcome(coin, start, hold, -trend)
                if follow is None or fade is None:
                    continue
                chosen = follow if e["source"] == "aligned" else fade
                rows.append(dict(e, **chosen, symbol=symbol, hold=hold, entry=market.stamp(start),
                                 month=monthly.utc(e["time"]).strftime("%Y-%m"),
                                 follow=follow["net"], fade=fade["net"]))
    return rows


def summarize(rows, months):
    if not rows:
        return dict(n=0)
    stats = {k: math.fsum(r[k] for r in rows)/len(rows)
             for k in ("gross", "slip", "fee", "funding", "net", "follow", "fade")}
    # Paired calendar-month block bootstrap. Empty months have zero weight.
    sums = np.zeros((len(months), 4))
    index = {k: i for i, k in enumerate(months)}
    for r in rows:
        sums[index[r["month"]]] += (1, r["net"], r["net"]-r["follow"], r["net"]-r["fade"])
    generator = np.random.default_rng(16122026)
    weights = generator.multinomial(len(months), np.full(len(months), 1/len(months)), size=4000)
    totals = weights@sums
    samples = totals[totals[:, 0] > 0]
    intervals = np.quantile(samples[:, 1:]/samples[:, :1], [.025, .975], axis=0).T
    return dict(stats, n=len(rows), wins=sum(r["net"] > 0 for r in rows),
                interval=intervals[0].tolist(), vsFollow=intervals[1].tolist(), vsFade=intervals[2].tolist())


def diagnostics(rows, start, end):
    months = [m["month"] for m in monthly.periods(start, end)]
    output = {}
    for hold in HORIZONS:
        window = [r for r in rows if r["hold"] == hold]
        pieces = dict(all=window)
        for source in SOURCES:
            pieces[source] = [r for r in window if r["source"] == source]
        for symbol in ("BTC", "ETH"):
            pieces[symbol] = [r for r in window if r["symbol"] == symbol]
        output[str(hold)] = {k: summarize(g, months) for k, g in pieces.items()}
    return output


def policy(symbol, event):
    if event["source"] in SOURCES:
        return MAIN, steady_study.SETTINGS, D(".015")
    duration, settings, budget = CAP(symbol, event)
    return duration, settings, D(".015") if event.get("reduce") else budget


def _require_pair(*inputs):
    if any(set(group) != set(TRADE_SYMBOLS) for group in inputs):
        raise ValueError("对照研究只接受 BTC 和 ETH 两组数据。")


def _costs(row):
    if "unavailable" in row:
        return
    trades = row["trades"]
    row["gross"] = math.fsum(t["net"]+t["slip"]+t["fees"]-t["funded"] for t in trades)
    for field in ("fees", "slip", "funded"):
        row[field] = math.fsum(t[field] for t in trades)
    if not math.isclose(row["net"], row["gross"]-row["fees"]-row["slip"]+row["funded"], abs_tol=1e-7):
        raise ValueError("成本与扣费净额不符。")


def focus_accounts(market, book, case):
    """Filter orders before allocation. The peer still supplies the trend reference."""
    _require_pair(market.coins, book)
    accounts = {}
    for name in FOCUS:
        symbols = (name.upper(),) if name in ("eth", "btc") else TRADE_SYMBOLS
        orders = {s: book[s] for s in symbols}
        r = portfolio_replay.simulate(market, orders, case, CAP, max_symbols=2 if name == "dual" else 1)
        accounts[name] = r
        if "unavailable" in r:
            continue
        _costs(r)
        r["bySide"] = {}
        for side in ("long", "short"):
            amounts = [t["net"] for t in r["trades"] if t["direction"] == side]
            r["bySide"][side] = dict(n=len(amounts), wins=sum(v > 0 for v in amounts), net=math.fsum(amounts))
    return accounts


def simulate(market, data, signals, flows):
    _require_pair(market.coins, data, signals, flows)
    results = {k: {} for k in LABELS}
    focus = {k: {} for k in FOCUS}
    for lag in (5, 15):
        books = {k: {} for k in LABELS}
        for s in TRADE_SYMBOLS:
            core = opportunity_study.signals(market.origin, *data[s], lag)["multi"]
            additions = [schedule(e, lag == 15) for e in signals[s]]
            books["base"][s] = core
            books["event"][s] = additions
            books["mix"][s] = core+additions
            books["reduce"][s] = [dict(e, reduce=against(market.origin, flows[s][0], e, lag)) for e in core]
        for case in CASES:
            if (case in ("late", "allShock")) != (lag == 15):
                continue
            for name, r in focus_accounts(market, books["base"], case).items():
                focus[name][case] = r
            for name, book in books.items():
                r = stop_study.simulate(market, book, case, "original", order_policy=policy)
                results[name][case] = r
                _costs(r)
                if name == "mix" and "unavailable" not in r and "unavailable" not in results["base"][case]:
                    r["compare"] = steady_study.compare(r, results["base"][case])
    return results, focus


def evaluate(market, data, flows):
    _require_pair(market.coins, data, flows)
    signals, coverage = {}, {}
    for s, (spot, perp) in flows.items():
        peer = "BTC" if s == "ETH" else "ETH"
        if not np.array_equal(data[s][0][5], market.coins[peer].bars[3, 4::5]):
            raise ValueError(f"{s} 趋势参照与同期 {peer} 五分钟收盘价不符。")
        if not np.array_equal(perp[0], market.coins[s].bars[3, 4::5]):
            raise ValueError("永续数据与回放分钟成交价不一致。")
        if not np.allclose(perp[1], data[s][0][3], rtol=1e-11, atol=1e-9):
            raise ValueError("永续成交量与回放不一致。")
        signals[s] = events(market.origin, spot, perp, data[s][1][1])
        coverage[s] = dict(bars=spot.shape[1], missing=int(np.isnan(spot[0]).sum()),
                           zero=int((spot[1] == 0).sum()))
    result = dict(labels=LABELS, coverage=coverage, windows={})
    passed = []
    for key, (a, b) in SPANS.items():
        window = replace(market, start=four.stamp(a), end=four.stamp(b))
        rows = measurements(window, signals)
        stats = diagnostics(rows, window.start, window.end)
        accounts, focus = simulate(window, data, signals, flows)
        check = steady_study.assess(accounts["mix"], accounts["base"])
        main = stats[str(MAIN)]["all"]
        edge = main["n"] > 0 and main["net"] > max(0, main["follow"], main["fade"])
        result["windows"][key] = dict(start=a, end=b, events=rows, stats=stats, accounts=accounts, focus=focus,
                                       edge=edge, assessment=check)
        passed.append(edge and check["eligible"])
    result["eligible"] = all(passed)
    return result


def fixed_returns(market, trades):
    """Measure direction on the account's filled signals, independent of their realized exits."""
    months = [m["month"] for m in monthly.periods(market.start, market.end)]
    stats = {}
    for hold in HORIZONS:
        rows = []
        for t in trades:
            stamp = t["entry"]+MINUTE
            if stamp+hold*MINUTE > market.end:
                continue
            coin = market.coins[t["symbol"]]
            side = ex.engine.SIGNS[t["direction"]]
            value = outcome(coin, market.index(stamp), hold, side)
            opposite = outcome(coin, market.index(stamp), hold, -side)
            if value is not None and opposite is not None:
                rows.append(dict(value, follow=value["net"], fade=opposite["net"],
                                 month=monthly.utc(stamp).strftime("%Y-%m")))
        summary = summarize(rows, months)
        trimmed = sorted(r["net"] for r in rows)[:-5]
        summary["exTop5"] = math.fsum(trimmed)/len(trimmed) if trimmed else None
        stats[str(hold)] = summary
    return stats


def compact(node):
    """Leave ledger and repeated event rows out of the interactive file."""
    if isinstance(node, dict):
        return {k: compact(v) for k, v in node.items() if k not in ("events", "trades")}
    return node


def add_diagnostics(data, market):
    for group in data["windows"].values():
        window = replace(market, start=four.stamp(group["start"]), end=four.stamp(group["end"]))
        group["core"] = fixed_returns(window, group["accounts"]["base"]["base"]["trades"])
        rows = [r for r in group["events"] if r["hold"] == MAIN]
        amounts = sorted(r["gross"] for r in rows)
        group["concentration"] = dict(stamps=len({r["time"] for r in rows}),
                                      days=len({r["time"]//monthly.DAY for r in rows}),
                                      exTop3=math.fsum(amounts[:-3])/(len(rows)-3) if len(rows)>3 else None)


def export(data, out):
    out.mkdir(exist_ok=True, parents=True)
    (out/"pressure.json").write_text(json.dumps(data, allow_nan=False, ensure_ascii=False), encoding="utf8")
    text = json.dumps(compact(data), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    template = Path(__file__).with_name("spot_pressure_template.html").read_text(encoding="utf8")
    (out/"pressure.html").write_text(template.replace("__PRESSURE__", text.replace("<", r"\u003c")), encoding="utf8")
    with (out/"pressure-events.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["分段", "信号 UTC", "币种", "持有分钟", "策略", "方向", "15分钟涨跌幅", "绝对变化门槛",
                         "现货主动净量占比", "永续主动净量占比", "毛价差 bp", "手续费 bp", "滑点 bp", "资金费净收 bp",
                         "净价差 bp", "固定顺势净额 bp", "固定逆势净额 bp"])
        for key, group in data["windows"].items():
            for r in group["events"]:
                writer.writerow([key, monthly.utc(r["time"]).isoformat(), r["symbol"], r["hold"], SOURCES[r["source"]],
                                 *[r[k] for k in ("direction", "move", "threshold", "spotFlow", "perpFlow", "gross",
                                                  "fee", "slip", "funding", "net", "follow", "fade")]])
    with (out/"pressure-trades.csv").open("w", encoding="utf-8-sig", newline="") as f, \
            (out/"pressure-months.csv").open("w", encoding="utf-8-sig", newline="") as g, \
            (out/"eth-trades.csv").open("w", encoding="utf-8-sig", newline="") as h:
        trades, months, eth = csv.writer(f), csv.writer(g), csv.writer(h)
        header = ["分段", "方案", "条件", "信号 UTC", "入场 UTC", "离场 UTC", "币种", "方向", "来源", "数量",
                  "入场价", "初始止损价", "首个止盈目标价", "离场价", "减仓量", "减仓价", "退出原因", "手续费 U",
                  "已含滑点 U", "资金费净收 U", "扣费净额 U", "已平仓累计余额 U", "减仓 UTC", "开仓前权益 U",
                  "开仓时已持币种", "开仓后同时持币数", "开仓合计保证金 %", "开仓合计计划风险 %"]
        trades.writerow(header)
        eth.writerow(header)
        months.writerow(["分段", "方案", "条件", "月份", "完整月", "开仓数", "月初 U", "月末 U", "月净额 U",
                         "月收益率 %", "月内回撤 %", "缺失原因"])
        for key, window in data["windows"].items():
            for name, runs in window["focus"].items():
                for case, row in runs.items():
                    label = [key, FOCUS[name], ex.CASES[case]]
                    for t in row.get("trades", []):
                        record = [
                            *label, *[monthly.utc(t[k]).isoformat() for k in ("signal", "entry", "exit")],
                            *[t[k] for k in ("symbol", "direction", "source", "q", "price", "stop", "target",
                                             "exitPrice", "partQ", "partPrice", "reason", "fees", "slip",
                                             "funded", "net", "balance")],
                            monthly.utc(t["partAt"]).isoformat() if t.get("partAt") else None,
                            *[t[k] for k in ("equity", "otherSymbol", "concurrent", "combinedMarginPct",
                                             "combinedRiskPct")]]
                        trades.writerow(record)
                        if (key, name, case) == ("review", "eth", "base"):
                            eth.writerow(record)
                    for m in row.get("months", [{}]):
                        months.writerow([*label, *[m.get(k) for k in ("month", "complete", "entries", "open", "close",
                                                                      "net", "pct", "dd")], row.get("unavailable")])


def main():
    from . import spot_flow_archive
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("external", "spot", "output"):
        parser.add_argument("--"+key+"-dir", type=Path, required=True)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请指定原版 ABU 解释器。")
    markets = [execution_study.load_market(args.external_dir, y) for y in (2020, 2021, 2022, 2023, 2024, 202526)]
    market = four.join(markets, four.stamp("2020-12-01"))
    del markets
    flows = {s: spot_flow_archive.load(args.spot_dir, args.external_dir, s, market.origin, market.end)
             for s in market.coins}
    data = evaluate(market, four.indicators(market, args.legacy_python), flows)
    add_diagnostics(data, market)
    del flows
    export(data, args.output_dir)
    print(args.output_dir/"pressure.html")


if __name__ == "__main__":
    main()
