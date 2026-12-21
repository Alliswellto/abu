"""Offline BTC/ETH execution experiments. No orders or exchange connections."""
from dataclasses import dataclass
from decimal import Decimal as D, ROUND_CEILING, ROUND_FLOOR

import numpy as np

from . import contract_replay as engine
from .cycle import COOLDOWN
from .timing import FIVE, MINUTE

ZERO = D(0)
CAPITAL = D(700)
HOLD = engine.CYCLE_HOLD // MINUTE
RULES = dict(touch="上轮触价", strong="强收盘", confirm="分钟确认", retest="等回落",
             trail="跟踪止损", retestTrail="等回落再跟踪", strongTrail="强收盘再跟踪")
EXPLORATORY = dict(regime="按双币日线跟踪", floor="余仓移到开仓价")
CASES = dict(base="正常", fee="加费", late="参考滞后", nextOpen="成交延后",
             joint="加费和参考滞后", allShock="三项叠加")


@dataclass(frozen=True)
class Costs:
    """Per-side execution assumptions for a single offline replay."""
    fee: D
    slip: D

    def __post_init__(self):
        if any(not isinstance(v, D) or not v.is_finite() or not ZERO <= v < 1
               for v in (self.fee, self.slip)):
            raise ValueError("单边手续费和滑点应为 0 到 1 之间的有限小数，不含 1。")


class MissingMark(ValueError):
    """The archived minute is insufficient to rule out a forced exit."""


@dataclass(frozen=True)
class Management:
    """Opt-in variants of the floor study, including its original defaults."""
    quarters: int = 2
    target_r: D = D(1)
    stop_atr: int = 3
    lock: str = "floor"
    reinvest: bool = False
    stop_mode: str = "atr"
    take_profit: str = "market"

    def __post_init__(self):
        if (type(self.quarters) is not int or not 0 <= self.quarters <= 4
                or type(self.stop_atr) is not int or self.stop_atr <= 0
                or not isinstance(self.target_r, D) or not self.target_r.is_finite()
                or self.target_r <= 0 or self.lock not in ("floor", "steps", "trail", "equivalent")
                or (self.lock == "equivalent" and self.quarters != 1)
                or self.stop_mode not in ("atr", "signal", "guard", "symmetric", "close5", "close15")
                or self.take_profit not in ("market", "limit", "queue", "limitRetry", "queueRetry")
                or (self.take_profit != "market" and self.quarters not in (1, 2, 3))
                or type(self.reinvest) is not bool):
            raise ValueError("止盈比例、止损、保护规则或仓位设置无效。")


DEFAULT = Management()


@dataclass
class Coin:
    bars: np.ndarray  # OHLCV, one column per UTC minute
    marks: np.ndarray  # OHLC
    funding: dict  # settlement minute -> signed payment per coin before side
    spec: dict


@dataclass
class Market:
    origin: int
    start: int
    end: int
    coins: dict

    def __post_init__(self):
        if (self.origin % (480 * MINUTE) or self.start % MINUTE or self.end % MINUTE
                or not self.origin <= self.start < self.end):
            raise ValueError("分钟回放起点必须对齐 UTC 八小时结算边界。")

    def stamp(self, i):
        return self.origin + i * MINUTE

    def index(self, t):
        return (t - self.origin) // MINUTE


