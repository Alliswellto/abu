"""Asymmetric follow-up to the 5m/15m cycle replay, with no account connections."""
from . import cycle
from .timing import FIVE, FIFTEEN


LABELS = dict(split="强动量多单与回吐保护空单", baseline="第二轮原组合",
              guard="仅增加空单保护", longOnly="仅强动量多单", lock="盘中利润保护（探索）")
GUARD_REASON = ("只在 15 分钟收盘检查。估算净利润首次达到一轮往返成本后，"
                "若后续收盘估算净利润降至零或以下，下一分钟开盘回补。")


LOCK_REASON = ("只在 15 分钟收盘估计净利润达到一轮成本时设置回补触发价。按当时已结算资金费，"
               "以半轮成本为净利润目标，从下一分钟起有效。跳空和后续资金费可能造成亏损。")


def momentum_longs(candidates, medium):
    """The control arm has already checked the 5m MA and both lagged 48h moves."""
    levels = {r["time"]: r for r in medium}
    for event in candidates:
        if event["direction"] != "long":
            continue
        t = event["time"]
        trend = levels.get(t - t % FIFTEEN)
        if not trend or not trend["maSlow"] or not trend["atr"] or trend["atr"] <= 0:
            continue
        multiple = (event["price"] - trend["maSlow"]) / trend["atr"]
        if multiple > 3:
            reason = (f"收盘高于已完成的 15 分钟 MA20 共 {multiple:.3f} 倍 ATR14，"
                      "超过 3 倍，动量多单不要求增仓。")
            yield dict(event, reasons=event["reasons"] + [reason])


def books(five, fast, medium, interest, *, delay=FIVE):
    """Only trade symbols with an archive. Both coins are needed for confirmation."""
    if not interest or not set(interest) <= set(five):
        raise ValueError("未提供需要交易的合约持仓量数据。")
    raw = {s: cycle.events(five[s], fast[s], medium[s], interest[s], delay=delay) for s in interest}

    def aligned(name):
        orders = {s: raw[s][name] if s in raw else [] for s in five}
        return cycle.aligned(orders, five, delay=delay)

    baseline, prices = aligned("cycle"), aligned("control")
    guarded, split, longs = {}, {}, {}
    for symbol, events in baseline.items():
        armed = [dict(p, reasons=p["reasons"] + [GUARD_REASON])
                 if p["direction"] == "short" else p for p in events]
        guarded[symbol] = armed
        long_orders = list(momentum_longs(prices[symbol], medium[symbol]))
        longs[symbol] = long_orders
        shorts = [p for p in armed if p["direction"] == "short"]
        # Opposite 48h conditions are mutually exclusive at any one timestamp.
        split[symbol] = sorted(long_orders + shorts, key=lambda e: e["time"])
    lock = {s: [dict(p, reasons=p["reasons"][:-1] + [LOCK_REASON]) if p["direction"] == "short" else p
                for p in points] for s, points in split.items()}
    return dict(split=split, baseline=baseline, guard=guarded, longOnly=longs, lock=lock)


def annotate(row, result):
    """Keep the original order reasons immutable when attaching later observations."""
    for fill, trade in zip(row["fills"], result["trades"]):
        if "guardArmedAt" not in trade:
            continue
        details = {key: trade[key] for key in ("guardArmedAt", "guardArmNet", "guardThreshold",
                                               "guardExitAt", "guardTriggerNet") if key in trade}
        why = (f"持仓后，估算净利润达到 {trade['guardArmNet']:.3f} U，"
               f"超过或等于本笔保护门槛 {trade['guardThreshold']:.3f} U。")
        if "profitStop" in trade:
            details.update(profitStop=trade["profitStop"], guardTarget=trade["guardTarget"])
            why += (f"从下一分钟起回补触发价为 {trade['profitStop']:.8g}，"
                    f"当时的目标净额为 {trade['guardTarget']:.3f} U。")
        if "guardExitAt" in trade:
            why += f"随后估算净利润降至 {trade['guardTriggerNet']:.3f} U，触发回补。"
            if trade["exitReason"] == "stop_gap":
                why += "实际开盘已跳过止损价，按跳空止损处理。"
        fill.update(details, reasons=fill["reasons"] + [why])
