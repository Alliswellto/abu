"""Research stops: independent price path, risk budget and no intrabar hindsight."""
import unittest
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import execution as ex
from abupy_ui.crypto.timing import MINUTE as M


class Stops(unittest.TestCase):
    def setUp(self):
        self.bars = np.repeat(np.array([[100.], [100.2], [99.8], [100.], [1.]]), 1440, axis=1)
        self.coin = ex.Coin(self.bars, self.bars[:4].copy(), {480: D(0), 960: D(0)},
                            dict(unit=D(1), tickSz=D(".01"), minSz=D(".001"), lotSz=D(".001")))
        self.event = dict(direction="long", level=100., time=10*M, atr=1., score=1)
        self.market = ex.Market(0, 0, 1440*M, {"ETH": self.coin})

    def run_case(self, mode="atr", risk=None, fee="base", **opts):
        policy = ex.Management(reinvest=True, stop_mode=mode, **opts)
        return ex.replay(self.market, {"ETH": [self.event]}, "floor", fee, hold=30,
                         management=policy, risk=risk, allow_shorts=True)["trades"][0]

    def test_structure_uses_last_closed_signal_candle_only(self):
        self.bars[2, 5] = 99.3
        self.bars[2, 4] = self.bars[2, 10] = 96.
        self.assertAlmostEqual(self.run_case("signal")["stop"], 98.3)
        self.event.update(direction="short")
        self.bars[1, 9] = 100.4
        self.bars[1, 10] = 104.
        self.assertAlmostEqual(self.run_case("signal")["stop"], 101.4)
        self.bars[1, 9] = 105.
        self.assertEqual(self.run_case("signal")["stop"], 103.)

    def test_early_protection_starts_next_minute_only(self):
        self.bars[1, 10] = 102.5
        self.bars[2, 11] = 98.5
        self.assertEqual(self.run_case("guard")["reason"], "timeout")
        self.bars[1, 11] = 102.
        self.bars[2, 12] = 98.
        t = self.run_case("guard")
        self.assertEqual((t["exit"], t["reason"], t["partAt"]), (13*M, "guard", None))
        self.assertAlmostEqual(t["exitPrice"], 98.95)
        self.bars[2, 11] = 97.
        self.assertEqual(self.run_case("guard")["reason"], "stop")

    def test_guard_short_gap_and_regular_half_take(self):
        self.event.update(direction="short")
        self.bars[2, 11] = 98.
        self.bars[:4, 12] = [102., 103., 101., 102.]
        self.assertEqual(self.run_case("guard")["reason"], "guard_gap")
        self.bars[2, 11] = 97.
        t = self.run_case("guard")
        self.assertEqual(t["reason"], "floor_gap")
        self.assertGreater(t["partQ"], 0)

    def test_target_follows_tighter_stop_only_when_requested(self):
        self.bars[1, 11] = 102.5
        self.assertIsNone(self.run_case(stop_atr=2)["partAt"])
        self.assertEqual(self.run_case("symmetric", stop_atr=2)["partAt"], 12*M)
        self.event.update(atr=.1)
        self.assertEqual(self.run_case("symmetric", stop_atr=2)["stop"], 99.1)

    def test_budget_includes_both_fees_but_gap_can_exceed_it(self):
        for direction in ("short", "long"):
            self.event.update(direction=direction)
            self.bars[:4, 11] = [100., 104., 96., 100.]
            for fee in ("base", "fee"):
                t = self.run_case(risk=D(".05"), fee=fee)
                self.assertTrue(-35 <= t["net"] < -34.98)
            px = 105. if direction == "short" else 95.
            self.bars[:4, 11] = px
            self.assertLess(self.run_case(risk=D(".05"))["net"], -35)

    def test_unknown_mode_rejected(self):
        with self.assertRaises(ValueError):
            ex.Management(stop_mode="invalid")

    def test_development_score_and_unavailable_data(self):
        from abupy_ui.crypto import stop_study as ss
        rows = {k: dict(net=700., dd=20.) for k in ss.DECISION}
        rows["base"]["net"] = 0.
        rows["allShock"]["dd"] = 30.
        self.assertAlmostEqual(ss.grade(rows), -.3)
        rows["base"] = {"unavailable": "missing"}
        self.assertIsNone(ss.grade(rows))
        with self.assertRaises(ValueError):
            ss.choose({202526: {}})

    def test_curve_tracks_mark_peak_and_loss_after_peak(self):
        from abupy_ui.crypto import stop_study as ss
        self.bars[2, 13] = 96.
        self.coin.marks[3, 11] = 102.
        r = ss.simulate(self.market, {"ETH": [self.event]}, "base", "cap5")
        self.assertAlmostEqual(r["drawdown"]["pct"], r["dd"])
        self.assertEqual(r["drawdown"]["peakTime"], 12*M)
        self.assertEqual(r["drawdown"]["troughTime"], 14*M)
        self.assertGreater(r["drawdown"]["loss"], -r["net"])
        self.assertLessEqual(r["trades"][0]["riskPct"], 5)
        self.assertEqual(r["trades"][0]["reference"], 100.)
        self.assertEqual(r["trades"][0]["target"], 103.)

    def test_no_positions(self):
        from abupy_ui.crypto import stop_study as ss
        r = ss.simulate(self.market, {"ETH": []}, "base", "original")
        self.assertEqual((r["dd"], r["net"], r["drawdown"]["loss"]), (0, 0, 0))
        self.assertIsNone(r["worstPct"])

    def test_conditional_size_uses_previous_settled_result_only(self):
        events = [dict(self.event, time=i*M) for i in (10, 100, 190)]
        self.bars[2, 11] = 96.
        self.bars[1, 101] = 103.
        self.bars[2, 102] = 99.
        self.bars[2, 191] = 96.
        rows = ex.replay(self.market, {"ETH": events}, "floor", "base", hold=20,
                         cooldown=0, management=ex.Management(reinvest=True),
                         after_loss_risk=D(".03"))["trades"]
        self.assertEqual(len(rows), 3)
        self.assertLess(rows[0]["net"], 0)
        self.assertGreater(rows[1]["net"], 0)
        self.assertLess(rows[1]["q"], .5*rows[0]["q"])
        self.assertGreater(rows[2]["q"], 2*rows[1]["q"])
        with self.assertRaises(ValueError):
            ex.replay(self.market, {}, "floor", "base", after_loss_risk=D("-.1"))

    def test_guard_confirmation_ignores_wicks_and_uses_closed_bars(self):
        self.bars[1, 11:15] = 102.3
        self.bars[3, 12] = 102.1
        self.bars[2, 15] = 98.
        self.assertEqual(self.run_case("close5")["reason"], "timeout")
        self.bars[3, 14] = 102.1
        self.bars[2, 14] = 98.
        self.assertEqual(self.run_case("close5")["exit"], 16*M)
        self.assertEqual(self.run_case("close15")["exit"], 16*M)
        self.bars[3, 14] = 100.
        self.bars[1, 19] = self.bars[3, 19] = 102.1
        self.bars[2, 20] = 98.
        self.assertEqual(self.run_case("close5")["exit"], 21*M)
        self.assertEqual(self.run_case("close15")["reason"], "timeout")

    def test_export_preserves_budget_fills_and_full_monthly_curve(self):
        import csv
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from abupy_ui.crypto import stop_study as ss
        self.bars[2, 13] = 96.
        r = ss.simulate(self.market, {"ETH": [self.event]}, "base", "cap5")
        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            ss.export({"cap5": {"base": r}}, out)
            self.assertNotIn("__REVIEW__", (out/"stops.html").read_text())
            with (out/"stop-trades.csv").open(encoding="utf-8-sig") as f:
                row, = csv.DictReader(f)
            self.assertEqual(float(row["入场参考价"]), 100.)
            self.assertAlmostEqual(float(row["初始止损"]), 97.)
            self.assertAlmostEqual(float(row["预算占比 %"]), 5.)
            self.assertAlmostEqual(float(row["净额 U"]), r["net"])
