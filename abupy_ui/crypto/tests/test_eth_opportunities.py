"""Synthetic minute bars for the offline ETH experiments."""
from decimal import Decimal as D
import unittest

import numpy as np

from abupy_ui.crypto import execution as ex
from abupy_ui.crypto.timing import MINUTE


class LimitExitTest(unittest.TestCase):
    def setUp(self):
        self.bars = np.repeat(np.array([[100.], [100.1], [99.9], [100.], [1.]]), 100, axis=1)
        coin = ex.Coin(self.bars, self.bars[:4].copy(), {},
                       dict(unit=D(1), tickSz=D(".01"), minSz=D(".001"), lotSz=D(".001")))
        self.w = ex.Market(0, 5*MINUTE, 100*MINUTE, {"ETH":coin})

    def fill(self, mode, direction="long"):
        event = dict(time=10*MINUTE, direction=direction, level=100., price=100., atr=1., score=1)
        settings = ex.Management(reinvest=True, take_profit=mode)
        return ex.replay(self.w, {"ETH":[event]}, "floor", "base", allow_shorts=True,
                         risk=D(".03"), management=settings)["trades"][0]

    def test_limit_requires_trade_through_and_never_improves_on_gap(self):
        self.bars[1, 10:14] = [105., 103., 103.01, 105.]
        self.bars[4, 12] = 0
        self.bars[0, 13] = 104.
        limit = self.fill("limit")
        market = self.fill("market")
        self.assertEqual(limit["partAt"], 14*MINUTE)
        self.assertEqual(limit["partPrice"], 103.)
        self.assertEqual(market["partAt"], 12*MINUTE)
        self.assertLess(market["partPrice"], 103.)
        self.assertGreater(limit["fees"], 0.)
        self.assertLess(limit["slip"], market["slip"])

    def test_short_queue_needs_five_basis_points_rounded_outward(self):
        self.bars[2, 11:14] = [97., 96.99, 96.95]
        self.assertEqual(self.fill("limit","short")["partAt"], 13*MINUTE)
        short = self.fill("queue","short")
        self.assertEqual(short["partAt"], 14*MINUTE)
        self.assertEqual(short["partPrice"], 97.)
        self.bars[2, 11:14] = 99.9
        self.bars[1, 11:13] = [103.05, 103.06]
        self.assertEqual(self.fill("queue")["partAt"], 13*MINUTE)

    def test_unfilled_order_never_arms_protection_and_stop_has_priority(self):
        self.bars[1,11] = 103.
        self.bars[1,13] = 104.
        self.bars[2,13] = 96.
        trade = self.fill("limit")
        self.assertIsNone(trade["partAt"])
        self.assertEqual(trade["reason"], "stop")

    def test_retry_reduces_at_following_close_with_slippage(self):
        self.bars[1,11] = 103.03
        self.bars[:4,12] = [102.5,102.8,101.8,102.]
        retry = self.fill("queueRetry")
        self.assertEqual(retry["partAt"], 13*MINUTE)
        self.assertEqual(retry["partPrice"], 101.94)
        self.assertTrue(retry["fallback"])
        self.assertIsNone(self.fill("queue")["partAt"])
        self.bars[1,12] = 103.06
        trade = self.fill("queueRetry")
        self.assertEqual(trade["partPrice"], 103.)
        self.assertFalse(trade["fallback"])

    def test_retry_skips_empty_minutes_and_respects_stop(self):
        self.bars[2,11] = 97.
        self.bars[4,12] = 0
        self.bars[:4,13] = [98.,98.5,97.5,98.]
        short = self.fill("limitRetry","short")
        self.assertEqual((short["partAt"],short["partPrice"]),(14*MINUTE,98.05))
        self.bars[1,13] = 104.
        stopped = self.fill("limitRetry","short")
        self.assertEqual(stopped["reason"],"stop")
        self.assertFalse(stopped["fallback"])
        self.assertIsNone(stopped["partAt"])

    def test_limit_only_supported_for_partial_reductions(self):
        for quarters in (0,4):
            with self.assertRaises(ValueError):
                ex.Management(quarters=quarters, take_profit="limit")
        with self.assertRaises(ValueError):
            ex.Management(take_profit="unknown")


class PolicyTests(unittest.TestCase):
    def test_fixed_entry_and_midpoint_for_clear_space_only(self):
        from abupy_ui.crypto import eth_execution_study as study
        for name, ratio, kind in [("baseLimit","1","limit"),("spaceQueue","1.5","queue"),
                                  ("mid","1.25","market"),("midLimit","1.25","limit")]:
            e = dict(source="breakout",direction="short",obstacle=False)
            hold, plan, cap = study.policy(name)("ETH",e)
            self.assertEqual((hold,plan.target_r,plan.take_profit,cap),(4320,D(ratio),kind,D(".03")))
            self.assertEqual(study.policy(name)("ETH",dict(e,obstacle=True))[1].target_r,D(1))
            self.assertEqual(study.REFS[name], {"baseLimit":"base","spaceQueue":"space","mid":"base",
                                                  "midLimit":"mid"}[name])


class PreviousExpansionTests(unittest.TestCase):
    def test_high_risk_expansion_rejected_with_no_change_to_core_signals(self):
        from abupy_ui.crypto import eth_frequency_audit as audit
        event = dict(source="sync",direction="short",level=100.,atr=4.,obstacle=False)
        self.assertEqual(audit.allowed(event,"prior"),True)
        self.assertFalse(audit.allowed(event,"bounded"))
        self.assertTrue(audit.allowed(dict(event,source="breakout"),"bounded"))
        self.assertFalse(audit.allowed(dict(event,atr=.5,obstacle=True),"room"))
        self.assertTrue(audit.allowed(dict(event,atr=.5),"room"))

    def test_more_signals_do_not_evict_core_at_same_time(self):
        from abupy_ui.crypto import eth_frequency_audit as audit
        core = [dict(time=600000,source="breakout")]
        more = [dict(time=300000,source="sync"),dict(time=600000,source="sync")]
        self.assertEqual(audit.merge(core,more),[more[0],core[0]])
