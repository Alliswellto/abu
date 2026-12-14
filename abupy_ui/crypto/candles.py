"""Read-only native OHLCV bars. Times are Unix milliseconds with exclusive ends."""
import math
import time
from bisect import bisect_right
from datetime import datetime
from http.client import RemoteDisconnected
from socket import timeout as SocketTimeout
from ssl import SSLEOFError
from urllib.error import HTTPError, URLError

from .bitway import _data as alpha_get
from .equities import EQUITIES, NEW_YORK, _chart as equity_chart, _periods
from .market import COINS, PREFIX, _get as gate_get
from .venue_feed import BINANCE, OKX, _get as public_get, _okx_rows


LIMIT = 250
MINUTES = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}
STOCK_RANGES = {"1m": "5d", "5m": "5d", "15m": "1mo", "30m": "1mo", "1h": "3mo", "1d": "1y"}
NAMES = {"gate": "Gate", "okx": "OKX", "binance": "Binance"}


def candle_intervals(symbol, venue="okx", market="spot"):
    if symbol in EQUITIES:
        return list(STOCK_RANGES)
    if symbol == "BTW":
        return list(MINUTES)
    if symbol not in COINS or venue not in NAMES or market not in PREFIX:
        raise ValueError("不支持的标的、行情源或市场。")
    return list(MINUTES)


def _bar(t, end, o, h, l, c, v, closed):
    o, h, l, c, v = map(float, (o, h, l, c, v))
    if (not all(map(math.isfinite, (o, h, l, c, v))) or t <= 0 or end <= t or v < 0
            or not 0 < l <= min(o, c) <= max(o, c) <= h):
        raise ValueError("无效的 OHLCV 数据。")
    return dict(t=t, end=end, o=o, h=h, l=l, c=c, v=v, closed=closed)


def _okx_candles(pair, period):
    url = OKX + "/candles"
    params = {"instId": pair, "bar": period, "limit": LIMIT}
    try:
        packet, as_of = public_get(url, params)
    except OSError as error:
        # urllib may wrap a connection failure, while reads can raise it directly.
        reason = error.reason if isinstance(error, URLError) else error
        transient = (SocketTimeout, TimeoutError, SSLEOFError, RemoteDisconnected)
        if isinstance(error, HTTPError) or not isinstance(reason, transient):
            raise
        time.sleep(0.2)
        packet, as_of = public_get(url, params)
    if not isinstance(packet, dict):
        raise ValueError("OKX 返回了无效的 K 线数据。")
    return _okx_rows(packet), as_of


def _crypto(symbol, venue, market, interval):
    duration = MINUTES[interval] * 60000
    volume_unit = symbol
    if symbol == "BTW":
        source = "Binance Alpha"
        rows, as_of = alpha_get("klines", {"interval": interval, "limit": LIMIT})
    elif venue == "binance":
        source = NAMES[venue]
        rows, as_of = public_get(BINANCE[market] + "/klines",
                                 {"symbol": symbol + "USDT", "interval": interval, "limit": LIMIT})
    elif venue == "okx":
        source = NAMES[venue]
        pair = symbol + ("-USDT" if market == "spot" else "-USDT-SWAP")
        period = {"1h": "1H", "4h": "4H", "1d": "1Dutc"}.get(interval, interval)
        rows, as_of = _okx_candles(pair, period)
        volume_unit = "张" if market == "perp" else symbol
    else:
        source = NAMES[venue]
        key = "currency_pair" if market == "spot" else "contract"
        rows, as_of = gate_get(PREFIX[market] + "/candlesticks",
                               {key: symbol + "_USDT", "interval": interval, "limit": LIMIT})
        volume_unit = "张" if market == "perp" else symbol

    if not isinstance(rows, list) or as_of > time.time() * 1000 + 5000:
        raise ValueError("行情源返回了无效的 K 线或时间。")
    bars = {}
    for row in rows:
        try:
            if source == "Gate" and market == "perp":
                t = int(row["t"]) * 1000
                values = (row["o"], row["h"], row["l"], row["c"], row["v"])
                final = row.get("w", True) in (True, "true")
            elif source == "Gate":
                t = int(row[0]) * 1000
                # Spot: quote turnover, C, H, L, O, base volume, close flag.
                values = (row[5], row[3], row[4], row[2], row[6])
                final = row[7] in (True, "true")
            else:
                t = int(row[0])
                values = row[1:6]
                if source == "OKX":
                    final = row[8] == "1"
                else:
                    if int(row[6]) != t + duration - 1:
                        continue
                    final = True
            end = t + duration
            if t <= as_of and t % duration == 0:
                bars[t] = _bar(t, end, *values, closed=final and end <= as_of)
        except (TypeError, KeyError, ValueError, IndexError, OverflowError):
            continue
    return bars, source, volume_unit


