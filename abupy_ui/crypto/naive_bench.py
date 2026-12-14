"""Read-only comparisons on the same USDT swap sample as the candidate strategy."""

import random
from collections import Counter, defaultdict
from decimal import Decimal
from statistics import median, quantiles

from . import contract_replay as contracts
from .dual_strategy import MINUTE, _events_by_time
from .strategy import INITIAL


def buy_hold(samples, start, end):
    """Split 1x capital equally, hold perpetual longs for [start, end), then flatten.

    The first open follows any settlement at start. Record the combined value at
    the open, interim settlement marks, minute closes and the final paid exit.
    Any unaffordable allocation remains in cash. The caller verifies settlement
    coverage, as with contract_portfolio.
    """
    market = contracts._prepare(samples, start, end)
    principal = Decimal(str(INITIAL))
    budget = principal / len(samples)
    equity = peak = principal
    drawdown = contracts.ZERO
    positions, by_symbol, trades = {}, {}, []

    def mark(value):
        nonlocal peak, drawdown
        peak = max(peak, value)
        drawdown = max(drawdown, 100 * (peak - value) / peak)

    for symbol in market.markets:
        opening = market.markets[symbol][0]["o"]
        plan = dict(direction="long", entryTime=start, entryReference=opening)
        position, _ = contracts._size_entry(symbol, market.specs[symbol], plan, budget)
        if position:
            positions[symbol] = position
        else:
            by_symbol[symbol] = dict(symbol=symbol, initial=budget, equity=budget, trades=0,
                                     contracts=0, quantity=0, netPnl=0, fees=0, fundingCash=0, slippage=0)

    mark(principal + sum(contracts._net_mark(pos, Decimal(str(pos["entryReference"])))
                         for pos in positions.values()))
    for i, stamp in enumerate(range(start, end, MINUTE)):
        if i and any(stamp in market.payments[s] for s in positions):
            # A simultaneous pair of settlements is one portfolio valuation.
            balance = principal
            for symbol, pos in positions.items():
                payment = market.payments[symbol].get(stamp)
                if payment:
                    contracts._fund(pos, stamp, payment)
                    price = payment[1]
                else:
                    price = Decimal(str(market.markets[symbol][i]["o"]))
                balance += contracts._net_mark(pos, price)
            mark(balance)
        if stamp + MINUTE < end:
            mark(principal + sum(contracts._net_mark(pos, Decimal(str(market.markets[s][i]["c"])))
                                 for s, pos in positions.items()))

    for symbol, pos in positions.items():
        close = market.markets[symbol][-1]["c"]
        trade = contracts._settle_trade(pos, "window_end", close, end, market.specs[symbol]["tickSz"])
        trades.append(trade)
        equity += trade["netPnl"]
        by_symbol[symbol] = dict(trade, initial=budget, equity=budget+trade["netPnl"], trades=1)
    mark(equity)
    totals = contracts._totals(trades)
    return contracts._out(dict(totals, initial=principal, equity=equity, maxDrawdownPct=drawdown,
                               skippedMinSize=len(samples)-len(trades), bySymbol=by_symbol))


def _random_market(samples, start, end, runs, seed):
    if type(runs) is not int or runs < 100 or type(seed) is not int or seed < 0:
        raise ValueError("随机对照需要至少 100 轮和非负整数种子。")
    return contracts._prepare(samples, start, end)


def _schedule(market, events):
    if set(events) - set(market.markets):
        raise ValueError("信号与持仓标的不匹配。")
    return dict(sorted(((t, symbol), event) for symbol, entries in events.items()
                       for t, event in _events_by_time(entries, market.start, market.end, "both", 0).items()))


def _trials(market, runs, seed, draw):
    pnls, counts = [], []
    if draw is None:
        pnls = counts = [0] * runs
    else:
        for trial in range(runs):
            orders = {symbol: [] for symbol in market.markets}
            for symbol, event in draw(random.Random(seed + trial)):
                orders[symbol].append(event)
            for entries in orders.values():
                entries.sort(key=lambda event: event["time"])
            result = contracts._replay_prepared(market, orders, initial=INITIAL, cooldown_ms=30*MINUTE,
                                                swing=True, risk_pct=.75)["metrics"]
            pnls.append(result["netPnl"])
            counts.append(result["trades"])
    deciles = quantiles(pnls, n=10, method="inclusive")
    return dict(runs=runs, seed=seed, medianPnl=median(pnls), p10Pnl=deciles[0], p90Pnl=deciles[-1],
                positiveCount=sum(n > 0 for n in pnls), pnls=pnls, medianTrades=median(counts))


def random_directions(samples, events, start, end, *, runs=100, seed=20261214):
    """Replace only the side of every candidate with an independent 50/50 draw.

    Each path draws in chronological order (BTC before ETH on a tie), even for
    signals later blocked by the portfolio. Positions, costs, risk sizing and
    cooldowns are recomputed for every run. This tests direction conditional
    on the supplied signal times and symbols, not a random point in time.
    """
    market = _random_market(samples, start, end, runs, seed)
    schedule = _schedule(market, events)

    def draw(rng):
        for (_, symbol), event in schedule.items():
            yield symbol, dict(event, direction=rng.choice(("long", "short")))

    return _trials(market, runs, seed, draw if schedule else None)


def random_filter(samples, events, survivors, start, end, *, runs=100, seed=20261214):
    """事后诊断，使用整段窗口的通过数量，不可用于交易。

    Draw without replacement from the confirmed candidates for each symbol and
    side, matching the filter's candidate counts. Actual fills can differ as
    each portfolio is replayed with its own position and cooldown history.
    """
    market = _random_market(samples, start, end, runs, seed)
    schedule = _schedule(market, events)
    pools = defaultdict(list)
    for (_, symbol), event in schedule.items():
        pools[symbol, event["direction"]].append(event)
    quotas = Counter()
    for key, event in _schedule(market, survivors).items():
        if key not in schedule or any(event[k] != schedule[key][k] for k in ("direction", "score", "atr", "price")):
            raise ValueError("主裁通过的候选必须来自原始信号，且交易参数一致。")
        quotas[key[1], event["direction"]] += 1

    def draw(rng):
        for group, count in sorted(quotas.items()):
            for event in rng.sample(pools[group], count):
                yield group[0], event

    return _trials(market, runs, seed, draw if quotas else None)
