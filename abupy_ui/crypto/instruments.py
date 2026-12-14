"""Read-only quotes that do not belong to the selected crypto account or venue."""
import logging
from http.client import HTTPException
from threading import Lock
from time import monotonic

from .bitway import fetch_bitway
from .equities import EQUITIES, fetch_equity

LOG = logging.getLogger(__name__)
INSTRUMENTS = [
    {"symbol": "BTW", "name": "Bitway", "kind": "crypto", "source": "Binance Alpha", "currency": "USDT",
     "url": "https://www.binance.com/en/price/bitway-btw"},
    *({"symbol": symbol, "name": name, "kind": "equity", "source": "Yahoo Finance", "currency": "USD",
       "url": f"https://finance.yahoo.com/quote/{symbol}/"}
      for symbol, name in EQUITIES.items()),
]


class QuoteUnavailable(Exception):
    pass


class InstrumentQuotes:
    def __init__(self):
        self._locks = {row["symbol"]: Lock() for row in INSTRUMENTS}
        self._cache = {}

    def get(self, symbol):
        if symbol not in self._locks:
            raise ValueError("请选择列表中的标的。")
        # Requests for the same instrument share a refresh, even across browser tabs.
        with self._locks[symbol]:
            expires, quote = self._cache.get(symbol, (0, None))
            if monotonic() >= expires:
                try:
                    quote = fetch_equity(symbol) if symbol in EQUITIES else fetch_bitway(symbol)
                except (OSError, HTTPException, ValueError, RuntimeError) as exc:
                    LOG.warning("Could not refresh %s: %s", symbol, exc)
                    quote = None
                self._cache[symbol] = (monotonic() + (25 if quote is not None else 5), quote)
            if quote is None:
                raise QuoteUnavailable(f"{symbol} 行情暂时无法获取，请稍后重试。")
            return quote
