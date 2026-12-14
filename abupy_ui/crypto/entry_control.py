"""Post-hoc comparison of actual short-term entries against matched random minutes.

This is a conditional diagnostic, not a strategy. Counts, side and volatility
come from the evaluated trades. Entries are spaced at least 65 minutes apart
even across symbols and after early exits. This prevents collisions, but it
cannot reproduce clusters of trades, time-of-day effects or truncated holds.
"""
import random
from decimal import Decimal
from statistics import median, quantiles

from . import contract_replay as engine
from .dual_strategy import FIVE, MINUTE, SIGNS


HOLD = engine.SHORT_HOLD // MINUTE
SPACING = HOLD + FIVE // MINUTE
RISK_FRACTION = Decimal("0.0075")


def _draw(minutes, templates, rng):
    # Compress valid ordered entry indices by (SPACING-1)*i. Drawing distinct
    # compressed indices uniformly then expanding gives each feasible schedule
    # equal probability, including the last full 60-minute window.
    n = len(templates)
    span = minutes - HOLD + 1 - (SPACING-1)*(n-1)
    if span < n:
        raise ValueError(f"{minutes} 分钟无法容纳 {n} 笔相隔至少 {SPACING} 分钟的完整对照。")
    starts = sorted(rng.sample(range(span), n))
    shuffled = list(templates)
    rng.shuffle(shuffled)
    for i, (start, template) in enumerate(zip(starts, shuffled)):
        yield start + (SPACING-1)*i, template


def _replay_draw(market, schedule, initial, trial):
    """Only visit held minutes. No funding at entry, pay before any subsequent gap exit."""
    equity = initial
    for index, (symbol, side, atr, reference) in schedule:
        rows = market.markets[symbol]
        spec = market.specs[symbol]
        payments = market.payments[symbol]
        first = rows[index]
        stamp, price = first["t"], first["o"]
        event = dict(time=stamp, direction=side, price=price, score=1,
                     atr=atr * Decimal(str(price)) / reference)
        pos, _ = engine._enter(symbol, spec, event, price, equity, swing=True, timing="close",
                               stamp=stamp, risk_fraction=RISK_FRACTION)
        if pos is None:
            raise ValueError(f"第 {trial} 轮 {symbol} 在 {stamp} 无法按风险与最小下单量完成同笔数对照。")
        for i in range(index, index+HOLD):
            bar = rows[i]
            if i > index and bar["t"] in payments:
                engine._fund(pos, bar["t"], payments[bar["t"]])
            order = engine._replay_exit(pos, bar, market.end, swing=True, timing="close")
            if order:
                trade = engine._settle_trade(pos, *order, spec["tickSz"])
                equity += trade["netPnl"]
                break
        else:
            raise ValueError("随机对照的持仓超过设定时限。")
    return float(equity-initial)


def matched_random(market, result, *, runs=100, seed=20261214):
    """Shuffle (coin, direction, ATR/reference) tuples and entry minutes together.

    market is a prepared contract replay window. result is its full touch or
    close replay. Use one local seed per trial; reject infeasible trials instead
    of dropping trades or retrying to obtain a favorable result.
    """
    if type(runs) is not int or runs < 1 or type(seed) is not int or seed < 0:
        raise ValueError("随机入场对照需要正整数轮数和非负整数种子。")
    metrics, trades = result["metrics"], result["trades"]
    if metrics["trades"] != len(trades):
        raise ValueError("主方案成交明细与平仓笔数不一致。")
    initial = engine._decimal(metrics["initial"], "初始资金")
    templates = []
    for t in trades:
        symbol, side = t["symbol"], t["direction"]
        if (symbol not in market.markets or side not in SIGNS or t["targetPrice"] is None
                or not market.start <= t["entryTime"] < t["exitTime"] <= market.end
                or t["exitTime"]-t["entryTime"] > engine.SHORT_HOLD):
            raise ValueError("请使用当前窗口的短线触价或收盘成交明细。")
        templates.append((symbol, side, engine._decimal(t["atr"], "原始 ATR"),
                          engine._decimal(t["entryReference"], "原始参考入场价")))

    minutes = (market.end-market.start)//MINUTE
    pnls = []
    if templates:
        for trial in range(runs):
            schedule = _draw(minutes, templates, random.Random(seed+trial))
            pnls.append(_replay_draw(market, schedule, initial, trial+1))
    else:
        pnls = [0.0]*runs
    cuts = quantiles(pnls, n=10, method="inclusive") if runs > 1 else pnls
    return dict(runs=runs, seed=seed, trades=len(trades), medianPnl=median(pnls),
                p10Pnl=cuts[0], p90Pnl=cuts[-1], positiveCount=sum(p > 0 for p in pnls),
                strictlyBeaten=sum(p < metrics["netPnl"] for p in pnls), pnls=pnls)
