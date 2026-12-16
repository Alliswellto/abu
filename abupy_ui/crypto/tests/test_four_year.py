"""A 700 USDT wallet spans all years and uses each funding event exactly once."""
from decimal import Decimal as D
from unittest import TestCase
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from abupy_ui.crypto import execution as ex, four_year_study as study
from abupy_ui.crypto.monthly import DAY


class FourYearTests(TestCase):
    def block(self, origin, rate, price=100):
        rows = np.repeat(np.array([[price], [price+1], [price-1], [price], [1.]]), 1440, axis=1)
        coin = ex.Coin(rows, rows[:4], {i: D(rate) for i in (0, 480, 960)},
                       dict(tickSz=D(".01"), lotSz=D(".001"), minSz=D(".001"), unit=D(1)))
        return ex.Market(origin, origin, origin+DAY, {"BTC": coin})

    def test_origin_trim_and_funding_boundaries(self):
        m = study.join([self.block(0, 1), self.block(DAY, 2), self.block(2*DAY, 3, 101)], DAY)
        c = m.coins["BTC"]
        self.assertEqual((m.origin, m.end, c.marks.shape[1]), (DAY, 3*DAY, 2880))
        self.assertEqual((c.funding[0], c.funding[1440]), (D(2), D(3)))
        self.assertEqual((c.bars[0, 1439], c.bars[0, 1440]), (100, 101))

    def test_gaps_and_overlaps_and_changed_specs_fail(self):
        for t in (0, DAY*2):
            with self.assertRaises(ValueError):
                study.join([self.block(0, 1), self.block(t, 2)], 0)
        second = self.block(DAY, 1)
        second.coins["BTC"].spec["lotSz"] = D(".01")
        with self.assertRaises(ValueError):
            study.join([self.block(0, 1), second], 0)

    def test_threshold_is_first_settled_balance_even_if_later_lost(self):
        rows = [dict(exit=i, balance=p) for i, p in enumerate([2099, 2100, 3001, 1900, 3500], 1)]
        self.assertEqual(study.first(rows, 2100), 2)
        self.assertEqual(study.first(rows, 3000), 3)
        self.assertIsNone(study.first(rows, 4000))

    def test_cross_year_trade_is_not_forced_out_at_boundary(self):
        m = study.join([self.block(0, 0), self.block(DAY, '.05')], 0)
        order = dict(direction="long", level=100., time=DAY-5*60000, atr=1., score=1, source='breakout')
        res = ex.replay(m, {"BTC": [order]}, "floor", "base", hold=12)
        t = res["trades"][0]
        self.assertEqual(t["exit"], DAY+7*60000)
        self.assertAlmostEqual(t["funded"], -.05*t["q"])

    def test_exports_ledger_without_removing_original_trades(self):
        from unittest.mock import patch
        group = dict(trades=[], months=[])
        data = dict(periods={"dev": "2021–24"}, results={"dev": {"base": {"base": group}}})
        with TemporaryDirectory() as folder, patch.object(study.tactics, "export") as render:
            out = Path(folder)
            (out/"tactics.json").write_text("{}", encoding="utf8")
            study.export(data, out)
            self.assertTrue((out/"four-year-trades.csv").is_file())
            self.assertIn("trades", group)
            smaller = render.call_args.args[0]["four"]["results"]["dev"]["base"]["base"]
            self.assertNotIn("trades", smaller)
