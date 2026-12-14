import unittest
from unittest.mock import patch

from abupy_ui.crypto.venue_feed import VenueFeed


NOW = 1800000024000
MINUTE = NOW // 60000 * 60000


class VenueFeedTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch("time.time", return_value=NOW / 1000).start()

    def test_symbol_and_market_isolation_for_okx_and_binance_streams(self):
        feeds = {venue: VenueFeed(venue) for venue in ("binance", "okx")}
        feeds["binance"]._message("spot", {"stream": "btcusdt@ticker", "data": {
            "e": "24hrTicker", "E": NOW, "s": "BTCUSDT", "c": "110", "o": "100"}})
        feeds["okx"]._message("perp", {"arg": {"channel": "tickers", "instId": "ETH-USDT-SWAP"},
                                      "data": [{"instId": "ETH-USDT-SWAP", "ts": str(NOW),
                                                "last": "200", "open24h": "199"}]})
        for venue, market, coin, price, opening in (("binance", "spot", "BTC", 110, 100),
                                                    ("okx", "perp", "ETH", 200, 199)):
            data = feeds[venue].snapshot()[1]
            self.assertEqual(data[market][coin], dict(price=price, open=opening, ts=NOW, points=[[MINUTE, price]], closed=[]))
            self.assertIsNone(data[market]["ETH" if coin == "BTC" else "BTC"]["price"])
            self.assertIsNone(data["perp" if market == "spot" else "spot"][coin]["price"])

    def test_okx_wrong_instrument_cannot_publish(self):
        feed = VenueFeed("okx")
        feed._message("spot", {"arg":{"channel":"tickers","instId":"BTC-USDT-SWAP"},
                               "data":[{"instId":"BTC-USDT-SWAP","ts":NOW,"last":"5","open24h":"4"}]})
        self.assertEqual(feed.snapshot()[0], 0)

    def test_old_ticks_do_not_refresh_live_price(self):
        feed = VenueFeed("binance")
        feed._message("perp", {"data": {"e":"24hrTicker","E":NOW-90000,"s":"ETHUSDT","c":"120","o":"110"}})
        self.assertIsNone(feed.snapshot()[1]["perp"]["ETH"]["price"])

    def test_http_backfill_and_close_for_each_market(self):
        for venue in ("binance", "okx"):
            for market in ("spot", "perp"):
                with self.subTest(venue=venue, market=market):
                    feed = VenueFeed(venue)
                    if venue == "binance":
                        host = "https://api.binance.com/api/v3" if market == "spot" else "https://fapi.binance.com/fapi/v1"
                        ticker = ("BTCUSDT", "/ticker/24hr", {"symbol":"BTCUSDT","closeTime":NOW,"lastPrice":"115","openPrice":"100"})
                        candles = ("/klines", [[MINUTE - 60000,"90","95","85","94","0", MINUTE-1],
                                               [MINUTE-120000,"90","95","85","93","0", NOW+1000]])
                    else:
                        host = "https://openapi.okx.com/api/v5/market"
                        inst = "BTC-USDT" if market == "spot" else "BTC-USDT-SWAP"
                        ticker = (inst, "/ticker", {"code":"0","data":[{"instId":inst,"ts":NOW,"last":"115","open24h":"100"}]})
                        candles = ("/candles", {"code":"0","data":[[str(MINUTE - 60000),"90","95","85","94","0","0","0","1"],
                                                               [str(MINUTE-120000),"90","95","85","93","0","0","0","0"]]})
                    def request(url, params):
                        self.assertIn(ticker[0], params.values())
                        if url == host + ticker[1]:
                            return ticker[2], NOW
                        self.assertEqual(url, host + candles[0])
                        self.assertGreaterEqual(params["limit"], 81)
                        return candles[1], NOW
                    with patch("abupy_ui.crypto.venue_feed._get", request):
                        feed._refresh(market, "BTC", True)
                    quote = feed.snapshot()[1][market]["BTC"]
                    self.assertEqual(quote["points"], [[MINUTE-120000,93], [MINUTE-60000,94], [MINUTE,115]])
                    self.assertEqual(quote["closed"], [[MINUTE-60000,94]])
                    self.assertEqual((quote["price"], quote["open"], quote["ts"]), (115,100,NOW))

    def test_market_streams_use_system_http_proxy_and_honor_host_exclusions(self):
        from abupy_ui.crypto import market
        with patch.object(market, "getproxies", return_value={"https":"http://user:demo@proxy.example:8080"}), \
             patch.object(market, "proxy_bypass", return_value=False):
            options = market._ws_proxy("wss://ws.okx.com/ws/v5/public")
            self.assertEqual(options["http_proxy_host"], "proxy.example")
            self.assertEqual(options["http_proxy_port"], 8080)
            self.assertEqual(options["http_proxy_auth"], ("user", "demo"))
        with patch.object(market, "proxy_bypass", return_value=True):
            self.assertEqual(market._ws_proxy("wss://ws.okx.com/ws/v5/public"), {"http_no_proxy": ["ws.okx.com"]})
