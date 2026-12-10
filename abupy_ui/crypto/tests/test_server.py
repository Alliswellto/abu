import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

from abupy_ui.crypto.live import LiveOrders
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
