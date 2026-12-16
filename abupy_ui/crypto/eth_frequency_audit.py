"""Development-only attribution of the previous 709-trade ETH expansion."""
from dataclasses import replace
from decimal import Decimal as D
from math import fsum

import numpy as np

from . import eth_signal_screen as screen, execution as ex, monthly
from . import opportunity_study, pivot_study, stop_study


LABELS = {"prior":"原增频", "bounded":"限制过远止损", "room":"再排除近障碍",
          "retry":"加限价和补救（严格成交）"}


def relative_events(w, values, trend, lag):
    """An hourly ETH move vs BTC, scaled by the preceding 720 full hourly returns."""
    high, low, close, _, fast, btc = values
    slow, atr = trend
    if lag not in (5, 15) or w.index(w.start)//5 < 12*721+4:
        raise ValueError("相对强弱信号需要 30 天以上的完整小时预热。")
    i = np.arange(w.index(w.start)//5-1, w.index(w.end)//5-1)
    j = i-lag//5
    q = (i+1)//3-1
    ratio = np.log(close) - np.log(btc)
    relative = np.full_like(ratio, np.nan)
    relative[12:] = ratio[12:]-ratio[:-12]
    # Exclude both the current one-hour move and any overlapping hourly close.
    hourly = relative[11::12]
    std = np.lib.stride_tricks.sliding_window_view(hourly, 720).std(axis=1)
    reference = std[(j-11)//12 - 720]
    events = []
    for sign, direction, trigger in ((1,"long",high),(-1,"short",low)):
        mask = ((sign*(close[i]-fast[i]) > 0) & (sign*(close[i]-slow[q]) > 0)
                & (atr[q]/close[i] > .004) & (sign*(btc[j]-btc[j-12]) > 0)
                & (sign*relative[j] > 2.5*reference))
        for z in np.flatnonzero(mask):
            k = int(i[z])
            time = w.stamp((k+1)*5)
            e = dict(time=time, direction=direction, score=1, source="sync", level=float(trigger[k]),
                     price=float(close[k]), atr=float(atr[q[z]]))
            _, front = pivot_study.levels(w, "ETH", e, w.index(time), e["level"], 15)
            e["obstacle"] = front is not None and sign*(front.price-e["level"]) < 3*e["atr"]
            events.append(e)
    return events


def allowed(event, mode):
    if mode not in LABELS:
        raise ValueError("未知增频试验。")
    if mode == "prior" or event["source"] == "breakout":
        return True
    # A cap on trigger-to-stop distance is a filter, not a guarantee against gaps.
    return 3*event["atr"] < .08*event["level"] and (mode == "bounded" or not event["obstacle"])


def merge(core, extra):
    original = {e["time"] for e in core}
    return sorted(core + [e for e in extra if e["time"] not in original], key=lambda e:e["time"])


def replay(w, orders, mode, case):
    def plan(symbol, event):
        if symbol != "ETH":
            raise ValueError("增频回放仅允许 ETH。")
        if event["source"] == "breakout":
            hold = 4320 if event["direction"] == "short" else 1440
            return hold, ex.Management(reinvest=True), D(".03")
        order = "queueRetry" if mode == "retry" else "market"
        return 360, ex.Management(reinvest=True, take_profit=order), D(".015")

    book = {"ETH":[e for e in orders if allowed(e, mode)]}
    r = stop_study.simulate(w, book, case, "original", order_policy=plan)
    row = dict(label=LABELS[mode], key=mode, case=case)
    if "unavailable" in r:
        return dict(row, unavailable=r["unavailable"])
    ts = r["trades"]
    extras = [t for t in ts if t["source"] == "sync"]
    costs = fsum(t["fees"]+t["slip"]-t["funded"] for t in extras)
    net = fsum(t["net"] for t in extras)
    top = sorted((t["net"] for t in extras if t["net"] > 0), reverse=True)[:3]
    row.update({k:r[k] for k in ("n", "net", "dd", "liquidations")})
    return dict(row, activeDays=len({t["entry"]//monthly.DAY for t in ts}), extraN=len(extras),
                extraNet=net, extraGross=net+costs, extraCosts=costs, extraW3=net-fsum(top))


def evaluate(market, data):
    if market.end < screen.END:
        raise ValueError("增频对照须覆盖开发期。")
    w = replace(market, start=screen.START, end=screen.END)
    n = w.index(w.end)
    values, trend = data["ETH"]
    values, trend = values[:, :n//5], trend[:, :n//15]
    rows = []
    for lag, case in ((5,"base"),(15,"allShock")):
        core = opportunity_study.signals(w.origin, values, trend, lag)["multi"]
        events = merge([e for e in core if w.start <= e["time"] < w.end],
                       relative_events(w, values, trend, lag))
        rows.extend(replay(w, events, mode, case) for mode in LABELS)
    return rows
