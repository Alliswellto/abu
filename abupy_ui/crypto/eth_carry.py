"""ETH pullback observation with two settled BTC-minus-ETH funding spreads."""
from decimal import Decimal as D

import numpy as np

from .timing import FIVE, MINUTE

PERIOD = 480 * MINUTE
WAIT = 30 * MINUTE
UNITS = D(100_000_000)  # 1/10,000 of a basis point, so strict thresholds stay exact.


def _units(rate):
    return int((rate * UNITS).to_integral_value())


def historical_gaps(market):
    """Recover settled rates from payment per coin and the same opening mark."""
    gaps = {}
    for i in range(0, market.index(market.end), PERIOD // MINUTE):
        rates = []
        for symbol in ("BTC", "ETH"):
            coin = market.coins[symbol]
            mark = coin.marks[0, i]
            paid = coin.funding.get(i)
            if paid is None or not paid.is_finite() or not np.isfinite(mark) or mark <= 0:
                break
            rates.append(_units(paid / D(str(mark))))
        if len(rates) == 2:
            gaps[market.stamp(i)] = rates[0] - rates[1]
    return gaps


def with_risk(event, risk):
    """Use the same risk in both the order and its human-readable explanation."""
    detail = event["detail"]
    why = (f"最近两期 BTC 已结算费率均高于 ETH，累计差 {detail['spreadBps']:.4f} 基点。"
           f"48 小时 ETH 涨幅比 BTC 高 {detail['relativePct']:.2f} 个百分点。"
           "5 分钟收复 MA5 且站上 15 分钟 MA20，触及信号高点做多。"
           f"计划风险 {100*risk:g}%，1D 减半，最长 24 小时。")
    return dict(event,decision=dict(action="normal",risk=risk,targetR=1.,quarters=2),
                detail=dict(detail,reason=why))


def signals(origin, values, trend, gaps, lag=5, *, start=None):
    """Use completed ETH bars and delayed relative strength. Space raw signals before merging."""
    h, _, c, _, fast, btc = values
    slow, atr = trend
    if lag not in (5, 15) or origin % (3*FIVE) or trend.shape != (2, len(c)//3):
        raise ValueError("费差回踩需要对齐的 5 分钟和 15 分钟已收盘线。")
    lookback = 48 * 12
    first = lookback + lag//5
    if start is not None:
        first = max(first, (start-origin+FIVE-1)//FIVE-1)
    i = np.arange(first, len(c))
    j = i - lag//5
    q = (i+1)//3 - 1
    strength = np.round(c[j]/c[j-lookback] - btc[j]/btc[j-lookback], 12)
    valid = ((strength > .02) & (c[i] > fast[i]) & (c[i-1] <= fast[i-1])
             & (c[i] > slow[q]) & (atr[q] > 0) & (3*atr[q] < .08*h[i]))
    orders = []
    for idx in np.flatnonzero(valid):
        z = int(i[idx])
        stamp = origin + (z+1)*FIVE
        if orders and stamp < orders[-1]["time"] + PERIOD:
            continue
        ref = stamp - lag*MINUTE
        slot = ref//PERIOD*PERIOD
        a, b = gaps.get(slot-PERIOD, 0), gaps.get(slot, 0)
        if ref-slot < WAIT or min(a,b) <= 0 or a+b <= 20_000:
            continue
        diff = (a+b)/10_000
        edge = float(strength[idx])*100
        event = dict(time=stamp,validUntil=stamp+FIVE,symbol="ETH",direction="long",
                     source="carry",score=1,atr=float(atr[q[idx]]),level=float(h[z]),price=float(c[z]),
                     detail=dict(carry=True,overlap=False,settledAt=slot,spreadBps=diff,relativePct=edge))
        orders.append(with_risk(event,.015))
    return orders


def latest(origin, values, trend, end, funding):
    """Use only two consecutive known settlements, leaving ledger timestamps intact."""
    if origin+values.shape[1]*FIVE != end:
        raise ValueError("费差行情时间错位。")
    ref = end-FIVE
    slot = ref//PERIOD*PERIOD
    if ref-slot < WAIT:
        return None, "等待结算后 30 分钟及 5 分钟参考延迟"
    gaps = {}
    for stamp in (slot-PERIOD,slot):
        rates = []
        for symbol in ("BTC","ETH"):
            # Public timestamps may include a small offset from the UTC boundary.
            rows = [r for r in funding.get(symbol,[]) if stamp <= r["fundingTime"] <= ref
                    and r["fundingTime"] < stamp+PERIOD]
            if len(rows) != 1 or rows[0]["fundingTime"] >= stamp+MINUTE:
                return None, f"{symbol} 结算记录不齐或冲突，跳过本轮费差补单"
            rate = D(str(rows[0]["realizedRate"]))
            if not rate.is_finite():
                return None, f"{symbol} 费率无效，跳过本轮费差补单"
            rates.append(_units(rate))
        gaps[stamp] = rates[0]-rates[1]
    events = signals(origin,values,trend,gaps,start=end)
    status = "前两期 BTC 减 ETH 费差 " + "、".join(f"{v/10_000:+.4f}" for v in gaps.values()) + " 基点"
    return (events[0] if events else None), status
