"""Offline price-path diagnostics must respect the replay minute conventions."""
import json
import unittest

import numpy as np

from abupy_ui.crypto.execution import Coin, Market
from abupy_ui.crypto.timing import MINUTE as M


class PathAudit(unittest.TestCase):
    def setUp(self):
        self.bars = np.tile([[100.], [100.], [100.], [100.], [1.]], (1, 4500))
        self.market = Market(0, 0, 4500*M, {"ETH": Coin(self.bars, None, {}, {})})
        self.trade = dict(symbol="ETH", direction="long", entry=10*M, price=100., stop=97.,
                          target=103., reference=100., q=1., partAt=None, partQ=0., exit=13*M,
                          exitPrice=96.95, reason="stop", net=-3.25)

    def result(self, **changes):
        from abupy_ui.crypto.trade_path_audit import audit
        r = audit(self.market, [dict(self.trade, **changes)])
        json.dumps(r, allow_nan=False)
        return r["rows"][0], r["summary"]

    def test_direction_excludes_entry_minute_and_observes_after_exit(self):
        self.bars[1:3, 10] = [150., 50.]
        self.bars[2, 12] = 97.
        self.bars[1:4, 24] = [102., 99., 101.]
        self.bars[1:4, 25] = [111., 88., 110.]
        self.bars[2:4, 69] = 99.
        row, s = self.result()
        self.assertEqual((s["m15"]["favorable"], s["m60"]["adverse"]), (1, 1))
        self.assertAlmostEqual(row["m15"]["mfePct"], 2.)
        self.assertAlmostEqual(row["m15"]["maePct"], 3.)
        self.assertEqual(row["postStop"]["entryAt"], 13*M)
        self.assertEqual(row["postStop"]["targetAt"], 25*M)

    def test_gap_minute_and_deadline_are_not_post_stop_observations(self):
        self.bars[:4, 13:1450] = 96.
        self.bars[1, 13] = self.bars[1, 1450] = 110.
        self.bars[1, 14], self.bars[4, 14] = 110., 0.
        row, s = self.result(reason="stop_gap")
        self.assertIsNone(row["postStop"]["entryAt"])
        self.assertEqual(s["stop"]["target"], 0)
        self.assertEqual(row["deadline"], 1450*M)

    def test_eth_short_uses_72_hours_but_unwind_uses_24(self):
        self.bars[1:4, 24] = [101., 98., 98.]
        self.bars[2, 1500] = 96.
        kw = dict(direction="short", stop=103., target=97.)
        row, s = self.result(**kw)
        self.assertEqual(row["deadline"], 4330*M)
        self.assertEqual((s["m15"]["favorable"], s["stop"]["target"]), (1, 1))
        self.assertEqual(self.result(source="unwind", **kw)[1]["stop"]["target"], 0)

    def test_partial_and_floor_minutes_do_not_inflate_remaining_high(self):
        self.bars[1, 12:15] = [130., 106., 150.]
        self.bars[2, 13] = 101.
        row, s = self.result(partAt=13*M, partQ=.4, exit=15*M, reason="floor", exitPrice=99.95)
        self.assertEqual(s["partial"]["backToEntry"], 1)
        self.assertEqual(row["runner"]["bestPrice"], 106.)
        self.assertAlmostEqual(s["partial"]["givebackU"], 3.6)
        self.assertAlmostEqual(row["runner"]["beyondTargetU"], 1.8)

    def test_truncated_windows_and_flat_close_are_distinct(self):
        self.market.end = 30*M
        row, s = self.result()
        self.assertEqual((s["m15"]["flat"], s["m60"]["n"], s["max"]["truncated"]), (1, 0, 1))
        self.assertIsNone(row["max"]["closePct"])
        self.assertTrue(row["postStop"]["truncated"])
        self.assertEqual(s["stop"]["complete"], 0)

    def test_no_eligible_trades(self):
        from abupy_ui.crypto.trade_path_audit import audit
        r = audit(self.market, [])
        self.assertEqual(r["rows"], [])
        self.assertIsNone(r["summary"]["max"]["medianMfePct"])

    def test_short_gap_after_cut_uses_gap_open_and_skips_gap_wick(self):
        self.bars[2, 12] = 95.
        self.bars[:4, 13] = [101., 105., 90., 100.]
        row, s = self.result(direction="short", stop=103., target=97., partAt=13*M,
                             partQ=.5, exit=13*M, reason="floor_gap", exitPrice=101.06)
        self.assertEqual(row["runner"]["backAt"], 13*M)
        self.assertAlmostEqual(s["partial"]["givebackU"], 2.)

    def test_one_minute_touching_both_levels_is_not_ordered_by_hindsight(self):
        self.bars[1:3, 12] = [105., 95.]
        _, s = self.result()
        self.assertEqual(s["max"]["sameMinute"], 1)
        self.assertEqual((s["max"]["targetFirst"], s["max"]["stopFirst"]), (0, 0))

    def test_missing_minutes_and_misaligned_entries_rejected(self):
        with self.assertRaises(ValueError):
            self.result(entry=10*M+1)
        self.bars[3, 19] = np.nan
        with self.assertRaises(ValueError):
            self.result()
