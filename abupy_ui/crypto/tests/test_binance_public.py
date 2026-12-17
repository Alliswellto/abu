"""Offline safety and continuity checks for the Binance public feed."""
import copy
import io
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch
import unittest
from decimal import Decimal

from abupy_ui.crypto import binance_public as public


MINUTE = 60_000
NOW = 1797383700123


def exchange_info():
    return {"symbols": [dict(symbol=s+"USDT", status="TRADING", contractType="PERPETUAL",
                              baseAsset=s, quoteAsset="USDT", marginAsset="USDT", filters=[
                                  dict(filterType="PRICE_FILTER", tickSize="0.10"),
                                  dict(filterType="LOT_SIZE", stepSize="0.001", minQty="0.001"),
                                  dict(filterType="MIN_NOTIONAL", notional="5")])
                         for s in ("BTC", "ETH")]}


class FakeAPI:
    def __init__(self):
        self.now = NOW
        self.calls = []
        self.drop = None
        self.quote_override = {}
        self.mark_override = {}
        self.funding = []

    def __call__(self, path, params):
        self.calls.append((path, copy.deepcopy(params)))
        if path == "/fapi/v1/time":
            return {"serverTime": self.now}
        if path == "/fapi/v1/exchangeInfo":
            return exchange_info()
        if path == "/fapi/v1/klines":
            start, stop = params["startTime"], params["endTime"] + 1
            return [[t, "100", "102", "99", "101", "5", t+59999, "500", 2, "3", "300", "0"]
                    for t in range(start, min(stop, start+1500*MINUTE), MINUTE) if t != self.drop]
        if path == "/fapi/v1/ticker/bookTicker":
            return {"symbol": params["symbol"], "bidPrice": "100", "askPrice": "102",
                    "time": self.now-50, **self.quote_override}
        if path == "/fapi/v1/premiumIndex":
            return {"symbol": params["symbol"], "markPrice": "101.5", "time": self.now-25, **self.mark_override}
        if path == "/fapi/v1/fundingRate":
            return [x for x in self.funding if params["startTime"] <= x["fundingTime"] <= params["endTime"]]
        raise AssertionError("Unexpected endpoint: " + path)