def touches(market, orders, *, eth_first=False, allow_shorts=False):
    """One hit per signal. Prefer opening gaps to intraminute touches."""
    hits = []
    for symbol, events in orders.items():
        o, h, low, _, v = market.coins[symbol].bars
        for event in events:
            t = event["time"]
            short = event["direction"] == "short"
            if (short and not allow_shorts) or not market.start <= t < market.end:
                continue
            if t % FIVE or t < market.origin + FIVE:
                raise ValueError("信号时间必须对齐已收盘的 5 分钟线。")
            if "marketAt" in event:
                # A scheduled open never consults high or low for a trigger.
                when = event["marketAt"]
                if type(when) is not int or when % MINUTE or when < t:
                    raise ValueError("计划成交时间必须为信号形成后的整分钟。")
                if when < market.end and v[market.index(when)] > 0:
                    hits.append((market.index(when), False, -event["score"],
                                 symbol != ("ETH" if eth_first else "BTC"), symbol, event))
                continue
            start, expiry = event.get("touchWindow", (t, t + FIVE))
            if "touchWindow" in event and (
                    not isinstance(start, int) or not isinstance(expiry, int)
                    or start < t or start >= expiry or start % MINUTE or expiry % MINUTE):
                raise ValueError("触价有效期需要对齐整分钟且晚于或等于信号时间。")
            for i in range(market.index(start), market.index(min(expiry, market.end))):
                if v[i] > 0 and (low[i] <= event["level"] if short else h[i] >= event["level"]):
                    intrabar = o[i] > event["level"] if short else o[i] < event["level"]
                    hits.append((i, intrabar, -event["score"],
                                 symbol != ("ETH" if eth_first else "BTC"), symbol, event))
                    break
    return sorted(hits, key=lambda row: row[:4])


def _entry(coin, event, hit, rule, delayed, end):
    """Return (execution minute or None, reference, first unreserved minute)."""
    o, _, low, close, v = coin.bars
    if "marketAt" in event:
        if rule != "floor":
            raise ValueError("定时入场仅适用于独立的开仓价保护回放。")
        i = hit + int(delayed)
        if i >= end or v[i] <= 0:
            return None, None, i + 1
        return i, float(o[i]), i + 1
    level = event["level"]
    if rule == "confirm" and close[hit] <= level:
        return None, None, hit + 1
    if rule in ("retest", "retestTrail"):
        first = hit + 1 + delayed
        until = min(first + 5, end)
        through = float(D(str(level)) - coin.spec["tickSz"])
        for i in range(first, until):
            if v[i] > 0 and low[i] <= through:
                return i, min(float(o[i]), through), i + 1
        return None, None, until
    i = hit + delayed + (rule == "confirm")
    if i >= end or v[i] <= 0:
        return None, None, i + 1
    trigger = min if event["direction"] == "short" else max
    return i, float(o[i]) if i > hit else trigger(float(o[i]), level), i + 1


def _position(coin, symbol, event, stamp, ref, equity, fee, risk, management=DEFAULT, *,
              signal_edge=None, levels=None, notional_cap=None, slip_rate=engine.SLIP_RATE):
    # Charge fees against wallet cash, leaving a 1% notional funding buffer.
    limit = equity * D("2.5") if management.reinvest else D(1750)
    budget = min(limit, equity / (D(".11") + fee))
    if notional_cap is not None:
        budget = min(budget, notional_cap)
        if budget <= 0:
            return None
    px = D(str(ref))
    atr = D(str(event["atr"]))
    distance = max(3 * atr, px * D(".009"))
    initial_stop = max(management.stop_atr * atr, px * D(".009"))
    side = engine.SIGNS[event["direction"]]
    if levels is not None:
        stop, target = levels
        initial_stop, distance = side * (px - stop), side * (target - px)
        if min(initial_stop, distance) <= 0 or management.target_r != 1:
            raise ValueError("结构价位必须分居入场价两侧，且不得再次放大目标。")
    elif management.stop_mode == "signal":
        if signal_edge is None or not np.isfinite(signal_edge):
            raise ValueError("信号 K 线的止损参考价缺失。")
        gap = side * (px - D(str(signal_edge))) + atr
        initial_stop = min(distance, max(gap, px * D(".009")))
    elif management.stop_mode == "symmetric":
        distance = initial_stop
    if initial_stop >= px or (event["direction"] == "short" and distance * management.target_r >= px):
        return None
    plan = dict(direction=event["direction"], entryReference=ref, entryTime=stamp,
                stopPrice=float(px - side * initial_stop))
    # The shared sizing routine uses its supplied cash for both caps.
    cash = budget * (1 + fee)
    fraction = equity * risk / cash if risk is not None else None
    pos, _ = engine._size_entry(symbol, coin.spec, plan, cash, risk_fraction=fraction,
                                swing=True, fee_rate=fee, slip_rate=slip_rate)
    if pos:
        tick = coin.spec["tickSz"]
        pos["distance"] = distance
        rounding = ROUND_CEILING if side > 0 else ROUND_FLOOR
        pos["target"] = float(((px + side * distance * management.target_r) / tick).to_integral_value(rounding=rounding) * tick)
    return pos


