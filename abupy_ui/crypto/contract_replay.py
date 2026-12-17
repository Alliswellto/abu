"""One USDT account replaying frozen candidate signals against linear perpetual contracts."""

from collections import namedtuple
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR

from .dual_strategy import FIVE, MINUTE, SIGNS, _events_by_time, _exit_order, _open
from .strategy import FEE, SLIPPAGE, _checked


FEE_RATE = Decimal(str(FEE))
SLIP_RATE = Decimal(str(SLIPPAGE))
ZERO = Decimal(0)
SWING_HOLD = 12 * 60 * MINUTE
SHORT_HOLD = 60 * MINUTE
CYCLE_HOLD = 24 * 60 * MINUTE
TOUCH_TIMINGS = ("touch", "runner", "trail", "cycle")
UNCAPPED_TIMINGS = ("position", "runner", "trail", "cycle")


def _decimal(value, label, *, signed=False):
    try:
        number = Decimal(str(value))
    except (ValueError, InvalidOperation):
        raise ValueError(f"{label} 缺少有效十进制数。") from None
    if not number.is_finite() or (not signed and number <= 0):
        raise ValueError(f"{label} 数值无效。")
    return number


def _spec(symbol, fields):
    if (fields.get("ctType") != "linear" or fields.get("settleCcy") != "USDT"
            or fields.get("ctValCcy") != symbol
            or ("instType" in fields and fields["instType"] != "SWAP")
            or ("instId" in fields and fields["instId"] != f"{symbol}-USDT-SWAP")):
        raise ValueError("仅支持以标的币数量定义面值的 USDT 线性永续合约。")
    spec = {k: _decimal(fields.get(k), k) for k in ("ctVal", "ctMult", "lotSz", "minSz", "tickSz")}
    spec["unit"] = spec["ctVal"] * spec["ctMult"]
    if "minNotional" in fields:
        spec["minNotional"] = _decimal(fields["minNotional"], "最小名义金额")
    return spec


def _settlements(rows, start, end):
    by_time = {}
    for row in rows:
        try:
            raw = row["fundingTime"]
            stamp = int(raw)
            if type(raw) not in (int, str) or stamp <= 0 or stamp % MINUTE:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            raise ValueError("资金结算时间须为 UTC 整分钟毫秒时间戳。") from None
        if start <= stamp < end:
            if stamp in by_time:
                raise ValueError("资金费结算时间重复。")
            by_time[stamp] = (_decimal(row.get("realizedRate"), "realizedRate", signed=True),
                              _decimal(row.get("markPrice"), "markPrice"))
    return by_time


def _minutes(rows, start, end):
    expected = start
    result = []
    for row in rows:
        if not start <= row["t"] < end:
            continue
        if row["t"] != expected or row["end"] != expected + MINUTE or row.get("closed") is not True:
            raise ValueError("回放需要连续、按序且已收盘的分钟行情。")
        result.append(_checked(row, MINUTE))
        expected += MINUTE
    if expected != end:
        raise ValueError("回放窗口内缺少分钟行情。")
    return result


def _fill_price(raw, buying, tick, *, slip_rate=SLIP_RATE):
    slipped = raw * (1 + slip_rate if buying else 1 - slip_rate)
    rounding = ROUND_CEILING if buying else ROUND_FLOOR
    fill = (slipped / tick).to_integral_value(rounding=rounding) * tick
    if fill <= 0:
        raise ValueError("按报价单位模拟不利滑点后成交价无效。")
    return fill


def _swing_plan(event, opening, timing=None, stamp=None):
    direction = event["direction"]
    sign = SIGNS[direction]
    raw = Decimal(str(opening))
    atr = Decimal(str(event["atr"]))
    if timing == "cycle":
        distance = max(4 * atr, raw * Decimal("0.012"))
        target = None
    elif timing == "trail":
        distance = max(Decimal("1.5") * atr, raw * Decimal("0.004"))
        target = None
    elif timing in UNCAPPED_TIMINGS:
        distance = 2 * atr
        target = None
    else:
        floor = Decimal("0.004") if timing in ("touch", "close") else Decimal("0.01")
        distance = max(Decimal("1.5") * atr, raw * floor)
        target = float(raw + sign * 2 * distance)
    stop = raw - sign * distance
    if stop <= 0 or (target is not None and target <= 0):
        return None
    return dict(direction=direction, score=event["score"], signalTime=event["time"],
                signalPrice=event["price"], entryTime=event["time"] if stamp is None else stamp,
                atr=event["atr"], entryReference=opening, stopPrice=float(stop), targetPrice=target)