def _stock_result(symbol, interval, chart):
    result = chart["chart"]["result"][0]
    meta = result["meta"]
    if (meta["symbol"] != symbol or meta["currency"] != "USD" or meta["exchangeTimezoneName"] != "America/New_York"
            or meta["dataGranularity"] not in ({interval, "60m"} if interval == "1h" else {interval})):
        raise ValueError("美股 K 线代码、币种、时区或周期与请求不符。")
    return result


def _equity(symbol, interval):
    query_interval = "60m" if interval == "1h" else interval
    result = _stock_result(symbol, interval, equity_chart(symbol, query_interval, STOCK_RANGES[interval]))
    meta = result["meta"]
    schedule = meta
    if interval == "1d":
        # Yahoo's native daily candles include the auction, but omit the historical
        # session calendar. The hourly endpoint supplies actual hours on half days.
        schedule = _stock_result(symbol, "1h", equity_chart(symbol, "60m", "1y"))["meta"]
    sessions = sorted(_periods(schedule))
    starts = [start for start, _ in sessions]
    now = time.time()
    today = datetime.fromtimestamp(now, NEW_YORK).date()
    fields = result["indicators"]["quote"][0]
    times = result["timestamp"]
    samples = zip(times, *(fields[field] for field in ("open", "high", "low", "close", "volume")))
    duration = MINUTES[interval] * 60
    bars = {}
    through = 0
    regular_tick = meta.get("regularMarketTime")
    if type(regular_tick) is int and regular_tick <= now:
        if any(a <= regular_tick < b + 60 for a, b in sessions):
            through = regular_tick
    for t, o, h, l, c, v in samples:
        try:
            if type(t) is not int or t > now:
                continue
            index = bisect_right(starts, t) - 1
            if index < 0:
                continue
            start, close = sessions[index]
            if not start <= t <= close:
                continue
            if c is not None and math.isfinite(c) and c > 0:
                through = max(through, t)
            if t == close or (t - start) % duration:
                continue  # Closing auction / latest tick is not an additional candle.
            end = min(t + duration, close)
            historical = datetime.fromtimestamp(start, NEW_YORK).date() < today
            bars[t * 1000] = _bar(t * 1000, end * 1000, o, h, l, c, v, closed=historical)
        except (ValueError, TypeError, OverflowError):
            continue
    for bar in bars.values():
        if bar["end"] <= through * 1000:
            bar["closed"] = True
    return bars


def fetch_candles(symbol, venue, market, interval):
    if interval not in candle_intervals(symbol, venue, market):
        raise ValueError("此标的不支持所选 K 线周期。")
    if symbol in EQUITIES:
        try:
            bars = _equity(symbol, interval)
        except (AttributeError, IndexError, KeyError, TypeError) as error:
            raise ValueError("未取得有效的美股 K 线数据。") from error
        source, currency, unit = "Yahoo Finance", "USD", "股"
    else:
        bars, source, unit = _crypto(symbol, venue, market, interval)
        currency = "USDT"
    if not bars:
        raise ValueError("所选周期没有可用 K 线。")
    return {"symbol": symbol, "interval": interval, "source": source, "currency": currency,
            "volumeUnit": unit, "bars": [bars[t] for t in sorted(bars)[-LIMIT:]]}
