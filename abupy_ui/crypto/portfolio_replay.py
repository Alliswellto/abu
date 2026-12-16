"""Minute replay of overlapping isolated positions sharing one simulated wallet."""
import math
from dataclasses import dataclass
from decimal import Decimal as D
from statistics import median

import numpy as np

from . import execution as ex, monthly
from .paper import TRADE_SYMBOLS
from .timing import MINUTE

MAX_SYMBOLS = 2
MARGIN_LIMIT = D(".25")
RISK_LIMIT = D(".03")
COOLDOWN = 60 * MINUTE


@dataclass
class _Open:
    trade: dict
    start: int
    free: int
    pnl: np.ndarray

    def at_open(self, market, i):
        """Use only closed minutes, settled funding and already executed reductions."""
        t = self.trade
        if i >= self.free:
            return t["net"], D(0), D(0)
        qty = t["q"]
        if t["partAt"] is not None and t["partAt"] <= market.stamp(i):
            qty -= t["partQ"]
        # Index zero records the opening fee. Index k marks close k-1.
        change = D(str(self.pnl[i-self.start]))
        if i > self.start and i % 480 == 0:
            side = ex.engine.SIGNS[t["direction"]]
            change -= side * market.coins[t["symbol"]].funding[i] * qty
        return change, qty * t["price"] / 10, t["plannedRisk"] * qty / t["q"]


def _summary(market, trades, changes, counts, blocked):
    # Each position contributes changes, never its standalone wallet balance.
    # Minute open (entry fees) and minute close (MTM or exit) are separate.
    first = market.index(market.start)
    path = np.r_[float(ex.CAPITAL), float(ex.CAPITAL) + np.cumsum(changes[2*first:])]
    high = np.maximum.accumulate(path)
    months = list(monthly.periods(market.start, market.end))
    for m in months:
        a, b = m["start"], m["end"]
        values = path[2*(market.index(a)-first):2*(market.index(b)-first)+1]
        start, end = float(values[0]), float(values[-1])
        m.update(open=start, close=end, net=end-start, pct=100*(end/start-1) if start else None,
                 dd=float(100*(1-values/np.maximum.accumulate(values)).max()),
                 entries=sum(a <= t["entry"] < b for t in trades),
                 liquidations=sum(t["reason"] == "liquidation" and a < t["exit"] <= b for t in trades))
    balance = ex.CAPITAL
    for t in sorted(trades, key=lambda row: row["exit"]):
        balance += t["net"]
        t["balance"] = balance  # net of completed trades, excludes any still-open positions
    if not math.isclose(path[-1], float(balance), rel_tol=0, abs_tol=1e-7):
        raise ValueError("组合分钟权益与逐笔平仓净额不符。")
    wins = sorted((t["net"] for t in trades if t["net"] > 0), reverse=True)
    net = balance - ex.CAPITAL
    whole = [m for m in months if m["complete"]]
    rates = [m["pct"] for m in whole if m["pct"] is not None]
    return ex.engine._out(dict(
        trades=trades, months=months, n=len(trades), daily=len(trades)*monthly.DAY/(market.end-market.start),
        net=net, wins=len(wins), w1=net-sum(wins[:1]), w5=net-sum(wins[:5]),
        dd=float(100*(1-path/high).max()), loss=float((high-path).max()),
        positive=sum(m["net"] > 0 for m in whole), negative=sum(m["net"] < 0 for m in whole),
        medianMonth=median(rates) if rates else None, liquidations=sum(m["liquidations"] for m in months),
        maxConcurrent=int(counts.max()), dualMinutes=int((counts == 2).sum()),
        peakMarginPct=max((t["combinedMarginPct"] for t in trades), default=0),
        peakRiskPct=max((t["combinedRiskPct"] for t in trades), default=0), **blocked))


def simulate(market, book, case, plan, *, max_symbols=MAX_SYMBOLS):
    """Reserve on first touch. Never queue another coin or replace a live position."""
    if any(symbol not in TRADE_SYMBOLS for symbol in book):
        raise ValueError("组合交易仅支持 BTC 和 ETH。")
    if type(max_symbols) is not int or not 1 <= max_symbols <= MAX_SYMBOLS or case not in ex.CASES:
        raise ValueError("持币上限必须为 1 或 2，且须指定有效的成交条件。")
    fee = D(".0015") if case in ("fee", "joint", "allShock") else ex.engine.FEE_RATE
    delayed = case in ("nextOpen", "allShock")
    end = market.index(market.end)
    changes = np.zeros(2*end)
    counts = np.zeros(end, dtype=np.int8)
    blocked = dict(blockedSame=0, blockedFull=0, blockedCooldown=0, blockedBudget=0)
    active, ready, trades = {}, {}, []
    wallet = ex.CAPITAL
    for hit, _, _, _, symbol, event in ex.touches(market, book, allow_shorts=True):
        for s, pos in list(active.items()):
            if pos.free <= hit:
                wallet += pos.trade["net"]
                ready[s] = pos.trade["exit"] + COOLDOWN
                del active[s]
        if symbol in active:
            blocked["blockedSame"] += 1
            continue
        if len(active) >= max_symbols:
            blocked["blockedFull"] += 1
            continue
        if market.stamp(hit) < ready.get(symbol, market.start):
            blocked["blockedCooldown"] += 1
            continue
        start, ref, _ = ex._entry(market.coins[symbol], event, hit, "floor", delayed, end)
        if start is None:
            continue
        equity, used_margin, used_risk = wallet, D(0), D(0)
        for pos in active.values():
            change, margin, risk = pos.at_open(market, start)
            equity += change
            used_margin += margin
            used_risk += risk
        available = equity * MARGIN_LIMIT - used_margin
        room = equity * RISK_LIMIT - used_risk
        if min(available, room) <= 0:
            blocked["blockedBudget"] += 1
            continue
        duration, settings, cap = plan(symbol, event)
        risk = min(cap, room / equity)
        # The isolated engine can compute a path ahead. Only at_open can read
        # its prefix before the exit releases cash to the shared wallet.
        audit = []

        def observe(trade, side, begin, last, values):
            audit.append(_Open(trade, begin, last+1, values-float(equity)))

        try:
            result = ex._trade(market, symbol, event, hit, start, ref, equity, float(equity), fee,
                               "floor", duration, risk, settings, observe, notional_cap=available*10)
        except ex.MissingMark as exc:
            return dict(unavailable=str(exc))
        if not result:
            blocked["blockedBudget"] += 1
            continue
        pos, = audit
        t = pos.trade
        for key in ("dd", "loss", "balance"):
            del t[key]
        margin = t["q"] * t["price"] / 10
        other = next((s for s, p in active.items() if p.free > start), None)
        t.update(direction=event["direction"], source=event.get("source", "breakout"),
                 equity=equity, margin=margin, otherSymbol=other, concurrent=1+int(other is not None),
                 combinedMarginPct=(used_margin+margin)*100/equity,
                 combinedRiskPct=(used_risk+t["plannedRisk"])*100/equity)
        if t["combinedMarginPct"] > 25 or t["combinedRiskPct"] > 3:
            raise ValueError("组合超过开仓预算。")
        changes[2*start] += pos.pnl[0]
        changes[2*start+1:2*pos.free:2] += np.diff(pos.pnl)
        counts[start:market.index(t["exit"])] += 1
        active[symbol] = pos
        trades.append(t)
    if counts.max() > max_symbols:
        raise ValueError("同时持币数超过限制。")
    return _summary(market, trades, changes, counts, blocked)