def _enter(symbol, spec, event, opening, equity, *, swing=False, risk_fraction=None,
           timing=None, stamp=None, cap=None, fee_rate=FEE_RATE):
    if swing or timing:
        plan = _swing_plan(event, opening, timing, stamp)
    else:
        plan = _open(event, opening, float(equity))
    if plan is None:
        return None, False
    return _size_entry(symbol, spec, plan, equity, swing=swing, risk_fraction=risk_fraction,
                       cap=cap, fee_rate=fee_rate)


def _size_entry(symbol, spec, plan, equity, *, swing=False, risk_fraction=None, cap=None,
                fee_rate=FEE_RATE, slip_rate=SLIP_RATE):
    """Price and size an opening, including the 1x capital and contract lot constraints."""
    raw = Decimal(str(plan["entryReference"]))
    buying = plan["direction"] == "long"
    fill = _fill_price(raw, buying, spec["tickSz"], slip_rate=slip_rate)
    quantity_step = spec["lotSz"] * spec["unit"]
    cost_per_lot = quantity_step * fill * (1 + fee_rate)
    budget = equity if cap is None else equity * cap
    lots = (budget / cost_per_lot).to_integral_value(rounding=ROUND_FLOOR)
    if swing or risk_fraction is not None:
        stop_fill = _fill_price(Decimal(str(plan["stopPrice"])), not buying, spec["tickSz"],
                                slip_rate=slip_rate)
        unit_loss = abs(fill - stop_fill) + (fill + stop_fill) * fee_rate
        if risk_fraction is not None:
            risk_lots = (equity * risk_fraction) // (quantity_step * unit_loss)
            lots = min(lots, risk_lots)
        plan["plannedRisk"] = lots * quantity_step * unit_loss
    contracts = lots * spec["lotSz"]
    if contracts < spec["minSz"]:
        return None, True
    quantity = contracts * spec["unit"]
    if quantity * fill < spec.get("minNotional", ZERO):
        return None, True
    entry_fee = quantity * fill * fee_rate
    return dict(plan, symbol=symbol, contracts=contracts, quantity=quantity, entryPrice=fill,
                entryFee=entry_fee, unusedCash=equity - quantity * fill - entry_fee, fundingCash=ZERO,
                fundingEvents=[], slippage=abs(fill - raw) * quantity), False


def _replay_exit(position, bar, end, swing, timing=None, early=False):
    if timing in TOUCH_TIMINGS and position["entryTime"] == bar["t"]:
        # A pre-trigger open cannot gap through a stop placed later. Keep
        # both extremes so an ambiguous stop and target is resolved stop-first.
        bar = dict(bar, o=position["entryReference"])
    if timing in UNCAPPED_TIMINGS:
        sign = SIGNS[position["direction"]]
        stop = position["stopPrice"]
        if sign * (bar["o"] - stop) <= 0:
            return "stop_gap", bar["o"], bar["t"]
        # A buy stop can only be installed after a completed 15m observation.
        if "profitStop" in position and bar["o"] >= position["profitStop"]:
            return "lock_gap", bar["o"], bar["t"]
        if position.get("guardExitAt") == bar["t"]:
            return "guard", bar["o"], bar["t"]
        if early:
            return "abu_exit", bar["o"], bar["t"]
        if "profitStop" in position and bar["h"] >= position["profitStop"]:
            return "lock", position["profitStop"], bar["end"]
        if sign * (bar["l" if sign == 1 else "h"] - stop) <= 0:
            return "stop", stop, bar["end"]
        if timing == "cycle" and bar["end"] >= position["entryTime"] + CYCLE_HOLD:
            return "timeout", bar["c"], bar["end"]
        return ("window_end", bar["c"], end) if bar["end"] == end else None

    # The frozen helper checks gaps and both barriers before its two-hour timeout.
    order = _exit_order(position, bar, end)
    if early and (order is None or order[0] not in ("stop_gap", "target_gap")):
        return "abu_exit", bar["o"], bar["t"]
    if timing in ("touch", "close"):
        if bar["end"] >= position["entryTime"] + SHORT_HOLD and (not order or order[0] == "window_end"):
            return "timeout", bar["c"], bar["end"]
        return order
    if (swing and order and order[0] == "timeout"
            and bar["end"] < position["entryTime"] + SWING_HOLD):
        return ("window_end", bar["c"], end) if bar["end"] == end else None
    return order


