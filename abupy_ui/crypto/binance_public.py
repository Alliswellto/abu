"""Read-only Binance USD-M market data for a local forward paper trial.

Only the public market-data paths in ``PUBLIC_PATHS`` can be requested. Prices
are observations, not exchange fills; ``price`` is the bid/ask midpoint. The
optional getter takes ``(path, params)`` and returns decoded JSON for offline use.
"""
import json
import math
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .candles import _bar
from .contract_replay import _spec


MINUTE = 60_000
FIVE = 5 * MINUTE
EIGHT_HOURS = 480 * MINUTE
LOOKBACK = 8 * 1440 * MINUTE
SYMBOLS = ("BTC", "ETH")
PUBLIC_PATHS = frozenset(("/fapi/v1/time", "/fapi/v1/exchangeInfo", "/fapi/v1/klines",
                          "/fapi/v1/ticker/bookTicker", "/fapi/v1/premiumIndex",
                          "/fapi/v1/fundingRate"))


def elapsed_seconds():
    """Use a suspend-aware monotonic clock for quote ages and exchange cooldowns."""
    # On macOS time.monotonic() uses mach_absolute_time, which stops in sleep.
    clock = 'CLOCK_MONOTONIC' if sys.platform == 'darwin' else 'CLOCK_BOOTTIME'
    clock_id = getattr(time, clock, None)
    if clock_id is None:
        return time.monotonic()
    return time.clock_gettime(clock_id)


