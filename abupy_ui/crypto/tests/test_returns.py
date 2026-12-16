"""Frozen 10x comparisons. All prices, signals and settlements are synthetic."""
import unittest
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import execution as ex
from abupy_ui.crypto.timing import MINUTE as M


class ManagementTests(unittest.TestCase):
    def setUp(self):
        self.raw = np.repeat(np.array([[100.], [100.2], [99.8], [100.], [1.]]), 1600, axis=1)
        self.coin = ex.Coin(self.raw, self.raw[:4].copy(), {480: D(".01"), 960: D(0), 1440: D(0)},
                            dict(unit=D(1), tickSz=D(".01"), minSz=D(".001"), lotSz=D(".001")))
        self.market = ex.Market(0, 0, 1600*M, {"ETH": self.coin})
        self.event = dict(direction="long", level=100., price=100., time=10*M, atr=1., score=1)

    def simulate(self, **kwargs):
        result = ex.replay(self.market, {"ETH": [self.event]}, "floor", "base",
                           allow_shorts=True, management=ex.Management(**kwargs))
        return result["trades"][0]

    def test_zero_cut_still_arms_floor(self):
        self.raw[1, 11] = 103.
        t = self.simulate(quarters=0)
        self.assertEqual((t["reason"], t["exit"], t["partAt"], t["partQ"]),
                         ("floor_gap", 12*M, None, 0))
        self.assertAlmostEqual(t["net"], (t["exitPrice"]-t["price"])*t["q"]-t["fees"])

    def test_quarter_rounded_to_lots_and_funding_on_remaining_exposure(self):
        self.raw[:4, 11:481] = np.array([[102., 103., 101., 102.]]).T
        t = self.simulate(quarters=1)
        self.assertAlmostEqual(t["partQ"], int(round(t["q"]*1000))//4/1000.)
        self.assertAlmostEqual(t["funded"], -(t["q"]-t["partQ"])*.01)
        self.assertAlmostEqual(t["net"], (t["exitPrice"]-t["price"])*(t["q"]-t["partQ"])
                               + (t["partPrice"]-t["price"])*t["partQ"]-t["fees"]+t["funded"])

    def test_full_take_at_gap_and_ambiguous_stop_first(self):
        self.raw[:4, 11] = [105., 106., 104., 105.]
        t = self.simulate(quarters=4)
        self.assertEqual((t["reason"], t["partAt"], t["exitPrice"]), ("target", None, 104.94))
        self.raw[:4, 11] = [100., 106., 96., 105.]
        self.assertEqual(self.simulate(quarters=4)["reason"], "stop")

    def test_target_and_initial_stop_are_independent(self):
        self.raw[1, 11] = 103.
        self.raw[2, 12] = 97.5
        t = self.simulate(target_r=D("1.5"), stop_atr=2)
        self.assertEqual((t["reason"], t["partAt"], t["stop"]), ("stop", None, 98.))

    def test_staircase_waits_for_completed_quarter_hour(self):
        self.raw[:4, 11:15] = np.array([[102., 107., 101., 106.5]]).T
        self.raw[:4, 15] = [105., 106., 102., 103.]
        t = self.simulate(lock="steps")
        self.assertEqual((t["reason"], t["exit"], t["exitPrice"]), ("steps", 16*M, 102.94))
        self.raw[3, 14] = 105.9
        self.assertNotEqual(self.simulate(lock="steps")["reason"], "steps")
        self.assertEqual(self.simulate(lock="trail")["exitPrice"], 102.84)

    def test_short_trailing_stop_moves_down_and_gap_is_adverse(self):
        self.event["direction"] = "short"
        self.raw[:4, 11:15] = np.array([[98., 99., 93., 93.5]]).T
        self.raw[:4, 15] = [98., 99., 96., 97.]
        for name in ("steps", "trail"):
            t = self.simulate(lock=name)
            self.assertEqual((t["reason"], t["exit"], t["exitPrice"]), (name+"_gap", 15*M, 98.05))

    def test_budget_variants_and_risk_cap_include_costs(self):
        def notional(equity, reinvest, risk=None):
            plan = ex._position(self.coin, "ETH", self.event, 10*M, 100., D(equity), D(".001"),
                                risk, management=ex.Management(reinvest=reinvest))
            return plan["entryPrice"]*plan["quantity"], plan["plannedRisk"]
        self.assertEqual(notional(700, True), notional(700, False))
        self.assertLessEqual(notional(1400, False)[0], 1750)
        self.assertTrue(3499 < notional(1400, True)[0] <= 3500)
        self.assertTrue(874 < notional(350, True)[0] <= 875)
        self.assertTrue(41 < notional(1400, True, D(".03"))[1] <= 42)

    def test_invalid_controls_cannot_silently_change_the_experiment(self):
        for kw in [dict(quarters=-1), dict(quarters=5), dict(quarters=1.5),
                   dict(lock="future"), dict(target_r=D(0)), dict(stop_atr=-1)]:
            with self.assertRaises(ValueError):
                self.simulate(**kw)
        with self.assertRaises(ValueError):
            ex.replay(self.market, {}, "touch", "base", management=ex.Management(quarters=1))

    def test_split_protection_never_uses_the_activation_minute(self):
        self.raw[:4, 11] = [100., 103., 99., 102.]
        self.raw[:4, 12] = [102., 102., 100., 100.]
        t = self.simulate(quarters=1, lock="equivalent")
        self.assertEqual((t["reason"], t["exit"], t["exitPrice"]), ("equivalent", 13*M, 100.98))

    def test_side_overrides_only_apply_to_the_opening_symbol_and_direction(self):
        overrides = {("ETH", "short"): (90, ex.DEFAULT)}
        def simulate():
            return ex.replay(self.market, {"ETH": [self.event]}, "floor", "base",
                             allow_shorts=True, hold=30, by_side=overrides)["trades"][0]["exit"]
        self.assertEqual(simulate(), 40*M)
        self.event["direction"] = "short"
        self.assertEqual(simulate(), 100*M)
        with self.assertRaises(ValueError):
            ex.replay(self.market, {}, "floor", "base", by_side={("ETH", "short"): (0, ex.DEFAULT)})


class AttributionTests(unittest.TestCase):
    def test_training_uses_prior_years_only_without_incomplete_positions(self):
        from abupy_ui.crypto import returns_study as rs
        data = {2021: {k: [{"symbol":"ETH","direction":"short","base":0,"three":1}]
                       for k in rs.DECISION}}
        self.assertEqual(rs.learn(data)["ETH", "short"], "three")
        self.assertEqual(rs.learn(data)["BTC", "short"], "base")
        data[2021]["allShock"][0]["three"] = -1
        self.assertEqual(rs.learn(data)["ETH", "short"], "base")
        data[2021]["allShock"][0]["three"] = None
        self.assertEqual(rs.learn(data)["ETH", "short"], "base")

    def test_altered_entry_quantity_invalidates_paired_returns(self):
        from abupy_ui.crypto import returns_study as rs
        t = dict(symbol="ETH", entry=10, price=100., q=2., direction="short", net=-2.)
        with self.assertRaises(ValueError):
            rs.paired_stats([t], [dict(t, q=3.)])
        d = rs.paired_stats([t], [dict(t, net=4.)])
        self.assertEqual((d["improved"], d["worse"], d["unchanged"], d["change"]), (1, 0, 0, 6.))

    def test_score_only_compares_complete_early_years(self):
        from abupy_ui.crypto import returns_study as rs
        windows = {y: {k: dict(net=50, loss=9) for k in rs.DECISION} for y in rs.TRAIN}
        windows[2021]["nextOpen"]["net"] = 1
        windows[2022]["allShock"]["loss"] = 51
        self.assertEqual(rs.score(windows), 73.)
        windows[2021]["base"] = dict(unavailable="missing")
        self.assertIsNone(rs.score(windows))
        with self.assertRaises(ValueError):
            rs.score(dict(windows, future={}))

    def test_paired_export_distinguishes_skipped_trades_and_new_fills(self):
        from abupy_ui.crypto import returns_study as rs
        old = dict(entry=10, symbol="ETH", direction="short", net=3.)
        paired = dict(entry=10, net=7.)
        shifted = dict(old, entry=60)
        self.assertEqual(list(rs.entry_changes([old], [paired], [shifted])),
                         [(old, paired, None), (None, None, shifted)])
        with self.assertRaises(ValueError):
            list(rs.entry_changes([old], [dict(paired, entry=11)], []))