def _protected_stop(pos, close, tick, lock):
    """Treat the filled entry as the minimum protection after activation."""
    side = engine.SIGNS[pos["direction"]]
    price = D(str(close))
    distance, entry = pos["distance"], pos["entryPrice"]
    if lock == "steps":
        ref = D(str(pos["entryReference"]))
        steps = side * (price - ref) // distance
        price = ref + side * steps * distance
    raw = price - side * distance
    rounding = ROUND_FLOOR if side > 0 else ROUND_CEILING
    rounded = (raw / tick).to_integral_value(rounding=rounding) * tick
    return float(max(rounded, entry) if side > 0 else min(rounded, entry))


def liquidation_price(entry, side):
    """Simplified isolated 10x model with flat maintenance, no margin top-up."""
    return float(entry * (1 - side * D(".1")) / (1 - side * D(".004")))


def _fill_threshold(price, side, tick, mode):
    """Only the target triggers a market sale. Resting orders need a trade through."""
    if mode == "market":
        return price
    target = D(str(price))
    depth = 1
    if mode in ("queue", "queueRetry"):
        depth = max(1, (target * D(".0005") / tick).to_integral_value(rounding=ROUND_CEILING))
    return float(target + side * tick * depth)


def _exit(coin, pos, start, end, protection, hold, management=DEFAULT):
    """Locate the exits. Never improve a stop with the current minute's high."""
    o, h, low, c, v = coin.bars
    marks = coin.marks
    tick = coin.spec["tickSz"]
    stop = pos["stopPrice"]
    side = engine.SIGNS[pos["direction"]]
    liq = liquidation_price(pos["entryPrice"], side)
    adverse, favorable = (low, h) if side > 0 else (h, low)
    mark = marks[2 if side > 0 else 1]
    part = None
    armed = guarded = False
    guard = management.stop_mode in ("guard", "close5", "close15")
    if guard:
        interval = {"guard": 1, "close5": 5, "close15": 15}[management.stop_mode]
        confirm = favorable if interval == 1 else c
        reference = D(str(pos["entryReference"]))
        step = pos["distance"] / 3
        protect_at = float(reference + side * 2 * step)
        reduced_stop = float(reference - side * step)
    cut = _cut_quantity(pos["quantity"], coin.spec["lotSz"], management.quarters)
    through = _fill_threshold(pos["target"], side, tick, management.take_profit)
    retry = management.take_profit in ("queueRetry", "limitRetry")
    pending = False
    expiry = min(start + hold, end)
    for i in range(start, expiry):
        if not np.isfinite(mark[i]):
            raise MissingMark(f"持仓分钟 {i} 缺标记价。")
        if side * (mark[i] - liq) <= 0:
            return part, i, "liquidation", liq
        if v[i] > 0 and side * (adverse[i] - stop) <= 0:
            why = "stop"
            if side * (stop - pos["stopPrice"]) > 0:
                why = "guard" if guarded and not armed else protection
                if protection == "floor" and side * (stop - float(pos["entryPrice"])) > 0:
                    why = management.lock
            if i > start and side * (o[i] - stop) <= 0:
                return part, i, why + "_gap", float(o[i])
            return part, i, why, stop
        eligible = (not armed and start < i < expiry - 1 and v[i] > 0
                    and (cut > 0 or management.quarters == 0))
        if eligible and not pending and side * (favorable[i] - through) < 0:
            # An unfilled touch can schedule a reduction for the next traded
            # minute's close. Stops still win any intraminute ambiguity.
            pending = retry and side * (favorable[i] - pos["target"]) >= 0
        elif eligible:
            if cut == pos["quantity"]:
                better = max if side > 0 else min
                return None, i, "target", better(pos["target"], float(o[i]))
            armed = True
            part = i if cut > 0 else None
            if protection == "floor":
                stop = float(pos["entryPrice"])
                if management.lock == "equivalent":
                    raw = (2 * pos["entryPrice"] + D(str(pos["target"]))) / 3
                    rounding = ROUND_CEILING if side > 0 else ROUND_FLOOR
                    stop = float((raw / tick).to_integral_value(rounding=rounding) * tick)
        # Reaching the intermediate level can only protect subsequent minutes.
        if (guard and not (armed or guarded) and i > start and (i+1) % interval == 0
                and v[i] > 0 and side * (confirm[i] - protect_at) >= 0):
            guarded = True
            if side * (reduced_stop - stop) > 0:
                stop = reduced_stop
        if (armed and protection == "floor" and management.lock in ("steps", "trail")
                and (i + 1) % 15 == 0 and v[i] > 0):
            candidate = _protected_stop(pos, c[i], tick, management.lock)
            stop = max(stop, candidate) if side > 0 else min(stop, candidate)
        if protection == "trail" and part is not None and (i + 1) % 15 == 0:
            raw = D(str(c[i])) - pos["distance"]
            stop = max(stop, float((raw / tick).to_integral_value(rounding=ROUND_FLOOR) * tick))
    if v[expiry-1] <= 0:
        raise ValueError("到期分钟无成交，无法按收盘价退出。")
    why = "timeout" if start + hold <= end else "window_end"
    return part, expiry - 1, why, float(c[expiry-1])