class BinancePublicTest(unittest.TestCase):
    def test_history_is_contiguous_closed_aligned_and_incremental(self):
        api = FakeAPI()
        feed = public.BinancePublicFeed(getter=api)
        first = feed.history()
        self.assertEqual(first["end"] % (5*MINUTE), 0)
        self.assertEqual(first["origin"] % (480*MINUTE), 0)
        self.assertGreaterEqual(first["end"]-first["origin"], 8*1440*MINUTE)
        for symbol, rows in first["bars"].items():
            self.assertEqual(rows[0]["t"], first["origin"])
            self.assertEqual(rows[-1]["end"], first["end"])
            self.assertTrue(all(r["closed"] for r in rows))
            self.assertEqual(len(rows), (first["end"]-first["origin"])//MINUTE)
            self.assertEqual(first["specs"][symbol]["unit"], Decimal(1))
            self.assertEqual(first["specs"][symbol]["minNotional"], Decimal(5))
        before = sum(path == "/fapi/v1/klines" for path, _ in api.calls)
        api.now += 5*MINUTE
        second = feed.history()
        after = sum(path == "/fapi/v1/klines" for path, _ in api.calls)
        self.assertEqual(after-before, 2)
        limits = [params["limit"] for path, params in api.calls if path == "/fapi/v1/klines"]
        self.assertEqual(limits[-2:], [5, 5])
        self.assertEqual(max(limits), 1500)
        self.assertEqual(second["end"], first["end"]+5*MINUTE)

    def test_a_missing_minute_is_refused(self):
        api = FakeAPI()
        api.drop = (api.now // (5*MINUTE)) * (5*MINUTE) - MINUTE
        with self.assertRaisesRegex(ValueError, "分钟|缺|连续"):
            public.BinancePublicFeed(getter=api).history()

    def test_settlement_and_history_cannot_interrupt_an_inflight_quote_batch(self):
        feed = public.BinancePublicFeed(getter=FakeAPI())
        original = feed._now

        def can_send():
            if feed._network_lock.acquire(blocking=False):
                feed._network_lock.release()
                return True
            return False

        def clock():
            with ThreadPoolExecutor(max_workers=1) as pool:
                self.assertFalse(pool.submit(can_send).result())
            return original()

        with patch.object(feed, "_now", side_effect=clock):
            feed.quote_snapshot()
        self.assertTrue(can_send())

    def test_quote_uses_bid_ask_mid_and_real_mark(self):
        snapshot = public.BinancePublicFeed(getter=FakeAPI()).quote_snapshot()
        self.assertEqual(snapshot["now"], NOW)
        self.assertEqual(snapshot["quotes"]["BTC"], dict(bid=100., ask=102., price=101., mark=101.5,
                                                        ts=NOW-50, bookTs=NOW-50, markTs=NOW-25))

    def test_no_future_or_stale_component_can_hide_behind_a_valid_one(self):
        for field in ("quote_override", "mark_override"):
            for ts in (NOW+1, NOW+3100, NOW-15001):
                api = FakeAPI()
                setattr(api, field, {"time": ts})
                with self.subTest(field=field, ts=ts), self.assertRaises(ValueError):
                    public.BinancePublicFeed(getter=api).quote_snapshot()

    def test_snapshot_time_is_read_after_all_quotes_have_arrived(self):
        class AdvancingAPI(FakeAPI):
            def __call__(self, path, params):
                if path in ("/fapi/v1/ticker/bookTicker", "/fapi/v1/premiumIndex"):
                    self.now += 200
                return super().__call__(path, params)
        api = AdvancingAPI()
        snapshot = public.BinancePublicFeed(getter=api).quote_snapshot()
        self.assertEqual(api.calls[-1][0], "/fapi/v1/time")
        self.assertEqual(snapshot["now"], api.now)
        self.assertTrue(all(0 <= snapshot["now"]-q["ts"] <= 15000 for q in snapshot["quotes"].values()))

    def test_stale_future_invalid_crossed_or_untimestamped_quotes_are_refused(self):
        for override in ({"time": NOW-15001}, {"time": NOW+5001}, {"time": None},
                         {"bidPrice": "NaN"}, {"askPrice": "99"}, {"bidPrice": "0"}):
            api = FakeAPI()
            api.quote_override = override
            with self.subTest(override=override), self.assertRaises(ValueError):
                public.BinancePublicFeed(getter=api).quote_snapshot()

    def test_funding_is_settled_precise_sorted_and_exclusive_at_end(self):
        api = FakeAPI()
        t = NOW//MINUTE*MINUTE
        api.funding = [dict(fundingTime=t, fundingRate="-0.00000027", markPrice="101.5000"),
                       dict(fundingTime=t+MINUTE, fundingRate=".0001", markPrice="102")]
        rows = public.BinancePublicFeed(getter=api).funding_since(t, t+MINUTE)
        self.assertEqual(rows["ETH"], [dict(fundingTime=t, realizedRate="-0.00000027", markPrice="101.5000")])

    def test_funding_missing_mark_or_nonfinite_rate_is_refused(self):
        for fields in ({"fundingRate": "NaN", "markPrice": "100"}, {"fundingRate": ".001"}):
            api = FakeAPI()
            api.funding = [dict(fundingTime=NOW//MINUTE*MINUTE, **fields)]
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                public.BinancePublicFeed(getter=api).funding_since(NOW-MINUTE, NOW)


    def test_real_settlement_millisecond_offsets_are_preserved(self):
        api = FakeAPI()
        stamps = (1797321600001, 1797350400002, 1797379200001)
        api.funding = [dict(fundingTime=t, fundingRate=".0001", markPrice="100") for t in stamps]
        rows = public.BinancePublicFeed(getter=api).funding_since(stamps[0], stamps[-1]+1)
        for symbol in ("BTC", "ETH"):
            self.assertEqual([r["fundingTime"] for r in rows[symbol]], list(stamps))


class BinanceBackoffTests(unittest.TestCase):
    @staticmethod
    def error(code, body, retry_after=None):
        headers = Message()
        if retry_after is not None:
            headers['Retry-After'] = retry_after
        return HTTPError('https://fapi.binance.com/fapi/v1/time', code, 'limited',
                         headers, io.BytesIO(json.dumps(body).encode()))

    def test_418_ban_deadline_blocks_every_endpoint_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'cooldown.json'
            deadline = NOW+120000
            getter = unittest.mock.Mock(side_effect=self.error(
                418, {'code': -1003, 'msg': f'IP banned until {deadline}.'}))
            with patch.object(public.time, 'time', return_value=NOW/1000):
                feed = public.BinancePublicFeed(getter=getter, cooldown_path=path)
                for route in ('/fapi/v1/time', '/fapi/v1/klines', '/fapi/v1/fundingRate'):
                    with self.assertRaises(public.BinanceRateLimitError) as caught:
                        feed._get(route)
                    self.assertEqual(caught.exception.retry_at_ms, deadline)
                    self.assertEqual(caught.exception.status_code, 418)
                self.assertEqual(getter.call_count, 1)
                recovered = public.BinancePublicFeed(getter=getter, cooldown_path=path)
                with self.assertRaises(public.BinanceRateLimitError):
                    recovered._get('/fapi/v1/time')
                self.assertEqual(getter.call_count, 1)
                self.assertEqual(json.loads(path.read_text())['retryAt'], deadline)

    def test_429_retry_after_seconds_and_http_date_are_honored(self):
        from email.utils import formatdate
        for header, delay in [('45', 45000), (formatdate((NOW+90000)//1000, usegmt=True),
                                               (NOW+90000)//1000*1000-NOW)]:
            with self.subTest(header=header), patch.object(public.time, 'time', return_value=NOW/1000):
                feed = public.BinancePublicFeed(getter=unittest.mock.Mock(
                    side_effect=self.error(429, {'code': -1003}, header)))
                with self.assertRaises(public.BinanceRateLimitError) as caught:
                    feed._get('/fapi/v1/time')
                self.assertEqual(caught.exception.retry_at_ms, NOW+delay)

    def test_418_without_server_deadline_waits_at_least_one_hour(self):
        with patch.object(public.time, 'time', return_value=NOW/1000):
            getter = unittest.mock.Mock(side_effect=self.error(418, {'code': -1003}))
            feed = public.BinancePublicFeed(getter=getter)
            with self.assertRaises(public.BinanceRateLimitError) as caught:
                feed._get('/fapi/v1/time')
            self.assertGreaterEqual(caught.exception.retry_at_ms, NOW+3600000)
            self.assertEqual(getter.call_count, 1)

    def test_concurrent_workers_cannot_send_after_first_rate_limit(self):
        calls = []
        def limited(path, params):
            calls.append(path)
            raise self.error(429, {'retryAfter': NOW+60000})
        feed = public.BinancePublicFeed(getter=limited)
        def worker(route):
            with self.assertRaises(public.BinanceRateLimitError):
                feed._get(route)
        with patch.object(public.time, 'time', return_value=NOW/1000):
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(worker, ['/fapi/v1/time', '/fapi/v1/fundingRate', '/fapi/v1/klines']))
        self.assertEqual(len(calls), 1)

    def test_sleep_counts_towards_ban_but_a_wall_clock_jump_does_not(self):
        for os_name, clock in [('darwin', 6), ('linux', 7)]:
            with self.subTest(os_name=os_name), patch('sys.platform', os_name), \
                    patch.object(public.time, 'CLOCK_MONOTONIC', 6, create=True), \
                    patch.object(public.time, 'CLOCK_BOOTTIME', 7, create=True), \
                    patch.object(public.time, 'clock_gettime', create=True,
                                 side_effect=lambda which: elapsed if which == clock else 10), \
                    patch.object(public.time, 'monotonic', return_value=10), \
                    patch.object(public.time, 'time', return_value=NOW/1000) as wall:
                getter = unittest.mock.Mock(side_effect=[self.error(418, {}, '120'), {'serverTime': NOW+121000}])
                feed = public.BinancePublicFeed(getter=getter)
                elapsed = 10
                with self.assertRaises(public.BinanceRateLimitError):
                    feed._now()
                wall.return_value += 3600
                elapsed = 129
                with self.assertRaises(public.BinanceRateLimitError):
                    feed._now()
                elapsed = 131
                self.assertEqual(feed._now(), NOW+121000)
                self.assertEqual(getter.call_count, 2)

    def test_cooldown_expires_without_restarting_and_resets_on_success(self):
        getter = unittest.mock.Mock(side_effect=[self.error(429, {}, '10'), {'serverTime': NOW+10001},
                                                  self.error(429, {})])
        with patch.object(public.time, 'time', return_value=NOW/1000), \
                patch.object(public, 'elapsed_seconds', return_value=10):
            feed = public.BinancePublicFeed(getter=getter)
            with self.assertRaises(public.BinanceRateLimitError):
                feed._get('/fapi/v1/time')
        with patch.object(public.time, 'time', return_value=(NOW+10001)/1000), \
                patch.object(public, 'elapsed_seconds', return_value=20.001):
            self.assertEqual(feed._get('/fapi/v1/time'), {'serverTime': NOW+10001})
        with patch.object(public.time, 'time', return_value=(NOW+10002)/1000), \
                patch.object(public, 'elapsed_seconds', return_value=20.002):
            with self.assertRaises(public.BinanceRateLimitError) as third:
                feed._get('/fapi/v1/time')
        self.assertEqual(third.exception.retry_at_ms, NOW+10002+60000)
        self.assertEqual(getter.call_count, 3)

    def test_429_default_backoff_increases_after_repeated_limits(self):
        getter = unittest.mock.Mock(side_effect=[self.error(429, {}), self.error(429, {})])
        with patch.object(public.time, 'time', return_value=NOW/1000), \
                patch.object(public, 'elapsed_seconds', return_value=10):
            feed = public.BinancePublicFeed(getter=getter)
            with self.assertRaises(public.BinanceRateLimitError) as first:
                feed._get('/fapi/v1/time')
        with patch.object(public.time, 'time', return_value=(NOW+60001)/1000), \
                patch.object(public, 'elapsed_seconds', return_value=70.001):
            with self.assertRaises(public.BinanceRateLimitError) as second:
                feed._get('/fapi/v1/time')
        self.assertGreater(second.exception.retry_at_ms-(NOW+60001),
                           first.exception.retry_at_ms-NOW)

    def test_longest_explicit_server_deadline_wins_and_json_errors_also_back_off(self):
        with patch.object(public.time, 'time', return_value=NOW/1000):
            feed = public.BinancePublicFeed(getter=unittest.mock.Mock(side_effect=self.error(
                418, {'msg': f'IP banned until {NOW+120000}', 'retryAfter': NOW+180000}, '60')))
            with self.assertRaises(public.BinanceRateLimitError) as caught:
                feed._get('/fapi/v1/time')
            self.assertEqual(caught.exception.retry_at_ms, NOW+180000)
            getter = unittest.mock.Mock(return_value={'code': -1003, 'retryAfter': NOW+30000})
            feed = public.BinancePublicFeed(getter=getter)
            with self.assertRaises(public.BinanceRateLimitError):
                feed._get('/fapi/v1/time')
            with self.assertRaises(public.BinanceRateLimitError):
                feed._get('/fapi/v1/klines')
            self.assertEqual(getter.call_count, 1)


if __name__ == "__main__":
    unittest.main()
