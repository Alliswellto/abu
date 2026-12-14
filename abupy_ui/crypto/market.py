"""Shared Gate quotes and one-minute closing prices, in USDT."""
import copy
import json
import logging
import math
import threading
import time
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlsplit, unquote
from urllib.request import Request, getproxies, proxy_bypass, urlopen

try:
    import websocket
except ImportError:  # The HTTP fallback uses only the standard library.
    websocket = None


LOG = logging.getLogger(__name__)
COINS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "ADA")
GATE_PAIRS = {coin + "_USDT": coin for coin in COINS}
PREFIX = {"spot": "spot", "perp": "futures/usdt"}
SOCKETS = {"spot": "wss://api.gateio.ws/ws/v4/", "perp": "wss://fx-ws.gateio.ws/v4/ws/usdt"}
CHANNEL = {"spot": "spot.tickers", "perp": "futures.tickers"}
MINUTE = 60000
CLOSED_COUNT = 80


def _get(path, params):
    request = Request("https://api.gateio.ws/api/v4/" + path + "?" + urlencode(params),
                      headers={"Accept": "application/json", "User-Agent": "ABU-Market/1"})
    with urlopen(request, timeout=6) as response:
        # Gate sets x-out-time (microseconds) when it serves this snapshot.
        micros = response.headers.get("X-Out-Time")
        stamp = (int(micros) // 1000 if micros else
                 int(parsedate_to_datetime(response.headers["Date"]).timestamp() * 1000))
        return json.load(response), stamp