def _fund(pos, stamp, payment):
    rate, mark = payment
    amount = -SIGNS[pos["direction"]] * pos["quantity"] * mark * rate
    pos["fundingCash"] += amount
    pos["fundingEvents"].append(dict(fundingTime=stamp, realizedRate=rate, markPrice=mark, cash=amount))


def _net_mark(pos, quote):
    return (SIGNS[pos["direction"]] * (quote - pos["entryPrice"]) * pos["quantity"]
            - pos["entryFee"] + pos["fundingCash"])


def _profit_stop(pos, target, tick, fee_rate):
    """Invert a short close including entry costs, funding so far and adverse buy rounding."""
    quantity = pos["quantity"]
    cash = quantity * pos["entryPrice"] - pos["entryFee"] + pos["fundingCash"] - target
    max_fill_ticks = (cash / (quantity * (1 + fee_rate) * tick)).to_integral_value(rounding=ROUND_FLOOR)
    trigger_ticks = (max_fill_ticks / (1 + SLIP_RATE)).to_integral_value(rounding=ROUND_FLOOR)
    if trigger_ticks <= 0:
        raise ValueError("保护触发价无效。")
    return float(trigger_ticks * tick)


def _observe_short(pos, bar, tick, fee_rate, *, profit_lock=False):
    """Only a completed 15m observation can change a subsequent minute's order."""
    if pos["direction"] != "short" or "profitStop" in pos or bar["end"] % (3 * FIVE):
        return
    price = _fill_price(Decimal(str(bar["c"])), True, tick)
    net = _net_mark(pos, price) - pos["quantity"] * price * fee_rate
    if "guardArmedAt" in pos:
        if net <= ZERO:
            pos.update(guardExitAt=bar["end"], guardTriggerNet=net)
        return
    threshold = Decimal(str(pos["entryReference"])) * pos["quantity"] * 2 * (fee_rate + SLIP_RATE)
    if net >= threshold:
        pos.update(guardArmedAt=bar["end"], guardThreshold=threshold, guardArmNet=net)
        if profit_lock:
            pos.update(guardTarget=threshold/2, profitStop=_profit_stop(pos, threshold/2, tick, fee_rate))


def _settle_trade(pos, reason, raw, ts, tick, *, fee_rate=FEE_RATE):
    ref = Decimal(str(raw))
    price = _fill_price(ref, pos["direction"] == "short", tick)
    fee = pos["quantity"] * price * fee_rate
    price_pnl = SIGNS[pos["direction"]] * (price - pos["entryPrice"]) * pos["quantity"]
    fees = pos["entryFee"] + fee
    net = price_pnl - fees + pos["fundingCash"]
    return dict(pos, exitTime=ts, exitReason=reason, exitPrice=price, exitReference=ref, exitFee=fee,
                fees=fees, pricePnl=price_pnl, pnl=net, netPnl=net,
                netReturnPct=100 * net / (pos["quantity"] * pos["entryPrice"]),
                slippage=pos["slippage"] + abs(price - ref) * pos["quantity"])


