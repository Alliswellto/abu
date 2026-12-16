"""Post-trade statistics for a continuous single-position futures wallet."""
import csv
import json
import math
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path
from statistics import fmean, median

import numpy as np

from . import execution as ex
from .timing import MINUTE

DAY = 1440*MINUTE


def utc(stamp):
    return datetime.fromtimestamp(stamp/1000, timezone.utc)


def periods(start, end):
    if start % DAY or end % DAY or start >= end:
        raise ValueError("月报需要完整的 UTC 自然日。")
    while start < end:
        dt = utc(start)
        next_month = dt.replace(year=dt.year + (dt.month == 12), month=dt.month % 12 + 1, day=1)
        boundary = int(next_month.timestamp()*1000)
        stop = min(boundary, end)
        yield dict(month=dt.strftime("%Y-%m"), start=start, end=stop, days=(stop-start)//DAY,
                   complete=dt.day == 1 and boundary == stop, liquidations=0)
        start = stop


def position(t):
    """Per-entry measures for this 10x replay. Slippage is already in the fills."""
    notional = t["q"] * t["price"]
    margin = notional / 10
    equity = t["balance"] - t["net"]
    gross = t["net"] + t["fees"] + t["slip"] - t["funded"]
    return dict(t, equity=equity, notional=notional, margin=margin, marginPct=100*margin/equity,
                accountPct=100*t["net"]/equity, roe=100*t["net"]/margin, gross=gross)