def _positive(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError("expected a finite positive price")
    return number


def _ws_proxy(url):
    """websocket-client reads shell proxy settings but not macOS system proxies."""
    host = urlsplit(url).hostname
    if proxy_bypass(host):
        return {"http_no_proxy": [host]}
    address = getproxies().get("https")
    if not address:
        return {}
    proxy = urlsplit(address if "://" in address else "http://" + address)
    if proxy.scheme not in ("http", "socks4", "socks4a", "socks5", "socks5h") or not proxy.hostname:
        raise ValueError("WebSocket proxy protocol unavailable; using HTTPS polling")
    options = {"http_proxy_host": proxy.hostname, "proxy_type": proxy.scheme,
               "http_proxy_port": proxy.port or (80 if proxy.scheme == "http" else 1080)}
    if proxy.username is not None:
        options["http_proxy_auth"] = (unquote(proxy.username), unquote(proxy.password or ""))
    return options


class MarketFeed:
    def __init__(self):
        self._updates = threading.Condition()
        self._version = 0
        self._stop = threading.Event()
        self._started = False
        self._threads = []
        self._sockets = set()
        self._state = {market: {coin: {"price": None, "ts": None, "open": None, "points": [], "closed": []}
                                 for coin in COINS} for market in PREFIX}
        self._bars = {(market, coin): {} for market in PREFIX for coin in COINS}
        self._last_stream = {}
        self._closed_version = {}

    def snapshot(self):
        with self._updates:
            return self._version, copy.deepcopy(self._state)

    def wait(self, version, timeout):
        with self._updates:
            self._updates.wait_for(lambda: self._version != version or self._stop.is_set(), timeout)
            return self.snapshot()

    def quote(self, market, coin):
        with self._updates:
            return copy.deepcopy(self._state.get(market, {}).get(coin))

    def wait_event(self, previous, timeout=12, compact=False):
        """Coalesce tick bursts *before* copying data. Each reconnect gets a new initial frame."""
        if previous is not None:
            with self._updates:
                changed = self._updates.wait_for(
                    lambda: previous != self._version or self._stop.is_set(), timeout
                )
            if not changed:
                return previous, None
            self._stop.wait(0.25)
        with self._updates:
            if self._stop.is_set():
                return None, None
            if not compact:
                return self.snapshot()
            data = {}
            for market, quotes in self._state.items():
                data[market] = {}
                for coin, q in quotes.items():
                    item = {"price": q["price"], "open": q["open"], "ts": q["ts"]}
                    if previous is None or self._closed_version.get((market, coin), 0) > previous:
                        item["closed"] = [row[:] for row in q["closed"][-60:]]
                    data[market][coin] = item
            return self._version, data

    def _publish(self):
        self._version += 1
        self._updates.notify_all()

    def _merge(self, market, coin, samples):
        """With the state lock held, merge closes by minute and exchange observation time."""
        bars = self._bars[market, coin]
        for minute, observed, close in samples:
            if minute not in bars or observed > bars[minute][0]:
                bars[minute] = (observed, close)
        if not bars:
            return False
        cutoff = max(bars) - 59 * MINUTE
        for minute in list(bars):
            if minute < cutoff:
                del bars[minute]
        points = [[minute, bars[minute][1]] for minute in sorted(bars)]
        quote = self._state[market][coin]
        if quote["points"] == points:
            return False
        quote["points"] = points
        return True

    def _history(self, market, coin, rows, stamp):
        samples = []
        for row in rows:
            try:
                if market == "spot":
                    seconds, close = row[0], row[2]
                    finished = len(row) >= 7 and row[-1] in (True, "true")
                else:
                    seconds, close = row["t"], row["c"]
                    # Gate's futures REST candles normally omit the closure flag.
                    finished = row.get("w", True) in (True, "true")
                samples.append((int(seconds) * 1000, _positive(close), finished))
            except (IndexError, KeyError, TypeError, ValueError, OverflowError):
                continue
        self._store_bars(market, coin, samples, stamp)

    def _store_bars(self, market, coin, samples, stamp):
        """Publish each finalized historical close once, independently of the ticker."""
        if stamp > time.time() * 1000 + 5000:
            return
        with self._updates:
            quote = self._state[market][coin]
            closed = dict(quote["closed"])
            observations = []
            for minute, price, finished in samples:
                if minute <= 0 or minute > stamp or minute % MINUTE:
                    continue
                end = minute + MINUTE
                if finished and end <= stamp:
                    closed.setdefault(minute, price)
                if minute in closed:
                    observations.append((minute, end, closed[minute]))
                else:
                    observations.append((minute, min(stamp, end - 1), price))
            recent = [[minute, closed[minute]] for minute in sorted(closed)[-CLOSED_COUNT:]]
            points_changed = self._merge(market, coin, observations)
            history_changed = recent != quote["closed"]
            if history_changed:
                quote["closed"] = recent
                self._closed_version[market, coin] = self._version + 1
            if points_changed or history_changed:
                self._publish()

    def _ticker(self, market, row, stamp, stream):
        pair = row["currency_pair" if market == "spot" else "contract"]
        coin = GATE_PAIRS.get(pair)
        if not coin:
            return
        price = _positive(row["last"])
        stamp = int(row.get("t") or row.get("cur_time") or stamp)
        opening = None
        if row.get("change_price") is not None:
            opening = _positive(price - float(row["change_price"]))
        elif row.get("change_percentage") is not None:
            ratio = 1 + float(row["change_percentage"]) / 100
            if ratio > 0:
                opening = _positive(price / ratio)
        self._store_tick(market, coin, price, opening, stamp, stream)

    def _store_tick(self, market, coin, price, opening, stamp, stream):
        if not -5000 <= time.time() * 1000 - stamp <= 30000:
            return
        with self._updates:
            quote = self._state[market][coin]
            if quote["ts"] is not None and stamp <= quote["ts"]:
                return
            if stream:
                self._last_stream[market, coin] = time.monotonic()
            quote.update(price=price, ts=stamp, open=opening)
            self._merge(market, coin, [(stamp // MINUTE * MINUTE, stamp, price)])
            self._publish()

    def _message(self, market, packet):
        if packet.get("event") != "update" or packet.get("channel") != CHANNEL[market]:
            return
        rows = packet.get("result")
        for row in rows if isinstance(rows, list) else [rows]:
            try:
                self._ticker(market, row, packet.get("time_ms"), stream=True)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue

    def _refresh(self, market, coin, history):
        pair_key = "currency_pair" if market == "spot" else "contract"
        params = {pair_key: coin + "_USDT"}
        if self._snapshot_due(market, coin):
            try:
                rows, stamp = _get(PREFIX[market] + "/tickers", params)
                for row in rows:
                    if row.get(pair_key) == params[pair_key]:
                        self._ticker(market, row, stamp, stream=False)
            except (OSError, TypeError, KeyError, ValueError, OverflowError) as error:
                LOG.debug("Gate ticker %s %s: %s", market, coin, error)
        if history and not self._stop.is_set():
            rows, stamp = _get(PREFIX[market] + "/candlesticks", dict(params, interval="1m", limit=CLOSED_COUNT + 1))
            self._history(market, coin, rows, stamp)

    def _snapshot_due(self, market, coin):
        with self._updates:
            last_stream = self._last_stream.get((market, coin), float("-inf"))
            return time.monotonic() - last_stream >= 5

    def _poll(self, market, coin):
        # Spread requests and allow the venue a few seconds to confirm each close.
        offset = 2 + COINS.index(coin)
        target = None
        while not self._stop.is_set():
            expected = (int((time.time() - offset) // 60) - 1) * MINUTE
            if target != expected:
                target, attempts = expected, 0
            with self._updates:
                closed = self._state[market][coin]["closed"]
                history = attempts < 3 and (not closed or closed[-1][0] < target)
            if history:
                # Retry a delayed close on the next poll, at most twice per minute.
                attempts += 1
            try:
                self._refresh(market, coin, history)
            except Exception as error:
                LOG.debug("Market snapshot %s %s: %s", market, coin, error)
            self._stop.wait(3)

    def _subscription(self, market):
        return SOCKETS[market], {"time": int(time.time()), "channel": CHANNEL[market],
                                 "event": "subscribe", "payload": [coin + "_USDT" for coin in COINS]}

    def _listen(self, market):
        delay = 1
        while not self._stop.is_set():
            sock = None
            try:
                url, subscription = self._subscription(market)
                sock = websocket.create_connection(url, timeout=10, **_ws_proxy(url))
                with self._updates:
                    if self._stop.is_set():
                        return
                    self._sockets.add(sock)
                if subscription is not None:
                    sock.send(json.dumps(subscription))
                while not self._stop.is_set():
                    packet = json.loads(sock.recv())
                    if packet.get("error"):
                        raise ValueError(str(packet["error"]))
                    self._message(market, packet)
                    if packet.get("event") == "update" or packet.get("data"):
                        delay = 1
            except Exception as error:
                LOG.debug("Market stream %s: %s", market, error)
            finally:
                if sock is not None:
                    with self._updates:
                        self._sockets.discard(sock)
                    sock.close()
            self._stop.wait(delay)
            delay = min(30, delay * 2)

    def start(self):
        with self._updates:
            if self._started:
                return
            self._started = True
            for market in PREFIX:
                if websocket is not None:
                    self._threads.append(threading.Thread(target=self._listen, args=(market,), daemon=True))
                for coin in COINS:
                    self._threads.append(threading.Thread(target=self._poll, args=(market, coin), daemon=True))
            for thread in self._threads:
                thread.start()

    def stop(self):
        with self._updates:
            self._stop.set()
            for sock in self._sockets:
                try:
                    sock.abort()
                except OSError:
                    pass
            self._updates.notify_all()
        deadline = time.monotonic() + 12
        for thread in self._threads:
            thread.join(max(0, deadline - time.monotonic()))
