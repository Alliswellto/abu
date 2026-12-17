"""Cost and trade-path checks on synthetic candles."""
import unittest
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import execution as ex
from abupy_ui.crypto.timing import MINUTE as M


class CostTests(unittest.TestCase):
    def setUp(self):
        raw = np.repeat(np.array([[100.], [100.2], [99.8], [100.], [1.]]), 120, axis=1)
        raw[1,12] = 103.1
        spec = dict(unit=D(1), tickSz=D('.01'), minSz=D('.001'), lotSz=D('.001'))
        self.market = ex.Market(0, 0, 120*M, {'ETH': ex.Coin(raw, raw[:4], {}, spec)})
        self.event = dict(direction='long', level=100., price=100., time=10*M, atr=1., score=1)

    def run_book(self, costs=None, case="base"):
        return ex.replay(self.market, {"ETH":[self.event]}, "floor", case,
                         risk=D(".015"), costs=costs)["trades"][0]

    def test_reprice_entry_stop_partial_and_final_and_restore_default(self):
        old = self.run_book()
        clean = self.run_book(ex.Costs(D(0), D(0)))
        self.assertAlmostEqual(clean["q"], 3.5)
        self.assertGreater(clean["q"], old["q"])
        self.assertEqual(clean["price"], 100)
        self.assertEqual(clean["partPrice"], 103)
        self.assertEqual(clean["fees"], 0)
        self.assertEqual(clean["slip"], 0)
        self.assertGreater(old["slip"], 0)
        self.assertGreater(old["fees"], 0)
        self.assertEqual(old, self.run_book())
        self.assertEqual(old, self.run_book(ex.Costs(ex.engine.FEE_RATE, ex.engine.SLIP_RATE)))

    def test_reject_invalid_or_conflicting_rates(self):
        for bad in (D(-1), D("NaN"), D(1), D("Infinity"), 0.0):
            with self.assertRaises(ValueError):
                ex.Costs(bad, D(0))
            with self.assertRaises(ValueError):
                ex.Costs(D(0), bad)
        with self.assertRaises(ValueError):
            self.run_book(ex.Costs(D(0), D(0)), "allShock")

    def test_only_closed_trades_before_signal_and_drop_one_outlier(self):
        from abupy_ui.crypto.eth_cost_study import admit
        end = 100*1440*M
        rows = [dict(exit=end-(i+1)*M, accountPct=-.1) for i in range(19)]
        rows += [dict(exit=end-20*M, accountPct=10), dict(exit=end, accountPct=10),
                 dict(exit=end-61*1440*M, accountPct=100)]
        self.assertFalse(admit(end, rows, 60))
        rows[0]["accountPct"] = 3
        self.assertTrue(admit(end, rows, 60))
        self.assertFalse(admit(end, rows[1:], 60))

    def test_mark_path_excludes_exit_minute_and_handles_gap_and_short(self):
        from abupy_ui.crypto.eth_cost_study import attribute
        self.market.coins["ETH"].bars[3,10:14] = [99.5, 100, 97, 81]
        t = dict(entry=10*M, exit=13*M, reference=100, q=1, fees=.2, slip=.1, funded=-.01,
                 direction="short", reason="stop", net=-.1)
        r = attribute(self.market, t)
        self.assertAlmostEqual(r["bestBp"], 50)
        self.assertAlmostEqual(r["gross"], .21)
        self.assertEqual(r["outcome"], "costFlip")
        self.assertAlmostEqual(attribute(self.market,dict(t,reason="stop_gap"))["bestBp"],300)
        self.assertEqual(attribute(self.market,dict(t,exit=11*M))["bestBp"],0)
        self.assertEqual(attribute(self.market,dict(t,net=-1))["outcome"],"grossLoss")
        self.assertEqual(attribute(self.market,dict(t,net=1))["outcome"],"win")

    def test_exit_pair_keeps_original_quantity_and_is_not_a_second_wallet(self):
        from abupy_ui.crypto import eth_cost_study as study
        event = dict(self.event, source="session")
        hold, cfg, risk = study.turnover._policy("ETH", event)
        hit = self.market.index(event["time"])
        trade, _, _ = ex._trade(self.market, "ETH", event, hit, hit, 100., ex.CAPITAL, 700.,
                                ex.engine.FEE_RATE, "floor", hold, risk, cfg)
        row = dict(ex.engine._out(trade), reference=100.)
        study._paired(self.market, [event], [row])
        self.assertEqual(row["net"], float(trade["net"]))
        self.assertLess(row["net60"], row["net90"])
        self.assertLess(row["net90"], row["net"])
        with self.assertRaisesRegex(ValueError, '仓量'):
            study._paired(self.market, [event], [dict(row, q=2*row["q"])])

    def test_short_protection_keeps_original_distance_and_uses_minimum(self):
        from abupy_ui.crypto import eth_cost_study as study
        short = dict(self.event, direction="short", atr=.1)
        self.assertEqual(study._targets(short, 100., 60), (D("100.9"), D("99.4")))
        self.assertEqual(study._targets(self.event, 100., 90), (D("97"), D("100.9")))