def _out(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _out(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_out(v) for v in value]
    return value


def _totals(trades):
    wins = [t["netPnl"] for t in trades if t["netPnl"] > 0]
    losses = [-t["netPnl"] for t in trades if t["netPnl"] < 0]
    profit, loss = sum(wins, ZERO), sum(losses, ZERO)
    return dict(trades=len(trades), wins=len(wins), winRate=100 * len(wins) / len(trades) if trades else None,
                netPnl=profit - loss, grossProfit=profit, grossLoss=loss, profitFactor=profit / loss if loss else None,
                avgWin=profit / len(wins) if wins else None, avgLoss=loss / len(losses) if losses else None,
                pricePnl=sum((t["pricePnl"] for t in trades), ZERO),
                fundingCash=sum((t["fundingCash"] for t in trades), ZERO),
                fees=sum((t["fees"] for t in trades), ZERO), slippage=sum((t["slippage"] for t in trades), ZERO))


_Prepared = namedtuple("_Prepared", "start end specs markets payments")


def _prepare(samples, start, end):
    """Validate market inputs once. Reruns only read the prepared prices and funding."""
    if (not samples or set(samples) - {"BTC", "ETH"} or type(start) is not int or type(end) is not int
            or start % MINUTE or end % MINUTE or end <= start):
        raise ValueError("回放需要 BTC/ETH 市场样本和对齐的 UTC 分钟窗口。")
    specs, markets, payments = {}, {}, {}
    for symbol, sample in samples.items():
        specs[symbol] = _spec(symbol, sample["instrument"])
        markets[symbol] = _minutes(sample["bars"], start, end)
        payments[symbol] = _settlements(sample["funding"], start, end)
    return _Prepared(start, end, specs, markets, payments)


def contract_portfolio(samples, events_by_symbol, *, start, end, direction="both", initial=700, cooldown_ms=0,
                       swing=False, risk_pct=None):
    """One compounded account for samples keyed by symbol; prefilter each event list as needed.

    Each sample has bars, instrument and funding. Window is [start,end). A previous
    candle's intraminute/closing fill is complete before funding at the next open,
    even if its recorded timestamp equals that open. A surviving position pays or
    receives funding before any same-open gap exit; a new opening pays next time.
    Marks use settlement markPrice (the input collector's mark-candle open proxy).
    Histories with missing price minutes cannot yield a result. The caller verifies
    complete published funding history. Funding at end is outside the window.
    A positive cooldown delays the next entry on the same symbol after an exit.
    Only otherwise executable entries count toward skippedCooldown.

    Optional swing exits take the last closed hourly ATR14 as event["atr"].
    Stops are 1.5 ATR or 1% of the entry quote (whichever is larger), targets
    are twice that distance and positions expire at 12 hours. risk_pct=0.75
    sizes to a planned stop loss of at most 0.75% of equity, capped at 1x.
    plannedRisk includes fees, slippage and tick rounding. Gaps and funding
    can make the actual loss larger.
    """
    return _replay_prepared(_prepare(samples, start, end), events_by_symbol, direction=direction,
                            initial=initial, cooldown_ms=cooldown_ms, swing=swing, risk_pct=risk_pct)


def _touches(pending, markets, i):
    """Consume the first touch even if a trade is blocked or the account is busy."""
    hits = []
    for symbol, (event, cap) in list(pending.items()):
        bar = markets[symbol][i]
        level = event["level"]
        if event["direction"] == "long":
            if bar["h"] < level:
                continue
            price = max(bar["o"], level)
        else:
            if bar["l"] > level:
                continue
            price = min(bar["o"], level)
        hits.append((symbol, event, cap, price))
        del pending[symbol]
    return hits


def _replay_prepared(prepared, events_by_symbol, *, direction="both", initial=700, cooldown_ms=0,
                     swing=False, risk_pct=None, early_exits=None, exposure_caps=None, timing=None,
                     fee_rate=FEE_RATE, short_guard=False, profit_lock=False):
    """Replay offline research rules. Omitted options preserve the original execution.

    touch, trail, runner and cycle arm a level for five minutes.
    cycle uses a 4 ATR stop (minimum 1.2%) and exits after 24 hours.
    short_guard adds a close-confirmed giveback exit to cycle shorts only.
    profit_lock uses a prospective stop instead, with the same activation test.
    trail keeps the touch stop and uses only stop or external exits.
    fee_rate is the simulated one-way fee fraction used also for sizing.
    close and position enter at
    the supplied signal's open. position and runner have a 2 ATR stop and no
    target or timeout. early_exits[symbol][direction] contains actionable open
    times. exposure_caps[(symbol, signalTime)] bounds capital including entry fee.
    """
    start, end, specs, markets, payments = prepared
    if set(events_by_symbol) - set(markets) or direction not in (*SIGNS, "both"):
        raise ValueError("回放需要匹配市场样本的信号和有效方向。")
    if type(cooldown_ms) is not int or cooldown_ms < 0:
        raise ValueError("冷却时长必须为非负整数毫秒。")
    if type(swing) is not bool:
        raise ValueError("请明确指定是否使用波段退出规则。")
    fee_rate = _decimal(fee_rate, "单边手续费率", signed=True)
    if not 0 <= fee_rate < 1:
        raise ValueError("单边手续费率必须在 [0, 1) 内。")
    if type(short_guard) is not bool or type(profit_lock) is not bool or (short_guard and profit_lock):
        raise ValueError("须选择一种有效的空单退出方式。")
    if (short_guard or profit_lock) and timing != "cycle":
        raise ValueError("空单回吐保护仅用于波段对照。")
    if timing not in (None, "close", "position", *TOUCH_TIMINGS):
        raise ValueError("不支持的研究入场规则。")
    if timing and risk_pct is None:
        risk_pct = .75
    risk_fraction = None
    if risk_pct is not None:
        risk_fraction = _decimal(risk_pct, "单笔止损预算百分比") / 100
        if risk_fraction > 1:
            raise ValueError("单笔止损预算不能超过账户权益。")
    principal = _decimal(initial, "初始资金")
    equity = peak = principal
    max_drawdown = ZERO
    selections = {}
    on_touch = timing in TOUCH_TIMINGS
    for symbol in markets:
        for stamp, event in _events_by_time(events_by_symbol.get(symbol, []), start, end, direction, 0).items():
            if on_touch:
                level = float(_decimal(event.get("level"), "触发价"))
                event = dict(event, level=level)
            cap = None
            if exposure_caps is not None:
                cap = _decimal(exposure_caps.get((symbol, stamp)), "信号仓位上限")
                if cap > 1:
                    raise ValueError("仓位上限不得超过账户权益。")
            selections.setdefault(stamp, {})[symbol] = event, cap

    def mark(balance):
        nonlocal peak, max_drawdown
        peak = max(peak, balance)
        max_drawdown = max(max_drawdown, 100 * (peak - balance) / peak)

    trades, position, skipped = [], None, 0
    next_entry = dict.fromkeys(markets, start)
    skipped_cooldown = 0
    pending = {}
    for i, stamp in enumerate(range(start, end, MINUTE)):
        if on_touch:
            if stamp % FIVE == 0:
                pending = selections.get(stamp, {})
            candidates = _touches(pending, markets, i) if pending else ()
        else:
            candidates = [(s, event, cap, markets[s][i]["o"])
                          for s, (event, cap) in selections[stamp].items()] if stamp in selections else ()
        if position is not None:
            payment = payments[position["symbol"]].get(stamp)
            if payment is not None:
                _fund(position, stamp, payment)
                mark(equity + _net_mark(position, payment[1]))
        elif equity > 0 and candidates:
            # A gap at the open precedes any intraminute touch. Resolve
            # simultaneous candidates by score, then by symbol.
            candidates.sort(key=lambda p: (p[3] != markets[p[0]][i]["o"], -p[1]["score"], p[0]))
            for symbol, signal, cap, opening in candidates:
                candidate, below_min = _enter(symbol, specs[symbol], signal, opening, equity,
                                              swing=swing, risk_fraction=risk_fraction,
                                              timing=timing, stamp=stamp, cap=cap, fee_rate=fee_rate)
                skipped += int(below_min)
                if candidate is None:
                    continue
                if stamp < next_entry[symbol]:
                    skipped_cooldown += 1
                    continue
                position = candidate
                mark(equity + _net_mark(position, Decimal(str(opening))))
                break
        if position is not None:
            symbol = position["symbol"]
            bar = markets[symbol][i]
            early = (early_exits is not None and stamp > position["entryTime"] and
                     stamp in early_exits.get(symbol, {}).get(position["direction"], ()))
            order = _replay_exit(position, bar, end, swing, timing, early)
            if order is None:
                if short_guard or profit_lock:
                    _observe_short(position, bar, specs[symbol]["tickSz"], fee_rate, profit_lock=profit_lock)
                mark(equity + _net_mark(position, Decimal(str(bar["c"]))))
            else:
                trade = _settle_trade(position, *order, specs[symbol]["tickSz"], fee_rate=fee_rate)
                trades.append(trade)
                equity += trade["netPnl"]
                next_entry[symbol] = trade["exitTime"] + cooldown_ms
                position = None
                mark(equity)
    metrics = _totals(trades)
    metrics.update(initial=principal, equity=equity, pnl=metrics["netPnl"], maxDrawdownPct=max_drawdown,
                   skippedMinSize=skipped, skippedCooldown=skipped_cooldown,
                   byDirection={d: _totals([t for t in trades if t["direction"] == d]) for d in SIGNS},
                   bySymbol={s: _totals([t for t in trades if t["symbol"] == s]) for s in markets})
    metrics = _out(metrics)
    return dict(metrics=metrics, summary=metrics, trades=_out(trades))


def contract_replay(minutes, events, spec, funding, *, start, end, direction="both", initial=700,
                    swing=False, risk_pct=None):
    symbol = spec.get("ctValCcy")
    sample = dict(bars=minutes, instrument=spec, funding=funding)
    return contract_portfolio({symbol: sample}, {symbol: events}, start=start, end=end,
                              direction=direction, initial=initial, swing=swing, risk_pct=risk_pct)