class Tracker:
    """Consume the engine's actual equity path, including fees and funding."""

    def __init__(self, market):
        self.market = market
        self.months = list(periods(market.start, market.end))
        self.paths = [[] for _ in self.months]
        self.nearest = None
        self.count = 0
        self.hits = []

    def touch(self, stamp, block):
        self.hits.append((stamp, block))

    def flow(self, orders, trades, start, end):
        # Attribute a delayed entry to its touch here, even across a month end.
        hits = [(t, block) for t, block in self.hits if start <= t < end]
        signals = sum(start <= e["time"] < end for group in orders.values() for e in group)
        filled = sum(start <= t["hit"] < end for t in trades)
        busy = sum(block == "busy" for _, block in hits)
        cooldown = sum(block == "cooldown" for _, block in hits)
        unfilled = len(hits) - busy - cooldown - filled
        if unfilled < 0 or len(hits) > signals:
            raise ValueError("入场统计与成交记录不对应。")
        return dict(signals=signals, hits=len(hits), hitDays=len({t//DAY for t, _ in hits}),
                    busy=busy, cooldown=cooldown, unfilled=unfilled, filled=filled)

    def observe(self, trade, side, start, last, values):
        # The entry fee belongs to the opening minute. Regular exits belong
        # to the final minute's close, gap exits to the next minute's open.
        self.count += 1
        for row, paths in zip(self.months, self.paths):
            first = self.market.index(row["start"])
            stop = self.market.index(row["end"])
            if last < first or start >= stop:
                continue
            lo = 0 if start >= first else first-start+1
            hi = len(values) if last < stop else stop-start+1
            paths.append((self.count-1, values[lo:hi]))
            if first <= last < stop and trade["reason"] == "liquidation":
                row["liquidations"] += 1

        coin = self.market.coins[trade["symbol"]]
        marks = coin.marks[2 if side > 0 else 1, start:last+1]
        index = int(np.argmin(side*marks))
        worst = float(marks[index])
        liq = ex.liquidation_price(trade["price"], side)
        gap = 100*side*(worst-liq)/worst
        if self.nearest is None or gap < self.nearest["gapPct"]:
            self.nearest = dict(symbol=trade["symbol"], direction="long" if side > 0 else "short",
                                entry=trade["entry"], price=float(trade["price"]), mark=worst,
                                time=self.market.stamp(start+index), liq=liq, gapPct=gap)

    def finish(self, result, orders=None):
        trades = result["trades"]
        if len(trades) != self.count:
            raise ValueError("持仓路径与成交记录不对应。")
        start, end = self.market.start, self.market.end
        daily = [0]*((end-start)//DAY)
        for t in trades:
            daily[(t["entry"]-start)//DAY] += 1
        positions = [position(t) for t in trades]
        equity = float(ex.CAPITAL)
        for row, paths in zip(self.months, self.paths):
            # A carry starts at the previous month's mark, not the entry fill.
            prior = equity
            row["positions"] = []
            for index, path in paths:
                balance = float(path[-1])
                row["positions"].append(dict(positions[index], monthNet=balance-prior))
                prior = balance
            values = np.concatenate(([equity], *(path for _, path in paths)))
            close = float(values[-1])
            dd = float((1-values/np.maximum.accumulate(values)).max())*100
            a, b = row["start"], row["end"]
            if orders is not None:
                row["entryFlow"] = self.flow(orders, trades, a, b)
            counts = daily[(a-start)//DAY:(b-start)//DAY]
            minutes = sum(max(0, min(t["exit"], b)-max(t["entry"], a)) for t in trades)//MINUTE
            row.update(open=equity, close=close, net=close-equity, pct=100*(close/equity-1) if equity else None,
                       dd=dd, entries=sum(counts), activeDays=sum(n > 0 for n in counts), minutes=minutes)
            equity = close
        if not math.isclose(equity, float(ex.CAPITAL)+result["net"], abs_tol=1e-7):
            raise ValueError("月末权益与账户余额不符。")
        whole = [m for m in self.months if m["complete"]]
        rates = [m["pct"] for m in whole if m["pct"] is not None]
        flat = [t["entry"] for t in trades] + [end]
        prior = [start] + [t["exit"] for t in trades]
        return dict(months=self.months, nearest=self.nearest, days=len(daily),
                    entryFlow=self.flow(orders, trades, start, end) if orders is not None else None,
                    entriesPerDay=len(trades)/len(daily),
                    avgMarginPct=fmean(p["marginPct"] for p in positions) if trades else None,
                    avgAccountPct=fmean(p["accountPct"] for p in positions) if trades else None,
                    avgROE=fmean(p["roe"] for p in positions) if trades else None,
                    partialCount=sum(p["partQ"] > 0 for p in positions),
                    longestNoEntryDays=max((len(list(g)) for n, g in groupby(daily) if n == 0), default=0),
                    longestFlatMinutes=max(x-y for x, y in zip(flat, prior))//MINUTE,
                    entries=len(trades), activeDays=sum(n > 0 for n in daily), multiDays=sum(n > 1 for n in daily),
                    exposurePct=100*sum(m["minutes"] for m in self.months)/(len(daily)*1440),
                    positiveMonths=sum(m["net"] > 0 for m in whole), negativeMonths=sum(m["net"] < 0 for m in whole),
                    flatMonths=sum(m["net"] == 0 for m in whole), medianPct=median(rates) if rates else None,
                    avgEntries=fmean(m["entries"] for m in whole) if whole else None,
                    avgNet=fmean(m["net"] for m in whole) if whole else None,
                    maxDD=result["dd"], liquidations=result["liquidations"])


def export(reports, output):
    """Write local, self-contained comparisons. No account keys or network needed."""
    raw = json.dumps(reports, ensure_ascii=False, allow_nan=False).replace("<", r"\u003c")
    template = Path(__file__).with_name("monthly_template.html").read_text(encoding="utf-8")
    (output/"monthly.html").write_text(template.replace("__MONTHLY__", raw), encoding="utf-8")
    with (output/"monthly.csv").open("w", encoding="utf-8-sig", newline="") as f, \
            (output/"monthly-trades.csv").open("w", encoding="utf-8-sig", newline="") as g:
        out, ledger = csv.writer(f), csv.writer(g)
        ledger.writerow(["条件", "保证金上限", "开仓 UTC", "平仓 UTC", "币种", "方向", "开仓前权益 U",
                         "开仓价", "开仓数量", "名义价值 U", "保证金 U", "保证金占权益 %", "减仓数量", "减仓价",
                         "最终平仓价", "退出原因", "毛价差 U", "滑点与取整 U", "手续费 U", "资金费净收入 U",
                         "净额 U", "保证金净收益率 %", "账户净收益率 %"])
        out.writerow(["条件", "保证金上限", "月份 UTC", "完整月", "自然日", "月初权益 U", "月末权益 U",
                      "月净收益 U", "月收益率 %", "月内最大回撤 %", "开仓数", "开仓天数", "持仓分钟", "强平次数",
                      "日均开仓", "信号数", "触价数", "触价天数", "仓位占用", "冷却期", "其他未成交", "触价后成交"])
        for case, plans in reports.items():
            for size, stats in plans.items():
                if "unavailable" in stats:
                    out.writerow([ex.CASES[case], size, stats["unavailable"]])
                    continue
                label = [ex.CASES[case], "175 U" if size == "fixed" else "权益 25%"]
                for m in stats["months"]:
                    out.writerow([*label,
                                  m["month"], "是" if m["complete"] else "否", m["days"],
                                  *[round(m[k], 8) if m[k] is not None else None for k in
                                    ("open", "close", "net", "pct", "dd")],
                                  m["entries"], m["activeDays"], m["minutes"], m["liquidations"],
                                  round(m["entries"]/m["days"], 8),
                                  *[m["entryFlow"][k] for k in ("signals", "hits", "hitDays", "busy",
                                                               "cooldown", "unfilled", "filled")]])
                    for t in m["positions"]:
                        if t["entry"] < m["start"]:
                            continue  # Prior month's entry is already in the ledger.
                        ledger.writerow([*label, utc(t["entry"]).isoformat(), utc(t["exit"]).isoformat(),
                                         t["symbol"], "多" if t["direction"] == "long" else "空",
                                         *[t[k] for k in ("equity", "price", "q", "notional", "margin",
                                                           "marginPct", "partQ", "partPrice", "exitPrice",
                                                           "reason", "gross", "slip", "fees", "funded",
                                                           "net", "roe", "accountPct")]])