def _cut_quantity(quantity, step, quarters):
    return (quantity * quarters // (4 * step)) * step


def _trade(market, symbol, event, hit, start, price, equity, peak, fee, protection, hold, risk,
           management=DEFAULT, trace=None, *, levels=None, notional_cap=None, slip_rate=engine.SLIP_RATE):
    coin = market.coins[symbol]
    edge = None
    if management.stop_mode == "signal":
        end = market.index(event["time"])
        edge = (coin.bars[2, end-5:end].min() if event["direction"] == "long"
                else coin.bars[1, end-5:end].max())
    pos = _position(coin, symbol, event, market.stamp(start), price, equity, fee, risk, management,
                    signal_edge=edge, levels=levels, notional_cap=notional_cap, slip_rate=slip_rate)
    if not pos:
        return None
    side = engine.SIGNS[pos["direction"]]
    part, last, reason, ref = _exit(coin, pos, start, market.index(market.end), protection, hold, management)
    exit_at = last if reason.endswith("_gap") else last + 1
    q, entry = pos["quantity"], pos["entryPrice"]
    tick, step = coin.spec["tickSz"], coin.spec["lotSz"]
    cut = split_fee = realized = ZERO
    split_price = None
    slip = pos["slippage"]
    fallback = False
    if part is not None:
        cut = _cut_quantity(q, step, management.quarters)
        through = _fill_threshold(pos["target"], side, tick, management.take_profit)
        favorable = coin.bars[1 if side > 0 else 2, part]
        if management.take_profit == "market":
            best = max if side > 0 else min
            trigger = D(str(best(pos["target"], float(coin.bars[0, part]))))
            split_price = engine._fill_price(trigger, side < 0, tick, slip_rate=slip_rate)
        elif side * (favorable - through) < 0:
            fallback = True
            trigger = D(str(coin.bars[3, part]))
            split_price = engine._fill_price(trigger, side < 0, tick, slip_rate=slip_rate)
        else:
            # No maker discount or favorable gap improvement in this model.
            trigger = split_price = D(str(pos["target"]))
        split_fee = split_price * cut * fee
        realized = side * (split_price - entry) * cut - split_fee
        slip += side * (trigger - split_price) * cut
    if reason == "liquidation":
        final, final_fee = entry * (1 - side * D(".1")), ZERO
    else:
        final = engine._fill_price(D(str(ref)), side < 0, tick, slip_rate=slip_rate)
        final_fee = (q - cut) * final * fee
        slip += side * (D(str(ref)) - final) * (q - cut)

    # Settlement is at minute open. A reduction inside that minute is later.
    opening = equity - pos["entryFee"]
    minutes = np.arange(start, last)
    cash = np.zeros(minutes.size)
    fund = ZERO
    for z in range((start // 480 + 1) * 480, last + 1, 480):
        quantity = q - cut if part is not None and z > part else q
        if z not in coin.funding or not coin.funding[z].is_finite():
            raise ValueError("持仓期间的资金费结算数据缺失。")
        paid = side * coin.funding[z] * quantity
        fund -= paid
        if opening - q * entry / 10 + fund < 0:
            raise ValueError("钱包余额不足以支付资金费。")
        cash[minutes >= z] -= float(paid)
    held = np.full(minutes.size, float(q))
    if part is not None:
        cash[minutes >= part] += float(realized)
        held[minutes >= part] = float(q - cut)
    fees = pos["entryFee"] + split_fee + final_fee
    net = realized + side * (final - entry) * (q - cut) + fund - pos["entryFee"] - final_fee
    marks = coin.marks[3, minutes]
    values = np.r_[peak, float(opening), float(opening) + cash + side * held * (marks - float(entry)),
                   float(equity + net)]
    if not np.isfinite(values).all():
        raise ValueError("持仓权益无效。")
    highs = np.maximum.accumulate(values)
    trade = dict(symbol=symbol, signal=event["time"], hit=market.stamp(hit),
                 entry=market.stamp(start), price=entry, q=q, stop=pos["stopPrice"],
                 partAt=market.stamp(part+1) if part is not None else None,
                 partQ=cut, partPrice=split_price, exit=market.stamp(exit_at),
                 exitPrice=final, reason=reason, fees=fees, slip=slip, funded=fund,
                 net=net, balance=equity + net, dd=float(100 * (1 - values / highs).max()),
                 loss=float((highs - values).max()))
    if management.take_profit != "market":
        trade["fallback"] = fallback
    if trace is not None:
        # Omit the prior high. Include entry cash, every minute mark and the exit.
        trace(dict(trade, plannedRisk=pos["plannedRisk"], reference=price, atr=event["atr"],
                   riskLimit=risk, target=pos["target"]), side, start, last, values[1:])
    return trade, float(highs[-1]), last + 1


def weak_market(market, stamp):
    """A supplementary exit experiment. Ignore the unfinished UTC day."""
    end = market.index(stamp) // 1440 * 1440
    if end < 20 * 1440:
        return False
    for symbol in ("BTC", "ETH"):
        closes = market.coins[symbol].bars[3, end-20*1440+1439:end:1440]
        if closes[-1] <= closes.mean():
            return True
    return False


def replay(market, orders, rule, case, *, eth_first=False, allow_shorts=False, risk=None,
           hold=HOLD, cooldown=COOLDOWN, management=DEFAULT, by_side=None, trace=None, on_touch=None,
           after_loss_risk=None, entry_levels=None, order_policy=None, entry_model=None, costs=None):
    """Default to the original long-only study. Short breakouts use touch or floor exits."""
    by_side = {} if by_side is None else by_side
    for (symbol, side), (minutes, settings) in by_side.items():
        if (symbol not in market.coins or side not in engine.SIGNS or type(minutes) is not int
                or minutes <= 0 or not isinstance(settings, Management)):
            raise ValueError("按币种和方向设置的退出规则无效。")
    if (management != DEFAULT or by_side or order_policy is not None) and rule != "floor":
        raise ValueError("退出与复投对照只适用于开仓价保护研究。")
    if allow_shorts and rule not in ("touch", "floor"):
        raise ValueError("双向回放仅支持触价或减仓后移至开仓价。")
    risk = None if risk is None else D(str(risk))
    after_loss_risk = None if after_loss_risk is None else D(str(after_loss_risk))
    if hold <= 0 or cooldown < 0 or any(
            v is not None and (not v.is_finite() or not ZERO < v <= 1) for v in (risk, after_loss_risk)):
        raise ValueError("持仓时限、冷却或止损风险参数无效。")
    if (rule not in RULES and rule not in EXPLORATORY) or case not in CASES:
        raise ValueError("未知的交易规则或成交条件。")
    fee = D(".0015") if case in ("fee", "joint", "allShock") else engine.FEE_RATE
    if costs is not None:
        if not isinstance(costs, Costs) or case != "base":
            raise ValueError("自定义成本仅用于正常情景，不能覆盖压力测试。")
        fee = costs.fee
    slip = costs.slip if costs is not None else engine.SLIP_RATE
    delayed = case in ("nextOpen", "allShock")
    trail = rule in ("trail", "strongTrail", "retestTrail")
    ready = dict.fromkeys(orders, market.start)
    equity, peak, free = CAPITAL, float(CAPITAL), market.index(market.start)
    trades = []
    enter = _entry if entry_model is None else entry_model
    for hit, _, _, _, symbol, event in touches(market, orders, eth_first=eth_first, allow_shorts=allow_shorts):
        stamp = market.stamp(hit)
        block = "busy" if hit < free else "cooldown" if stamp < ready[symbol] else None
        if on_touch is not None:
            on_touch(stamp, block)
        if block or equity <= 0:
            continue
        coin = market.coins[symbol]
        if rule in ("strong", "strongTrail"):
            i = market.index(event["time"])
            low = coin.bars[2, i-5:i].min()
            high = coin.bars[1, i-5:i].max()
            if coin.bars[3, i-1] < (low + high) / 2:
                continue
        i, ref, until = enter(coin, event, hit, rule, delayed, market.index(market.end))
        free = until
        if i is None:
            continue
        levels = None
        if entry_levels is not None:
            accepted, levels = entry_levels(symbol, event, i, ref, fee)
            if not accepted:
                # Do not exclude a simultaneous candidate when no order was sent.
                free = i
                continue
        follow = trail or (rule == "regime" and weak_market(market, event["time"]))
        protection = "trail" if follow else "floor" if rule == "floor" else None
        duration, settings = by_side.get((symbol, event["direction"]), (hold, management))
        budget = risk
        if order_policy is not None:
            duration, settings, cap = order_policy(symbol, event)
            if (type(duration) is not int or duration <= 0 or not isinstance(settings, Management)
                    or (cap is not None and (not isinstance(cap, D) or not cap.is_finite() or not ZERO < cap <= 1))):
                raise ValueError("逐单退出计划或风险预算无效。")
            if cap is not None:
                budget = min(budget, cap) if budget is not None else cap
        if after_loss_risk is not None and trades and trades[-1]["net"] < 0:
            budget = min(budget, after_loss_risk) if budget is not None else after_loss_risk
        result = _trade(market, symbol, event, hit, i, ref, equity, peak, fee, protection,
                        duration, budget, settings, trace, levels=levels, slip_rate=slip)
        if not result:
            continue
        t, peak, free = result
        equity = t["balance"]
        ready[symbol] = t["exit"] + cooldown
        if allow_shorts:
            t["direction"] = event["direction"]
            t["source"] = event.get("source", "breakout")
        t["trailing"] = follow
        trades.append(engine._out(t))
    wins = sorted((t["net"] for t in trades if t["net"] > 0), reverse=True)
    net = float(equity - CAPITAL)
    return dict(trades=trades, n=len(trades), wins=len(wins), net=net,
                dd=max((t["dd"] for t in trades), default=0.),
                loss=max((t["loss"] for t in trades), default=0.),
                w1=net-sum(wins[:1]), w5=net-sum(wins[:5]),
                liquidations=sum(t["reason"] == "liquidation" for t in trades))
