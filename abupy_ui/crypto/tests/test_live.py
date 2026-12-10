import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

from abupy_ui.crypto.live import LiveOrders
from abupy_ui.crypto.live_errors import Rejected, Uncertain


class LiveOrderTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "orders.sqlite3"
        self.adapter = Mock()
        self.adapter.configured.return_value = True
        self.adapter.place.return_value = {"orderId": "453", "status": "submitted"}
        self.adapters = {"binance": self.adapter, "okx": self.adapter}
        self.orders = LiveOrders(self.path, self.adapters)
        self.order = dict(id=str(uuid4()), venue="okx", symbol="BTC", market="perp",
                          action="close_short", price="50000.1", quantity="1", confirmed=True)

    def test_requires_confirmation_credentials_and_valid_limit_order(self):
        for changes in [dict(confirmed=False), dict(confirmed=1), dict(price="NaN"), dict(price="0"),
                        dict(quantity="-2"), dict(market="spot"), dict(venue="other"), dict(id="bad")]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.orders.submit(dict(self.order, **changes))
        self.adapter.configured.return_value = False
        with self.assertRaises(ValueError):
            self.orders.submit(self.order)
        self.adapter.place.assert_not_called()
        self.assertFalse(self.orders.state()["orders"])

    def test_overlapping_requests_dispatch_only_once(self):
        started, release = threading.Event(), threading.Event()
        def hold(request, client_id):
            started.set()
            release.wait(3)
            return {"orderId": "123", "status": "submitted"}
        self.adapter.place.side_effect = hold
        with ThreadPoolExecutor() as pool:
            first = pool.submit(self.orders.submit, self.order)
            self.assertTrue(started.wait(1))
            duplicate = self.orders.submit(self.order)
            self.assertIn(duplicate["status"], ("unknown", "pending"))
            release.set()
            self.assertEqual(first.result()["orderId"], "123")
        with self.assertRaises(ValueError):
            self.orders.submit(dict(self.order, quantity="2"))
        self.adapter.place.assert_called_once()
        self.assertEqual(self.orders.state()["orders"][0]["quantity"], "1")

    def test_timeout_survives_restart_and_lookup_never_resends(self):
        self.adapter.place.side_effect = Uncertain("结果待确认")
        self.assertEqual(self.orders.submit(self.order)["status"], "unknown")
        restarted = LiveOrders(self.path, self.adapters)
        key = self.order["id"]
        self.assertEqual(restarted.submit(self.order)["status"], "unknown")
        self.adapter.lookup.return_value = None
        self.assertEqual(restarted.refresh(key)["status"], "unknown")
        self.adapter.lookup.return_value = {"orderId": "22", "status": "filled"}
        self.assertEqual(restarted.refresh(key)["status"], "filled")
        self.assertEqual(restarted.submit(self.order)["orderId"], "22")
        self.assertEqual(self.adapter.place.call_count, 1)
        self.assertEqual(self.adapter.place.call_args.args[1], self.adapter.lookup.call_args.args[1])

    def test_rejection_and_crash_are_durable(self):
        self.adapter.place.side_effect = Rejected("价格精度无效")
        self.assertEqual(self.orders.submit(self.order)["status"], "rejected")
        self.assertEqual(self.orders.submit(self.order)["message"], "价格精度无效")
        self.assertEqual(self.adapter.place.call_count, 1)
        self.adapter.place.side_effect = KeyboardInterrupt()
        second = dict(self.order, id=str(uuid4()))
        with self.assertRaises(KeyboardInterrupt):
            self.orders.submit(second)
        recovered = LiveOrders(self.path, self.adapters).submit(second)
        self.assertIn(recovered["status"], ("pending", "unknown"))
        self.assertEqual(self.adapter.place.call_count, 2)
