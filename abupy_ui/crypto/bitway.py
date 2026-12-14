"""Read-only Bitway/USDT ticker and one-minute candlesticks on Binance Alpha."""
import time

from .market import CLOSED_COUNT, MINUTE, _positive
from .venue_feed import _get


_BASE = "https://www.binance.com/bapi/defi/v1/public/alpha-trade/"
# Binance Alpha token list: Bitway on BSC, 0x444045b0ee1ee319a660a5e3d604ca0ffa35acaa.
_PAIR = "ALPHA_778USDT"


def _data(endpoint, params):
    packet, stamp = _get(_BASE + endpoint, dict(symbol=_PAIR, **params))
    if (not isinstance(packet, dict) or packet.get("code") != "000000" or
            packet.get("success") is not True or stamp > time.time() * 1000 + 5000):
        raise ValueError("币安 Alpha 未返回有效的 Bitway 行情。")
    return packet.get("data"), stamp


def fetch_bitway(symbol):
    if symbol != "BTW":
        raise ValueError("不支持的 Bitway 交易对。")
    ticker, stamp = _data("ticker", {})
    if not isinstance(ticker, dict) or ticker.get("symbol") != _PAIR:
        raise ValueError("币安 Alpha 返回的交易对不符。")
    try:
        price, opening = _positive(ticker["lastPrice"]), _positive(ticker["openPrice"])
        tick_time = int(ticker["closeTime"])
    except (TypeError, KeyError, OverflowError, ValueError) as error:
        raise ValueError("Bitway 最近成交价或 24 小时开盘价无效。") from error
    if not 0 < tick_time <= stamp + 5000:
        raise ValueError("Bitway 报价的时间戳无效。")

    rows, stamp = _data("klines", {"interval": "1m", "limit": CLOSED_COUNT + 1})
    if not isinstance(rows, list):
        raise ValueError("Bitway 分钟线不可用。")
    bars = {}
    for row in rows:
        try:
            minute, close, end = int(row[0]), _positive(row[4]), int(row[6])
            if 0 < minute <= stamp and minute % MINUTE == 0 and end == minute + MINUTE - 1:
                bars[minute] = close
        except (TypeError, ValueError, IndexError, KeyError, OverflowError):
            continue
    if not bars:
        raise ValueError("Bitway 分钟线不可用。")
    points = [[t, bars[t]] for t in sorted(bars)]
    closed = [point for point in points if point[0] + MINUTE <= stamp]
    return dict(price=price, ts=tick_time, open=opening, points=points, closed=closed[-CLOSED_COUNT:],
                previousClose=None, source="Binance Alpha", currency="USDT")
