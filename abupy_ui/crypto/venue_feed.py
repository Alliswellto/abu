"""Public market data for the venue selected on the live order ticket."""
import json
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .market import CLOSED_COUNT, COINS, LOG, MINUTE, MarketFeed, _positive


BINANCE = {"spot": "https://api.binance.com/api/v3", "perp": "https://fapi.binance.com/fapi/v1"}
BINANCE_WS = {"spot": "wss://data-stream.binance.vision", "perp": "wss://fstream.binance.com/market"}
OKX = "https://openapi.okx.com/api/v5/market"


def _get(url, params):
    request = Request(url + "?" + urlencode(params),
                      headers={"Accept": "application/json", "User-Agent": "ABU-Trader/1.0"})
    with urlopen(request, timeout=6) as response:
        stamp = int(parsedate_to_datetime(response.headers["Date"]).timestamp() * 1000)
        return json.load(response), stamp


def _okx_rows(packet):
    if packet.get("code") != "0" or not isinstance(packet.get("data"), list):
        raise ValueError("OKX market request failed")
    return packet["data"]


class VenueFeed(MarketFeed):
    def __init__(self, venue):
        if venue not in ("binance", "okx"):
            raise ValueError("未知行情来源")
        super().__init__()
        self.venue = venue
        self._coins = {market: {self._instrument(market, coin): coin for coin in COINS}
                       for market in ("spot", "perp")}

    def _instrument(self, market, coin):
        if self.venue == "binance":
            return coin + "USDT"
        return coin + ("-USDT" if market == "spot" else "-USDT-SWAP")

    def _subscription(self, market):
        pairs = self._coins[market]
        if self.venue == "binance":
            streams = "/".join(pair.lower() + "@ticker" for pair in pairs)
            return BINANCE_WS[market] + "/stream?streams=" + streams, None
        return "wss://ws.okx.com/ws/v5/public", {
            "op": "subscribe", "args": [{"channel": "tickers", "instId": pair} for pair in pairs]
        }

    def _accept(self, market, pair, last, opening, stamp, stream):
        coin = self._coins[market].get(pair)
        if coin:
            self._store_tick(market, coin, _positive(last), _positive(opening), int(stamp), stream)

    def _message(self, market, packet):
        if self.venue == "binance":
            row = packet.get("data", {})
            if row.get("e") == "24hrTicker":
                self._accept(market, row["s"], row["c"], row["o"], row["E"], True)
        elif packet.get("event") == "error":
            raise ValueError("OKX ticker subscription failed")
        elif packet.get("arg", {}).get("channel") == "tickers":
            for row in packet.get("data", ()):
                self._accept(market, row["instId"], row["last"], row["open24h"], row["ts"], True)

    def _refresh_ticker(self, market, pair):
        if self.venue == "binance":
            row, _ = _get(BINANCE[market] + "/ticker/24hr", {"symbol": pair})
            if row["symbol"] == pair:
                self._accept(market, pair, row["lastPrice"], row["openPrice"], row["closeTime"], False)
        else:
            packet, _ = _get(OKX + "/ticker", {"instId": pair})
            for row in _okx_rows(packet):
                if row["instId"] == pair:
                    self._accept(market, pair, row["last"], row["open24h"], row["ts"], False)

    def _refresh(self, market, coin, history):
        pair = self._instrument(market, coin)
        if self._snapshot_due(market, coin):
            try:
                self._refresh_ticker(market, pair)
            except (OSError, ValueError, TypeError, KeyError) as error:
                LOG.debug("%s %s ticker: %s", self.venue, pair, error)
        if not history or self._stop.is_set():
            return
        if self.venue == "binance":
            rows, stamp = _get(BINANCE[market] + "/klines", dict(symbol=pair, interval="1m", limit=CLOSED_COUNT + 1))
        else:
            packet, stamp = _get(OKX + "/candles", dict(instId=pair, bar="1m", limit=CLOSED_COUNT + 1))
            rows = _okx_rows(packet)
        samples = []
        for row in rows:
            try:
                minute, close = int(row[0]), _positive(row[4])
                if self.venue == "binance":
                    # REST klines carry their scheduled inclusive close time.
                    finished = len(row) > 6 and int(row[6]) == minute + MINUTE - 1
                else:
                    finished = len(row) > 8 and row[8] == "1"
                samples.append((minute, close, finished))
            except (IndexError, KeyError, TypeError, ValueError, OverflowError):
                continue
        self._store_bars(market, coin, samples, stamp)
