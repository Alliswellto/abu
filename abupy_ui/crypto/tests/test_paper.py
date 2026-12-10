import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from abupy_ui.crypto.paper import Account


class PaperTradingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "account.sqlite3"
        self.account = Account(self.path)
        self.quote = {"price": 100, "ts": time.time() * 1000}

    def order(self, action, qty, market="spot", symbol="BTC", key=None):
        request = dict(id=key or str(uuid4()), market=market, symbol=symbol,
                       action=action, quantity=qty)
        return self.account.execute(request, lambda market, symbol: self.quote)

    def test_spot_cash_and_inventory_survive_restart(self):
        self.order("buy", "2")
        self.quote["price"] = 125
        self.order("sell", "0.5")
        state = Account(self.path).state()
        self.assertEqual(Decimal(state["cash"]), Decimal("99862.5"))
        self.assertEqual(Decimal(state["positions"]["spot:BTC"]["qty"]), Decimal("1.5"))
        self.assertEqual(len(state["fills"]), 2)

    def test_short_uses_margin_and_realizes_profit_on_partial_close(self):
        self.order("open_short", "3", "perp", "ETH")
        self.quote["price"] = 80
        self.order("close_short", "1", "perp", "ETH")
        state = self.account.state()
        self.assertEqual(Decimal(state["cash"]), 99820)
        self.assertEqual(Decimal(state["positions"]["short:ETH"]["cost"]), 200)

    def test_weighted_long_basis_and_complete_exit(self):
        self.order("open_long", "1", "perp")
        self.quote["price"] = 200
        self.order("open_long", "1", "perp")
        self.order("close_long", "2", "perp")
        self.assertEqual(Decimal(self.account.state()["cash"]), 100100)
        self.assertFalse(self.account.state()["positions"])

    def test_invalid_orders_leave_account_intact(self):
        for action, qty, market in [("buy", "1001", "spot"), ("sell", "1", "spot"),
                                   ("buy", "NaN", "spot"), ("buy", "1e-1000", "spot"),
                                   ("open_long", "1", "spot"), ("close_long", "1", "perp")]:
            with self.subTest(action=action, qty=qty), self.assertRaises(ValueError):
                self.order(action, qty, market)
        self.quote["ts"] -= 61_000
        with self.assertRaises(ValueError):
            self.order("buy", "2")
        self.assertFalse(self.account.state()["fills"])
        self.assertEqual(Decimal(self.account.state()["cash"]), 100000)

    def test_retry_is_idempotent_and_conflicting_reuse_rejected(self):
        key = str(uuid4())
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.order, "buy", "1", key=key) for _ in range(2)]
            for future in futures:
                future.result()
        self.assertEqual(len(self.account.state()["fills"]), 1)
        with self.assertRaises(ValueError):
            self.order("sell", "1", key=key)
