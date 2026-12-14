"""Isolated, forward-only outcome labels for completed five-minute setups."""
from decimal import Decimal

from .contract_replay import (SHORT_HOLD, _decimal, _enter, _fund, _replay_exit,
                              _settle_trade, _touches)
from .dual_strategy import FIVE, MINUTE, _events_by_time

INITIAL = Decimal("700")
RISK_FRACTION = Decimal("0.0075")


def trade_outcome(market, symbol, event):
    """Net USDT for one independent touch, or None for an unusable label.

    The prepared market ends at the training cutoff (exclusive). Require the
    full holding horizon after the actual fill, even for early winners/losers.
    Candidate labels can overlap. They are not a portfolio return.
    """
    if symbol not in market.markets:
        raise ValueError("训练标的缺少对应的合约行情。")
    if not _events_by_time([event], market.start, market.end, "both", 0):
        return None
    start = event["time"]
    if event.get("validUntil", start + FIVE) != start + FIVE or event.get("trendEnd", start) > start:
        raise ValueError("训练信号须在触发窗口开始前确认，且有效期为五分钟。")
    level = float(_decimal(event.get("level"), "触发价"))
    pending = {symbol: (dict(event, level=level), None)}
    spec = market.specs[symbol]
    for stamp in range(start, min(start + FIVE, market.end), MINUTE):
        if stamp + SHORT_HOLD > market.end:
            return None
        index = (stamp - market.start) // MINUTE
        hits = _touches(pending, market.markets, index)
        if not hits:
            continue
        _, signal, _, price = hits[0]
        position, _ = _enter(symbol, spec, signal, price, INITIAL, risk_fraction=RISK_FRACTION,
                             timing="touch", stamp=stamp)
        if position is None:
            return None
        break
    else:
        return None

    bars, payments = market.markets[symbol], market.payments[symbol]
    for i in range(index, index + SHORT_HOLD // MINUTE):
        bar = bars[i]
        # At the open, funding precedes a new fill or an existing position's gap exit.
        if i > index and bar["t"] in payments:
            _fund(position, bar["t"], payments[bar["t"]])
        exit_order = _replay_exit(position, bar, market.end, swing=False, timing="touch")
        if exit_order is not None:
            trade = _settle_trade(position, *exit_order, spec["tickSz"])
            return float(trade["netPnl"])
    raise RuntimeError("触价交易未按 60 分钟持仓上限退出。")
