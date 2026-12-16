"""Causal signal construction and wallet attribution for the frequency study."""
import unittest
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import steady_study as st
from abupy_ui.crypto.timing import FIVE


class SteadyTests(unittest.TestCase):
    def setUp(self):
        self.values = np.repeat(np.array([[101.], [99.], [100.], [5.], [100.], [100.]]), 600, axis=1)
        self.trend = np.repeat(np.array([[102.], [1.]]), 200, axis=1)
        self.oi = np.full(600, 100.)
        self.i = 590
        j = self.i-1
        self.oi[j] = 93.
        self.values[2, j] = 96.
        self.values[2, self.i] = 101.
        self.values[2, j-576] = self.values[5, j-576] = 90.

    def signal(self, lag=5):
        events = st.unwinds(0, self.values, self.trend, self.oi, lag)
        return next((e for e in events if e["time"] == (self.i+1)*FIVE), None)

    def test_uses_closed_candles_and_lagged_snapshots(self):
        event = self.signal()
        self.assertEqual(event["direction"], "long")
        self.assertEqual(event["level"], 101.)
        self.assertEqual([x["hours"] for x in event["windows"]], [1, 8, 12])
        self.oi[self.i:] = np.nan
        self.values[:, self.i+1:] = np.nan
        self.trend[:, (self.i+1)//3:] = np.nan
        self.assertEqual(event, self.signal())
        self.assertIsNone(self.signal(15))
        self.oi[self.i-1] = np.nan
        self.assertIsNone(self.signal())

    def test_missing_start_and_missing_confirmation(self):
        self.oi[self.i-13] = np.nan
        self.assertEqual([x["hours"] for x in self.signal()["windows"]], [8, 12])
        self.values[5, self.i-1] = 80
        self.assertIsNone(self.signal())
        self.values[5, self.i-1] = 100
        self.values[2, self.i] = 99
        self.assertIsNone(self.signal())

    def test_short_and_overlapping_windows(self):
        self.values[2, self.i-1] = 105.
        self.values[2, self.i] = 99.
        self.values[2, self.i-577] = self.values[5, self.i-577] = 120.
        self.trend[0] = 98
        event = self.signal()
        self.assertEqual((event["direction"], event["level"]), ("short", 99.))
        core = dict(event, source="breakout", score=2)
        self.assertEqual(st.merge([core], [event], (1, 8)), [core])
        self.assertEqual(len(st.merge([], [event], (1, 8))), 1)
        self.assertEqual(st.merge([], [event], ()), [])

    def test_cap_and_holding_time_are_specific_to_order(self):
        short = dict(direction="short", source="breakout")
        other = dict(short, source="unwind")
        for name, side, duration, limit in (
                ("original", short, 72, None), ("cap", short, 72, D(".03")),
                ("blend", other, 24, D(".015")), ("gentle", other, 24, D(".01")),
                ("low", short, 72, D(".02"))):
            hold, settings, cap = st.management(name)("ETH", side)
            self.assertEqual((hold, cap), (duration*60, limit))
            self.assertTrue(settings.reinvest)

    def test_wallet_difference_accounts_for_missed_and_compounded_trades(self):
        def trade(i, net, source="breakout"):
            return dict(symbol="BTC", direction="long", entry=i, exit=i+1, net=net, source=source)
        old = dict(n=2, net=15, trades=[trade(1, 5), trade(2, 10)])
        new = dict(n=3, net=13, trades=[trade(1, 6), trade(3, 8, "unwind"), trade(4, -1, "unwind")])
        d = st.compare(new, old)
        self.assertEqual((d["deltaN"], d["deltaNet"], d["commonDelta"]), (1, -2, 1))
        self.assertEqual((d["extraN"], d["extraNet"], d["extraW3"]), (2, 7, -1))
        self.assertEqual((d["missedN"], d["missedNet"]), (1, 10))

    def test_review_requires_incremental_actual_profit_and_controls_downside(self):
        def row():
            return dict(compare=dict(deltaN=10, deltaNet=20, extraNet=19, extraW3=2),
                        net=50, w5=4, dd=16, positive=16, liquidations=0)
        base = {k: row() for k in st.CASES}
        candidate = {k: row() for k in st.CASES}
        self.assertTrue(st.assess(candidate, base)["eligible"])
        for k, value in (("extraNet", -1), ("deltaNet", -1), ("extraW3", -1), ("deltaN", 0)):
            bad = {**candidate, "base": row()}
            bad["base"]["compare"][k] = value
            self.assertFalse(st.assess(bad, base)["eligible"])
        for k, value in (("dd", 19), ("liquidations", 1), ("w5", -1)):
            bad = {**candidate, "allShock": dict(row(), **{k: value})}
            self.assertFalse(st.assess(bad, base)["eligible"])
        self.assertFalse(st.assess({**candidate, "late": dict(unavailable="缺少标记价")}, base)["eligible"])

    def test_peer_must_lead_and_high_volume_must_precede_trigger(self):
        i = self.i
        j = i-1
        self.values[2, j] = 103
        self.values[5, j] = 104
        self.values[2, i] = 105.5
        self.values[0, i] = 106
        self.values[3, j-47:j+1] = 12
        self.trend[1, (j-47)//3-1] = .3
        def fired():
            return any(e["time"] == (i+1)*FIVE for e in st.followers(0, self.values, self.trend, 5))
        self.assertTrue(fired())
        self.values[5, j] = 102
        self.assertFalse(fired())
        self.values[5, j] = 104
        self.values[3, j-47:j+1] = 5
        self.values[3, i:] = 9999
        self.assertFalse(fired())

    def test_disjoint_excludes_replacements_and_accepts_end_to_start(self):
        def trade(entry, end, source):
            return dict(symbol="BTC", direction="long", net=1, entry=entry, exit=end, source=source)
        original = dict(n=1, net=1, trades=[trade(10, 20, "breakout")])
        updated = dict(n=2, net=2, trades=[trade(12, 19, "unwind"), trade(20, 23, "follow")])
        result = st.compare(updated, original)
        self.assertEqual((result["disjointN"], result["disjointNet"], result["extraN"]), (1, 1, 2))

    def test_followers_require_lagged_aligned_inputs(self):
        with self.assertRaises(ValueError):
            st.followers(0, self.values, self.trend, 0)
        with self.assertRaises(ValueError):
            st.followers(0, self.values, self.trend[:, :-2], 5)
