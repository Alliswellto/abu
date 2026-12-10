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
