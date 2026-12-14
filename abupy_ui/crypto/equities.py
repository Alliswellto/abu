"""Read-only Yahoo Finance one-minute quotes from each stock's regular US session."""
import json
import math
import time
from datetime import datetime
from http.client import HTTPException
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


EQUITIES = {"MU": "美光", "NVDA": "英伟达", "SNDK": "闪迪", "TSLA": "特斯拉"}
NEW_YORK = ZoneInfo("America/New_York")


def _price(value):
    if type(value) in (int, float) and math.isfinite(value) and value > 0:
        return value
    return None


def _periods(meta):
    # With pre/post disabled Yahoo normally returns [[regular period], ...].
    # It can also supply named session lists, or just the current regular period.
    days = meta.get("tradingPeriods", [])
    if isinstance(days, dict):
        days = days.get("regular", [])
    periods = {(period["start"], period["end"]) for day in days for period in day
               if 0 < period["start"] < period["end"]}
    current = meta.get("currentTradingPeriod", {}).get("regular")
    if current and 0 < current["start"] < current["end"]:
        periods.add((current["start"], current["end"]))
    return sorted(periods, reverse=True)


def _quote(symbol, packet, now):
    try:
        result = packet["chart"]["result"][0]
        meta = result["meta"]
        if (meta["symbol"] != symbol or meta["currency"] != "USD" or meta["dataGranularity"] != "1m"
                or meta["exchangeTimezoneName"] != "America/New_York"):
            raise ValueError("美股数据的代码、货币、时区或周期不符。")
        periods = _periods(meta)
        fields = result["indicators"]["quote"][0]
        ticks = [(t, _price(opening), close) for t, opening, close in
                 zip(result.get("timestamp", []), fields["open"], fields["close"])
                 if type(t) is int and 0 < t <= now and _price(close) is not None]
        # A latest trade can share a timestamp with its chart bar.
        ticks.sort(key=lambda tick: tick[0])
    except (AttributeError, IndexError, KeyError, TypeError) as error:
        raise ValueError("未取得有效的美股常规时段数据。") from error

    market_time = meta.get("regularMarketTime")
    market_price = _price(meta.get("regularMarketPrice"))
    for start, end in periods:
        # The chart sometimes appends a closing-auction quote exactly at the end.
        # The regular quote metadata may timestamp that same print seconds later.
        session = [(t, op, cl) for t, op, cl in ticks if start <= t <= end]
        has_meta_tick = (type(market_time) is int and start <= market_time < end + 60
                         and market_time <= now and market_price is not None)
        if session or has_meta_tick:
            break
    else:
        raise ValueError("该股票尚无可用的常规交易时段报价。")

    bars = {}
    opening = None
    for t, op, close in session:
        if t == start and opening is None and op is not None:
            opening = op
        if t < end:
            bars[t // 60 * 60] = close
    last_time, _, last_price = session[-1] if session else (0, None, None)
    if has_meta_tick and market_time >= last_time:
        last_time, last_price = market_time, market_price
        if last_time < end:
            bars[last_time // 60 * 60] = last_price

    # A delayed final observation can still belong to an unfinished minute.
    # For today's session use the provider's progress, not the polling time.
    session_date = datetime.fromtimestamp(start, NEW_YORK).date()
    historical = session_date < datetime.fromtimestamp(now, NEW_YORK).date()
    confirmed_through = end if historical else last_time
    points = [[t * 1000, value] for t, value in sorted(bars.items())]
    closed = [point for point in points if point[0] + 60000 <= confirmed_through * 1000]
    previous = _price(meta.get("previousClose")) if has_meta_tick else None
    if previous is None:
        previous_end = next((b for a, b in periods if b <= start), None)
        previous = next((cl for t, op, cl in reversed(ticks) if t == previous_end), None)
    return dict(price=last_price, ts=last_time * 1000, open=opening, points=points, closed=closed,
                previousClose=previous,
                sessionStart=start * 1000, sessionEnd=end * 1000, sessionDate=session_date.isoformat(),
                source="Yahoo Finance", currency="USD", timeZone="America/New_York")


def _chart(symbol, interval, span):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?interval={interval}&range={span}&includePrePost=false")
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "ABU-Market/1.0"})
    with urlopen(request, timeout=8) as response:
        return json.load(response)


def fetch_equity(symbol):
    if symbol not in EQUITIES:
        raise ValueError("不支持的美股代码。")
    packet = _chart(symbol, "1m", "5d")
    quote = _quote(symbol, packet, now=time.time())
    if quote["previousClose"] is not None:
        return quote
    # The minute immediately before the close may omit the closing auction.
    # If neither metadata nor an auction print is present, use that day's
    # regular daily close (not dividend-adjusted close or chartPreviousClose).
    periods = _periods(packet["chart"]["result"][0]["meta"])
    prior_session = next((a for a, b in periods if b * 1000 <= quote["sessionStart"]), None)
    if prior_session is not None:
        prior_date = datetime.fromtimestamp(prior_session, NEW_YORK).date()
        try:
            daily = _chart(symbol, "1d", "1mo")["chart"]["result"][0]
            meta = daily["meta"]
            if (meta["symbol"], meta["currency"], meta["dataGranularity"]) == (symbol, "USD", "1d"):
                for ts, close in zip(daily["timestamp"], daily["indicators"]["quote"][0]["close"]):
                    if datetime.fromtimestamp(ts, NEW_YORK).date() == prior_date:
                        quote["previousClose"] = _price(close)
                        break
        except (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError, OverflowError):
            pass  # Failure of the comparison price must not discard the current session.
    return quote