def _positive(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError("币安报价缺少有效价格。") from None
    if not math.isfinite(result) or result <= 0:
        raise ValueError("币安报价必须为有限正数。")
    return result


def _stamp(value):
    if type(value) is not int or value <= 0:
        raise ValueError("币安行情缺少有效毫秒时间戳。")
    return value


def _funding_value(value, *, positive=False):
    try:
        parsed = Decimal(str(value))
    except (ValueError, InvalidOperation):
        raise ValueError("币安已结算资金费或标记价格无效。") from None
    if not parsed.is_finite() or (positive and parsed <= 0):
        raise ValueError("币安已结算资金费或标记价格无效。")
    return str(value)


class BinanceRateLimitError(RuntimeError):
    """A local request suspension; retry_at_ms is the exchange ban deadline."""
    def __init__(self, retry_at_ms, status_code):
        self.retry_at_ms = retry_at_ms
        self.status_code = status_code
        until = datetime.fromtimestamp(retry_at_ms/1000, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
        super().__init__(f'币安接口限流（HTTP {status_code}），暂停请求至 {until}')


def _retry_deadline(headers, payload, now):
    """Prefer explicit Binance deadlines, without retaining response IP text."""
    hints = []
    value = headers.get('Retry-After') if headers else None
    if value:
        try:
            hints.append(now + int(float(value)*1000))
        except (ValueError, OverflowError):
            try:
                hints.append(int(parsedate_to_datetime(value).timestamp()*1000))
            except (TypeError, ValueError, OverflowError):
                pass
    if isinstance(payload, dict):
        try:
            value = float(payload.get('retryAfter', 0))
            if math.isfinite(value) and value > 0:
                hints.append(int(value if value > 1e11 else value*1000 if value > 1e9 else now+value*1000))
        except (TypeError, ValueError, OverflowError):
            pass
        banned = re.search(r'banned\s+until\s+(\d{12,15})', str(payload.get('msg', '')), re.I)
        if banned:
            hints.append(int(banned.group(1)))
    # Reject malformed dates outside datetime's supported range.
    return max((x for x in hints if now < x < 253402300799000), default=0)


class BinancePublicFeed:
    def __init__(self, base_url="https://fapi.binance.com", getter=None, cooldown_path=None):
        if not isinstance(base_url, str) or not base_url.startswith("https://"):
            raise ValueError("币安公开行情需要 HTTPS 地址。")
        self.base_url = base_url.rstrip("/")
        self.getter = getter
        self._bars = {symbol: {} for symbol in SYMBOLS}
        self._specs = None
        self._specs_at = 0
        # Hold across a request and its error handling. Other threads cannot send
        # another endpoint after a 418/429 response has established a cooldown.
        self._network_lock = threading.RLock()
        self.cooldown_path = Path(cooldown_path) if cooldown_path is not None else None
        self._limit_until = self._limit_monotonic = 0
        self._limit_code = self._limit_strikes = 0
        if self.cooldown_path is not None and self.cooldown_path.exists():
            saved = json.loads(self.cooldown_path.read_text(encoding='utf-8'))
            deadline, code = saved.get('retryAt'), saved.get('statusCode')
            if (type(deadline) is not int or not 0 <= deadline < 253402300799000
                    or code not in (0, 418, 429)):
                raise ValueError('币安限流状态文件无效。')
            self._limit_until, self._limit_code = deadline, code
            self._limit_strikes = max(0, min(int(saved.get('strikes', 0)), 10))
            self._limit_monotonic = elapsed_seconds()+max(0, deadline/1000-time.time())

    def _persist_limit(self):
        if self.cooldown_path is not None:
            tmp = self.cooldown_path.with_name(self.cooldown_path.name+'.tmp')
            tmp.write_text(json.dumps(dict(retryAt=self._limit_until, statusCode=self._limit_code,
                                           strikes=self._limit_strikes)), encoding='utf-8')
            tmp.replace(self.cooldown_path)

    def _check_limit(self):
        if self._limit_until and elapsed_seconds() < self._limit_monotonic:
            raise BinanceRateLimitError(self._limit_until, self._limit_code)

    def _rate_limited(self, code, headers, payload):
        now = int(time.time()*1000)
        self._limit_strikes = min(10, self._limit_strikes+1)
        explicit = _retry_deadline(headers, payload, now)
        delay = 3600000 if code == 418 else min(3600000, 60000*2**(self._limit_strikes-1))
        self._limit_until = max(self._limit_until, explicit or now+delay)
        self._limit_monotonic = elapsed_seconds()+max(0, (self._limit_until-now)/1000)
        self._limit_code = code
        self._persist_limit()
        raise BinanceRateLimitError(self._limit_until, code) from None

    def _get(self, path, params=None):
        if path not in PUBLIC_PATHS:
            raise ValueError("仅允许币安公开行情接口。")
        params = params or {}
        with self._network_lock:
            self._check_limit()
            for attempt in range(3):
                try:
                    if self.getter is not None:
                        packet = self.getter(path, params)
                    else:
                        url = self.base_url + path + ("?" + urlencode(params) if params else "")
                        request = Request(url, headers={"Accept": "application/json", "User-Agent": "ABU-Forward-Paper/1"})
                        with urlopen(request, timeout=12) as response:
                            packet = json.load(response)
                    break
                except HTTPError as exc:
                    if exc.code in (418, 429):
                        try:
                            payload = json.loads(exc.read(8192).decode('utf-8'))
                        except (ValueError, UnicodeError, OSError):
                            payload = {}
                        exc.close()
                        self._rate_limited(exc.code, exc.headers, payload)
                    if attempt == 2 or exc.code < 500:
                        raise
                    time.sleep(1 + attempt)
                except (OSError, URLError):
                    if attempt == 2:
                        raise
                    time.sleep(1 + attempt)
            if isinstance(packet, dict) and packet.get('code') in (-1003, '-1003'):
                code = 418 if 'banned' in str(packet.get('msg', '')).lower() else 429
                self._rate_limited(code, {}, packet)
            if isinstance(packet, dict) and "code" in packet and packet.get("code") not in (0, "0"):
                raise ValueError("币安公开行情接口返回错误。")
            if self._limit_strikes:
                self._limit_until = self._limit_monotonic = 0
                self._limit_code = self._limit_strikes = 0
                self._persist_limit()
            return packet

    def _now(self):
        data = self._get("/fapi/v1/time")
        if not isinstance(data, dict):
            raise ValueError("币安服务器时间无效。")
        return _stamp(data.get("serverTime"))

    def _instruments(self, now):
        if self._specs is not None and 0 <= now-self._specs_at < 60*MINUTE:
            return self._specs
        data = self._get("/fapi/v1/exchangeInfo")
        if not isinstance(data, dict) or not isinstance(data.get("symbols"), list):
            raise ValueError("币安合约规格无效。")
        specs = {}
        for row in data["symbols"]:
            symbol = row.get("baseAsset")
            if symbol not in SYMBOLS or row.get("symbol") != symbol+"USDT":
                continue
            if (row.get("status") != "TRADING" or row.get("contractType") != "PERPETUAL"
                    or row.get("quoteAsset") != "USDT" or row.get("marginAsset") != "USDT"):
                raise ValueError("币安标的不是可交易的 USDT 线性永续合约。")
            filters = {x["filterType"]: x for x in row.get("filters", [])}
            lot, price = filters.get("LOT_SIZE", {}), filters.get("PRICE_FILTER", {})
            fields = dict(ctType="linear", settleCcy="USDT", ctValCcy=symbol, ctVal="1", ctMult="1",
                          lotSz=lot.get("stepSize"), minSz=lot.get("minQty"), tickSz=price.get("tickSize"))
            minimum = filters.get("MIN_NOTIONAL", {}).get("notional")
            if minimum is not None:
                fields["minNotional"] = minimum
            specs[symbol] = _spec(symbol, fields)
        if set(specs) != set(SYMBOLS):
            raise ValueError("币安缺少 BTC 或 ETH 合约规格。")
        self._specs, self._specs_at = specs, now
        return specs

    def _history(self, symbol, origin, end):
        cache = self._bars[symbol]
        # Retain overlap and fetch only minutes not validated in previous calls.
        cursor = max(origin, max(cache)+MINUTE) if cache else origin
        if cache and (origin not in cache or max(cache)+MINUTE < origin):
            cache.clear()
            cursor = origin
        additions = {}
        while cursor < end:
            rows = self._get("/fapi/v1/klines", dict(symbol=symbol+"USDT", interval="1m",
                            startTime=cursor, endTime=end-1, limit=min(1500, (end-cursor)//MINUTE)))
            if not isinstance(rows, list) or not rows:
                raise ValueError(f"{symbol} 的币安分钟行情缺失。")
            expected = cursor
            for row in rows:
                if not isinstance(row, list) or len(row) < 7:
                    raise ValueError("币安分钟 K 线结构无效。")
                stamp = _stamp(row[0])
                if (stamp != expected or stamp % MINUTE or stamp >= end
                        or row[6] != stamp+MINUTE-1):
                    raise ValueError(f"{symbol} 的币安分钟行情不连续或未收盘。")
                additions[stamp] = _bar(stamp, stamp+MINUTE, *row[1:6], True)
                expected += MINUTE
            cursor = expected
        combined = {**cache, **additions}
        if any(t not in combined for t in range(origin, end, MINUTE)):
            raise ValueError(f"{symbol} 的币安分钟行情缺失。")
        cache.clear()
        cache.update((t, combined[t]) for t in range(origin, end, MINUTE))
        # Return copies so callers cannot corrupt the validated rolling cache.
        return [dict(cache[t]) for t in range(origin, end, MINUTE)]

    def history(self):
        now = self._now()
        end = now//FIVE*FIVE
        origin = (end-LOOKBACK)//EIGHT_HOURS*EIGHT_HOURS
        specs = self._instruments(now)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {s: pool.submit(self._history, s, origin, end) for s in SYMBOLS}
            bars = {s: result.result() for s, result in futures.items()}
        return dict(origin=origin, end=end, bars=bars, specs=specs, serverTime=now)

    def _quote(self, symbol):
        pair = symbol+"USDT"
        book = self._get("/fapi/v1/ticker/bookTicker", dict(symbol=pair))
        premium = self._get("/fapi/v1/premiumIndex", dict(symbol=pair))
        if not isinstance(book, dict) or not isinstance(premium, dict):
            raise ValueError("币安公开报价结构无效。")
        if book.get("symbol") != pair or premium.get("symbol") != pair:
            raise ValueError("币安公开报价币种不符。")
        bid, ask, mark = _positive(book.get("bidPrice")), _positive(book.get("askPrice")), _positive(premium.get("markPrice"))
        book_time, mark_time = _stamp(book.get("time")), _stamp(premium.get("time"))
        if ask < bid:
            raise ValueError("币安公开报价买卖盘口倒置。")
        # Keep the oldest component timestamp for legacy freshness displays.
        return dict(bid=bid, ask=ask, price=(bid+ask)/2, mark=mark,
                    ts=min(book_time, mark_time), bookTs=book_time, markTs=mark_time)

    def quote_snapshot(self):
        # _get already serializes requests. Keep funding and history queries
        # outside the entire batch so they cannot age its first book quote.
        with self._network_lock:
            received = {s:self._quote(s) for s in SYMBOLS}
            now = self._now()
        for quote in received.values():
            if any(not 0 <= now-quote[key] <= 15000 for key in ("bookTs", "markTs")):
                raise ValueError("币安公开报价过期或来自未来。")
        return dict(now=now, quotes=received)

    def funding_since(self, start, end):
        if type(start) is not int or type(end) is not int or not 0 < start < end:
            raise ValueError("资金费查询需要有效的毫秒区间。")
        result = {}
        for symbol in SYMBOLS:
            cursor, events = start, {}
            while cursor < end:
                rows = self._get("/fapi/v1/fundingRate", dict(symbol=symbol+"USDT", startTime=cursor,
                                 endTime=end-1, limit=1000))
                if not isinstance(rows, list):
                    raise ValueError("币安已结算资金费结构无效。")
                if not rows:
                    break
                latest = cursor-1
                for row in rows:
                    if not isinstance(row, dict):
                        raise ValueError("币安已结算资金费结构无效。")
                    stamp = _stamp(row.get("fundingTime"))
                    if stamp < cursor or stamp >= end:
                        raise ValueError("币安已结算资金费时间无效。")
                    rate = _funding_value(row.get("fundingRate"))
                    mark = _funding_value(row.get("markPrice"), positive=True)
                    event = dict(fundingTime=stamp, realizedRate=rate, markPrice=mark)
                    if stamp in events and events[stamp] != event:
                        raise ValueError("币安已结算资金费发生冲突。")
                    events[stamp] = event
                    latest = max(latest, stamp)
                cursor = latest+1
                if len(rows) < 1000:
                    break
            result[symbol] = [events[t] for t in sorted(events)]
        return result
