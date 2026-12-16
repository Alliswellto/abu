"""Confirmed swing points must be reproducible at decision time."""
import unittest
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import execution as ex, pivot_study as ps
from abupy_ui.crypto.timing import MINUTE as M


class SwingTests(unittest.TestCase):
    def setUp(self):
        self.raw = np.repeat(np.array([[100.], [101.], [99.], [100.], [1.]]), 1440, axis=1)
        self.coin = ex.Coin(self.raw, self.raw[:4].copy(), {480: D(0), 960: D(0)},
                            dict(unit=D(1), tickSz=D(".01"), minSz=D(".001"), lotSz=D(".001")))
        self.m = ex.Market(0, 0, 1440*M, {"ETH": self.coin})
        self.raw[1, 10] = 106.
        self.raw[2, 10] = 97.
        self.e = dict(time=25*M, direction="long", level=100., atr=1., score=1)

    def levels(self, when=25, fill=None, side="long"):
        return ps.levels(self.m, "ETH", dict(self.e, time=when*M, direction=side),
                         when if fill is None else fill, 100., 5)

    def test_confirmation_delay_and_prefix(self):
        self.assertEqual(self.levels(24), (None, None))
        a, b = self.levels()
        self.assertEqual((a.time, a.confirmed, a.price, b.price), (10*M, 25*M, 97., 106.))
        self.raw[1, 25:] = 150.
        self.raw[2, 25:] = 75.
        self.assertEqual(self.levels(), (a, b))
        self.assertEqual(self.levels(fill=26), (None, None))

    def test_latest_valid_stop_and_closest_target_mirror(self):
        self.raw[1, 25] = 104.
        self.raw[2, 25] = 98.
        a, b = self.levels(40)
        self.assertEqual((a.price, b.price), (98., 104.))
        self.assertEqual(self.levels(40, side="short"), (b, a))
        self.raw[1, 39] = 105.
        self.assertEqual(self.levels(40)[1].price, 106.)
        self.raw[1, 15] = 106.
        self.assertIsNone(self.levels(40)[1])

    def test_prices_and_sizing_are_used_by_the_engine(self):
        self.raw[1, 26] = 106.
        self.raw[:4, 27] = [100.5, 101., 96., 99.]
        r = ps.simulate(self.m, {"ETH": [self.e]}, "base", "swing", 5, True)
        t, = r["trades"]
        self.assertAlmostEqual(t["stop"], 96.99)
        self.assertAlmostEqual(t["target"], 105.99)
        self.assertLessEqual(t["riskPct"], 5)
        self.assertEqual(t["reason"], "floor")
        self.assertGreater(t["partQ"], 0.)

    def test_close_barrier_and_bad_net_payoff(self):
        self.raw[1, 10] = 102.
        def n(rule):
            return ps.simulate(self.m, {"ETH": [self.e]}, "base", rule, 5, True)["n"]
        self.assertEqual([n(k) for k in ("swing", "payoff", "space")], [1, 0, 0])
        self.raw[1, 10] = 101.
        self.assertEqual([n(k) for k in ("swing", "payoff", "space")], [0, 0, 1])
        self.raw[1, :25] = 100.1
        self.raw[1, 10] = 100.25
        self.assertEqual(n("swing"), 0)

    def test_short_mirror_and_liquidation_limit(self):
        self.e.update(direction="short")
        r = ps.simulate(self.m, {"ETH": [self.e]}, "base", "swing", 5, False)
        t, = r["trades"]
        self.assertEqual((t["stop"], t["target"]), (106.01, 97.01))
        self.raw[1, 10] = 112.
        self.assertEqual(ps.simulate(self.m, {"ETH": [self.e]}, "base", "swing", 5, True)["n"], 0)

    def test_fifteen_minute_pivot_not_known_at_second_right_bar_open(self):
        self.raw[1, 30] = 107.
        self.e.update(time=70*M)
        self.assertIsNone(ps.levels(self.m, "ETH", self.e, 70, 100., 15)[1])
        self.e["time"] = 75*M
        self.assertEqual(ps.levels(self.m, "ETH", self.e, 75, 100., 15)[1].confirmed, 75*M)
        self.raw[1, 77] = 108.
        self.e["time"] = 80*M
        self.assertIsNone(ps.levels(self.m, "ETH", self.e, 80, 100., 15)[1])

    def test_abstaining_does_not_block_simultaneous_eligible_coin(self):
        flat = self.raw.copy()
        flat[2] = 99.
        self.m.coins["BTC"] = ex.Coin(flat, self.coin.marks, self.coin.funding, self.coin.spec)
        book = {"BTC": [self.e], "ETH": [self.e]}
        t, = ps.simulate(self.m, book, "base", "swing", 5, True)["trades"]
        self.assertEqual(t["symbol"], "ETH")

    def test_chart_preserves_confirmed_support_and_resistance(self):
        t, = ps.simulate(self.m, {"ETH": [self.e]}, "base", "original", 15, False)["trades"]
        data = ps.example(self.m, t)
        self.assertEqual(data["frames"][5]["resistance"]["price"], 106.)
        self.assertEqual(data["frames"][5]["support"]["price"], 97.)
        self.assertEqual(data["frames"][5]["bars"][2], [10*M, 100., 106., 97., 100.])

    def test_baseline_audit_separates_target_barriers_from_wider_stops(self):
        t, = ps.simulate(self.m, {"ETH": [self.e]}, "base", "original", 15, False)["trades"]
        self.raw[1, 10] = 102.
        self.raw[2, 10] = 96.
        a = ps.audit_entry(self.m, t, 5)
        self.assertEqual((a["wider"], a["barrier"]), (True, True))
        self.assertLessEqual(a["defense"].confirmed, t["signal"])
        self.raw[1, 10] = 101.
        self.assertIsNone(ps.audit_entry(self.m, t, 5)["barrier"])
