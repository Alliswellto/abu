import threading
import time
import unittest
from unittest.mock import Mock, patch

from abupy_ui.crypto.market import MarketFeed


class FeedTest(unittest.TestCase):
    def setUp(self):
        clock = patch("time.time", return_value=1796872896.5)
        clock.start()
        self.addCleanup(clock.stop)
        self.feed = MarketFeed()
        self.minute = int(time.time() // 60) * 60000
        self.now = int(time.time() * 1000)

    def spot(self, ts, price="110"):
        self.feed._message("spot", {
            "time_ms": ts, "event": "update", "channel": "spot.tickers",
            "result": {"currency_pair": "BTC_USDT", "last": price, "change_percentage": "10"}
        })

    def test_history_backfills_sorted_minute_closes_without_inventing_quote(self):
        history = [[str(self.minute // 1000 - i * 60), "0", str(200 - i)]
                   for i in range(62)]
        self.feed._history("spot", "BTC", history, self.now)
        value = self.feed.snapshot()[1]["spot"]["BTC"]
        self.assertIsNone(value["price"])
        self.assertIsNone(value["ts"])
        self.assertEqual(len(value["points"]), 60)
        self.assertEqual(value["points"][0], [self.minute - 59 * 60000, 141])
        self.assertEqual(value["points"][-1], [self.minute, 200])

    def test_spot_update_wakes_subscriber_and_snapshot_is_isolated(self):
        version = self.feed.snapshot()[0]
        writer = threading.Thread(target=lambda: self.spot(self.now))
        writer.start()
        changed, state = self.feed.wait(version, .5)
        writer.join()
        self.assertGreater(changed, version)
        self.assertEqual(state["spot"]["BTC"]["ts"], self.now)
        self.assertAlmostEqual(state["spot"]["BTC"]["open"], 100)
        state["spot"]["BTC"]["points"].clear()
        self.assertEqual(self.feed.snapshot()[1]["spot"]["BTC"]["points"], [[self.minute, 110]])
        self.assertIsNone(state["perp"]["BTC"]["price"])

    def test_old_or_bogus_packets_cannot_refresh_or_replace_quotes(self):
        self.spot(self.now, "100")
        self.spot(self.now - 100, "90")
        self.spot(self.now + 100, "NaN")
        self.spot(self.now + 600000, "200")
        self.feed._history("spot", "BTC", [[self.minute // 1000, 0, 87]], self.now - 500)
        state = self.feed.snapshot()[1]["spot"]["BTC"]
        self.assertEqual((state["price"], state["ts"], state["points"][-1][1]), (100,self.now,100))
        with patch("time.time", return_value=self.now / 1000 + 600):
            self.spot(self.now + 1000, "300")
        self.assertEqual(self.feed.snapshot()[1]["spot"]["BTC"]["ts"], self.now)

    def test_perpetual_uses_contract_exchange_timestamp_and_price_difference(self):
        self.feed._message("perp", {
            "time_ms": self.now + 10, "event": "update", "channel": "futures.tickers",
            "result": [{"contract": "ETH_USDT", "last":"1500","change_price":"-10","t":self.now}]
        })
        self.feed._history("perp", "ETH", [{"t": self.minute//1000 - 60, "c":"1512"}], self.now)
        value = self.feed.snapshot()[1]["perp"]["ETH"]
        self.assertEqual((value["price"], value["open"], value["ts"]), (1500,1510,self.now))
        self.assertEqual(value["points"], [[self.minute-60000,1512],[self.minute,1500]])
        self.assertIsNone(self.feed.snapshot()[1]["spot"]["ETH"]["price"])

    def test_rest_fallback_supplies_quote_and_history_with_no_websocket(self):
        def get(path, params):
            if path == "spot/candlesticks":
                return [[self.minute//1000 - 60, "0", "105"]], self.now
            if path == "spot/tickers":
                return [{"currency_pair":"ETH_USDT","last":"110","change_percentage":"10"}], self.now
            raise AssertionError(path)
        with patch("abupy_ui.crypto.market._get", get):
            self.feed._refresh("spot", "ETH", history=True)
        result = self.feed.snapshot()[1]["spot"]["ETH"]
        self.assertEqual(result["points"], [[self.minute-60000,105],[self.minute,110]])
        self.assertEqual(result["ts"], self.now)


    def test_gate_tracks_all_supported_pairs_but_only_final_history_enters_closed(self):
        coins = ["BTC", "ETH", "SOL", "XRP", "DOGE", "ADA"]
        for market in ("spot", "perp"):
            self.assertEqual(set(self.feed.snapshot()[1][market]), set(coins))
            self.assertEqual(self.feed._subscription(market)[1]["payload"], [coin + "_USDT" for coin in coins])
        self.feed._message("spot", {"time_ms": self.now, "event": "update", "channel": "spot.tickers",
                                    "result": {"currency_pair": "ADA_USDT", "last": "0.2"}})
        self.assertEqual(self.feed.snapshot()[1]["spot"]["ADA"]["price"], 0.2)
        self.assertEqual(self.feed.snapshot()[1]["spot"]["ADA"]["closed"], [])
        def candle(age, close, flag):
            return [self.minute // 1000 - age * 60, "0", close, close, close, close, "0", flag]
        # A closing flag plus an elapsed interval is needed on Gate spot.
        rows = [candle(0, "4", "true"), candle(1, "3", "false"), candle(2, "2", "true")]
        self.feed._history("spot", "ADA", rows, self.now)
        self.assertEqual(self.feed.snapshot()[1]["spot"]["ADA"]["closed"], [[self.minute-120000, 2]])
        self.feed._history("spot", "ADA", [candle(1, "3.5", "true"), candle(2, "9", "true")], self.now)
        quote = self.feed.snapshot()[1]["spot"]["ADA"]
        self.assertEqual(quote["closed"], [[self.minute-120000, 2], [self.minute-60000, 3.5]])
        self.assertEqual(quote["points"][:2], quote["closed"])

    def test_gate_perpetual_elapsed_candles_warm_up_chart_while_respecting_optional_flag(self):
        rows = [{"t": self.minute // 1000 - i*60, "c": str(100-i)} for i in range(84)]
        rows[2]["w"] = False
        self.feed._history("perp", "DOGE", rows, self.now)
        quote = self.feed.snapshot()[1]["perp"]["DOGE"]
        self.assertEqual(len(quote["points"]), 60)
        self.assertEqual(len(quote["closed"]), 80)
        self.assertEqual(quote["closed"][0], [self.minute-81*60000, 19])
        self.assertEqual(quote["closed"][-1], [self.minute-60000, 99])
        self.assertNotIn([self.minute-120000, 98], quote["closed"])

    def test_compact_frames_include_fresh_and_changed_history_only(self):
        samples = [(self.minute-i*60000, 200-i, True) for i in range(1, 81)]
        self.feed._store_bars("spot", "BTC", samples, self.now)
        version, seed = self.feed.wait_event(None, compact=True)
        btc = seed["spot"]["BTC"]
        self.assertEqual(len(btc["closed"]), 60)
        self.assertNotIn("points", btc)
        self.assertEqual(seed["perp"]["BTC"]["closed"], [])
        self.assertEqual(seed["spot"]["ADA"]["closed"], [])
        btc["closed"][-1][1] = 0
        self.spot(self.now)
        with patch.object(self.feed._stop, "wait", return_value=False):
            next_version, frame = self.feed.wait_event(version, compact=True)
            self.assertGreater(next_version, version)
            self.assertEqual(frame["spot"]["BTC"]["price"], 110)
            self.assertNotIn("closed", frame["spot"]["BTC"])
            self.assertNotIn("closed", frame["perp"]["ETH"])
            self.feed._store_bars("perp", "ETH", samples, self.now)
            self.spot(self.now + 1)
            _, changed = self.feed.wait_event(next_version, compact=True)
        self.assertEqual(changed["perp"]["ETH"]["closed"][-1], [self.minute-60000, 199])
        self.assertNotIn("closed", changed["spot"]["BTC"])
        # Each reconnect seeds all series, even when only one symbol has updated.
        fresh_version, reconnect = self.feed.wait_event(None, compact=True)
        self.assertEqual(reconnect["spot"]["BTC"]["closed"][-1], [self.minute-60000, 199])
        self.assertEqual(self.feed.wait_event(fresh_version, timeout=0, compact=True), (fresh_version, None))
        self.assertEqual(self.feed.wait_event(None), self.feed.snapshot())
        self.feed.stop()
        self.assertEqual(self.feed.wait_event(fresh_version, compact=True), (None, None))

    def test_quote_reads_a_single_isolated_series(self):
        self.spot(self.now)
        q = self.feed.quote("spot", "BTC")
        q["points"][0][1] = 0
        self.assertEqual(self.feed.quote("spot", "BTC")["points"], [[self.minute, 110]])
        self.assertIsNone(self.feed.quote("spot", "XYZ"))

    def test_poll_rechecks_a_late_close_then_stops_until_next_minute(self):
        history = []

        def refresh(market, coin, requested):
            history.append(requested)
            if requested:
                # The exchange returns the previous bar as open on the first poll.
                samples = [(self.minute - 60000, 111, len(history) > 1)]
                self.feed._store_bars(market, coin, samples, self.now)

        with patch.object(self.feed, "_refresh", refresh), \
                patch.object(self.feed._stop, "wait"), \
                patch.object(self.feed._stop, "is_set", side_effect=[False] * 4 + [True]):
            self.feed._poll("spot", "BTC")
        self.assertEqual(history, [True, True, False, False])
        self.assertEqual(self.feed.quote("spot", "BTC")["closed"], [[self.minute - 60000, 111]])

    def test_poll_bounds_missing_history_retries_and_resumes_next_minute(self):
        start = self.minute / 1000 + 3
        with patch("time.time", side_effect=[start + t for t in (0, 3, 6, 9, 57, 60)]), \
                patch.object(self.feed, "_refresh") as refresh, \
                patch.object(self.feed._stop, "wait"), \
                patch.object(self.feed._stop, "is_set", side_effect=[False] * 6 + [True]):
            self.feed._poll("perp", "BTC")
        self.assertEqual([call[0][2] for call in refresh.call_args_list], [True, True, True, False, False, True])

    def test_stop_interrupts_open_streams_and_joins_their_workers(self):
        class Socket:
            def __init__(self):
                self.listening = threading.Event()
                self.cancelled = threading.Event()
                self.closed = threading.Event()

            def send(self, message):
                pass

            def recv(self):
                self.listening.set()
                self.cancelled.wait(2)
                return ""

            def abort(self):
                self.cancelled.set()

            def close(self):
                self.closed.set()

        sockets = [Socket(), Socket()]
        ws = Mock()
        ws.create_connection.side_effect = sockets
        with patch("abupy_ui.crypto.market.websocket", ws), patch("abupy_ui.crypto.market._get", side_effect=OSError):
            self.feed.start()
            try:
                self.assertTrue(all(sock.listening.wait(1) for sock in sockets))
                self.feed.stop()
                self.assertTrue(all(sock.closed.is_set() for sock in sockets))
            finally:
                for sock in sockets:
                    sock.abort()
