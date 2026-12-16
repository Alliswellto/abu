import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from abupy_ui.crypto.live import LiveOrders
from abupy_ui.crypto.market import MarketFeed
from abupy_ui.crypto.paper import Account
from abupy_ui.crypto.server import create_server


class FeedFixture:
    def snapshot(self):
        return 1, {"spot": {"BTC": {"price": 100, "ts": time.time() * 1000}}, "perp": {}}


class TerminalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "account"
        self.venue = Mock()
        self.venue.configured.return_value = True
        live = LiveOrders(path, {"binance": self.venue, "okx": self.venue})
        self.server = create_server(0, FeedFixture(), Account(path), live)
        worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, **headers):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        self.addCleanup(conn.close)
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        return response.status, response.read()

    def test_event_stream_supports_full_and_compact_clients(self):
        feed = MarketFeed()
        self.server.feed = feed
        self.addCleanup(feed.stop)
        now = int(time.time() * 1000)
        feed._store_tick("spot", "BTC", 100, 90, now, True)
        for query in ("", "?compact=1"):
            with self.subTest(query=query):
                conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
                conn.request("GET", "/api/events" + query)
                with conn.getresponse() as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.getheader("Content-Type"), "text/event-stream")
                    line = response.readline()
                    self.assertTrue(line.startswith(b"data: "))
                    q = json.loads(line[6:])["spot"]["BTC"]
                    self.assertEqual((q["price"], q["ts"], q["closed"]), (100, now, []))
                    self.assertEqual("points" in q, not query)
                conn.close()

    def test_order_uses_server_quote_ignoring_client_price(self):
        order = dict(id=str(uuid4()), market="spot", symbol="BTC", action="buy", quantity="1", price=3)
        status, data = self.request("POST", "/api/orders", json.dumps(order),
                                    **{"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["price"], "100")
        self.assertEqual(json.loads(self.request("GET", "/api/account")[1])["cash"], "99900")

    def test_foreign_origin_and_unlisted_files(self):
        self.assertEqual(self.request("POST", "/api/orders", "{}", Origin="https://example.org",
                                      **{"Content-Type": "application/json"})[0], 403)
        self.assertEqual(self.request("GET", "/paper.py")[0], 404)
        self.assertEqual(self.request("GET", "/api/account", Host="example.org")[0], 403)

    def test_confirmed_live_order_and_lookup_use_selected_adapter(self):
        self.venue.place.return_value = {"orderId": "42", "status": "submitted"}
        self.venue.lookup.return_value = {"orderId": "42", "status": "FILLED"}
        order = dict(id=str(uuid4()), venue="binance", market="perp", symbol="ETH",
                     action="close_long", quantity="0.01", price="1250")
        headers = {"Content-Type": "application/json"}
        self.assertEqual(self.request("POST", "/api/live/orders", json.dumps(order), **headers)[0], 400)
        self.venue.place.assert_not_called()
        order["confirmed"] = True
        response = self.request("POST", "/api/live/orders", json.dumps(order), **headers)
        self.assertEqual(json.loads(response[1])["orderId"], "42")
        lookup = self.request("POST", "/api/live/status", json.dumps({"id": order["id"]}), **headers)
        self.assertEqual(json.loads(lookup[1])["status"], "FILLED")
        snapshot = json.loads(self.request("GET", "/api/live")[1])
        self.assertEqual(snapshot["orders"][0]["status"], "FILLED")
        self.venue.place.assert_called_once()

    def test_analysis_symbols_are_listed_and_cannot_route_orders(self):
        status, body = self.request("GET", "/api/symbols")
        self.assertEqual(status, 200)
        config = json.loads(body)
        self.assertIn("SOL", config["symbols"])
        self.assertEqual(config["tradeSymbols"], ["BTC", "ETH"])
        self.assertEqual(self.request("GET", "/signals.js")[0], 200)
        order = dict(id=str(uuid4()), venue="okx", market="spot", symbol="SOL",
                     action="buy", quantity="1", price="100", confirmed=True)
        for symbol in ("SOL", "MU", "BTW"):
            for endpoint in ("/api/orders", "/api/live/orders"):
                with self.subTest(symbol=symbol, endpoint=endpoint):
                    code, _ = self.request("POST", endpoint, json.dumps(dict(order, symbol=symbol)),
                                           **{"Content-Type": "application/json"})
                    self.assertEqual(code, 400)
        self.venue.place.assert_not_called()

    def test_watchlist_has_dollar_stocks_and_binance_bitway(self):
        _, body = self.request("GET", "/api/symbols")
        config = json.loads(body)
        catalog = {row["symbol"]: row for row in config["instruments"]}
        self.assertEqual({symbol for symbol, row in catalog.items() if row["kind"] == "equity"},
                         {"MU", "NVDA", "SNDK", "TSLA"})
        self.assertTrue(all(catalog[symbol]["currency"] == "USD" for symbol in ("MU", "NVDA", "SNDK", "TSLA")))
        self.assertEqual((catalog["BTW"]["name"], catalog["BTW"]["source"], catalog["BTW"]["currency"]),
                         ("Bitway", "Binance Alpha", "USDT"))
        self.assertFalse(set(catalog).intersection(config["tradeSymbols"]))

    def test_instrument_route_is_allowlisted_and_caches_per_symbol(self):
        with patch("abupy_ui.crypto.instruments.fetch_equity", side_effect=lambda symbol: {"symbol": symbol}) as feed:
            for symbol in ("MU", "NVDA", "MU"):
                status, body = self.request("GET", "/api/instrument?symbol=" + symbol)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["symbol"], symbol)
            for query in ("", "?symbol=UNKNOWN", "?symbol=BTC", "?symbol=MU&symbol=BTW"):
                self.assertEqual(self.request("GET", "/api/instrument" + query)[0], 400)
            self.assertEqual(feed.call_count, 2)

    def test_failed_quote_is_reported_without_a_fake_price(self):
        with patch("abupy_ui.crypto.instruments.fetch_bitway", side_effect=OSError("upstream offline")) as feed:
            for _ in range(2):
                status, body = self.request("GET", "/api/instrument?symbol=BTW")
                self.assertEqual(status, 502)
                self.assertIn("error", json.loads(body))
            feed.assert_called_once_with("BTW")

    def test_chart_and_forward_reads_have_no_order_side_effects(self):
        example = {"bars": [], "source": "OKX", "signals": [], "evaluation": None}
        with patch.object(self.server.analysis, "chart", return_value=example) as read:
            for path in ("/api/analysis?market=perp&interval=5m", "/api/forward",
                         "/charts.js", "/evaluation.js", "/chart-data.js", "/lab.js", "/reports/2026-12-14.md",
                         "/reports/cost-study.json", "/reports/cost-study.md", "/swing-lab.js",
                         "/reports/cycle-study.json", "/reports/cycle-study.md", "/reports/cycle-plan.md",
                         "/reports/swing-study.md", "/reports/swing-study.json", "/reports/swing-plan.md"):
                code, data = self.request("GET", path)
                self.assertEqual(code, 200)
                if path.startswith("/api/"):
                    body = json.loads(data)
                    trial = body.get("forward", body)
                    self.assertEqual(trial["summary"]["initial"], 700)
                    self.assertEqual((trial["venue"],trial["market"],trial["symbol"]), ("okx","perp","BTC"))
            self.assertEqual(self.request("GET", "/api/analysis?interval=1m&interval=3m")[0], 400)
            read.assert_called_once_with("BTC", "okx", "perp", "5m", "baseline")
        self.venue.place.assert_not_called()

    def test_native_research_has_no_ledger_or_training_download(self):
        with patch.object(self.server.analysis, "chart", return_value={"signals": []}) as chart:
            status, data = self.request("GET", "/api/analysis?profile=native&market=perp&interval=30m")
            chart.assert_called_once_with("BTC","okx","perp","30m","native")
            self.assertEqual(status, 200)
            self.assertNotIn("forward", json.loads(data))
        self.assertEqual(self.request("GET", "/reports/abu-training.json")[0], 404)
        for asset in ("abu-plan.md", "abu-study.md", "abu-study.json"):
            self.assertEqual(self.request("GET", "/reports/"+asset)[0], 200)
        self.venue.place.assert_not_called()

    def test_intrabar_research_cannot_route_orders_or_attach_a_ledger(self):
        with patch.object(self.server.analysis, "chart", return_value={"signals": []}) as chart:
            status, data = self.request("GET", "/api/analysis?profile=timing&market=perp&interval=5m")
            chart.assert_called_once_with("BTC","okx","perp","5m","timing")
            self.assertEqual(status, 200)
            self.assertNotIn("forward", json.loads(data))
        for asset in ("refinement-plan.md", "rotation-plan.md", "confirmation-plan.md",
                      "timing-plan.md", "timing-study.md", "timing-study.json", "validation-study.json",
                      "flow-plan.md", "flow-study.md", "flow-study.json",
                      "entry-plan.md", "entry-cost-plan.md", "entry-study.json", "entry-study.md",
                      "trend-plan.md", "regime-plan.md"):
            self.assertEqual(self.request("GET", "/reports/"+asset)[0], 200)
        self.venue.place.assert_not_called()

    def test_dual_profile_exposes_an_independent_gated_ledger(self):
        with patch.object(self.server.analysis, "chart", return_value={"signals": []}):
            code, body = self.request("GET", "/api/analysis?profile=dual90&market=perp&interval=5m")
        trial = json.loads(body)["forward"]
        self.assertEqual(code, 200)
        self.assertEqual(trial["profile"], "dual90")
        self.assertEqual((trial["summary"]["initial"], trial["summary"]["tradeCount"]), (700, 0))
        self.assertEqual(self.request("GET", "/api/dual-forward")[0], 200)
        self.assertTrue(json.loads(self.request("GET", "/api/forward")[1])["archived"])
        self.venue.place.assert_not_called()
