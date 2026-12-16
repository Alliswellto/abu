"""Natural months include floating P&L and inactive days in a single wallet."""
import unittest
from datetime import datetime, timezone
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import execution as ex, monthly
from abupy_ui.crypto.timing import MINUTE as M


def stamp(month, day):
    return int(datetime(2024, month, day, tzinfo=timezone.utc).timestamp()*1000)


class MonthlyTests(unittest.TestCase):
    def setUp(self):
        self.origin = stamp(1, 31)
        self.raw = np.repeat(np.array([[100.], [100.2], [99.8], [100.], [1.]]), 2880, axis=1)
        self.marks = self.raw[:4].copy()
        self.coin = ex.Coin(self.raw, self.marks, {1440: D(".01")},
                            dict(unit=D(1), tickSz=D(".01"), minSz=D(".001"), lotSz=D(".001")))
        self.market = ex.Market(self.origin, self.origin, stamp(2, 2), {"ETH": self.coin})

    def simulate(self, side='long'):
        entry = dict(time=stamp(2, 1)-10*M, level=100., price=100., direction=side, atr=1., score=2)
        a = monthly.Tracker(self.market)
        r = ex.replay(self.market, {"ETH": [entry]}, "floor", "base", hold=20,
                      allow_shorts=True, trace=a.observe)
        return r["trades"][0], a.finish(r)

    def test_month_end_with_partial_and_next_month_settlement(self):
        self.raw[:4, 1432:1442] = np.array([[102., 103., 101., 102.]]).T
        self.marks[3, 1439] = 101.
        t, result = self.simulate()
        jan, feb = result["months"]
        expected = ((t["partPrice"]-t["price"])*t["partQ"] + (101-t["price"])*(t["q"]-t["partQ"])
                    - .001*(t["price"]*t["q"]+t["partPrice"]*t["partQ"]))
        self.assertAlmostEqual(t["funded"], -.01*(t["q"]-t["partQ"]))
        self.assertAlmostEqual(jan["net"], expected)
        self.assertAlmostEqual(jan["close"], feb["open"])
        self.assertAlmostEqual(feb["net"], t["net"]-expected)
        self.assertAlmostEqual(feb["pct"], 100*feb["net"]/feb["open"])
        self.assertEqual((jan["entries"], feb["entries"]), (1, 0))
        self.assertEqual((jan["minutes"], feb["minutes"]), (10, 2))
        self.assertFalse(jan["complete"] or feb["complete"])

    def test_empty_leap_month_counts_in_stats(self):
        m = ex.Market(self.origin, self.origin, stamp(3, 1), {})
        r = monthly.Tracker(m).finish(ex.replay(m, {}, "floor", "base"))
        jan, feb = r["months"]
        self.assertTrue(feb["complete"])
        self.assertEqual((feb["days"], feb["dd"], feb["net"]), (29, 0, 0))
        self.assertEqual((r["longestNoEntryDays"], r["flatMonths"]), (30, 1))
        self.assertIsNone(r["nearest"])

    def test_gap_at_month_open_booked_after_previous_close(self):
        self.raw[:4, 1440] = [96, 97, 95, 96]
        t, r = self.simulate()
        self.assertEqual(t["reason"], "stop_gap")
        jan, feb = r["months"]
        self.assertAlmostEqual(jan["net"], (100-t["price"])*t["q"]-t["q"]*t["price"]*.001)
        self.assertAlmostEqual(feb["net"], t["net"]-jan["net"])
        self.assertEqual(feb["minutes"], 0)

    def test_worst_mark_and_drawdown_for_short(self):
        self.marks[1, 1438] = 107.
        self.marks[3, 1438] = 106.
        t, r = self.simulate('short')
        self.assertAlmostEqual(r["nearest"]["mark"], 107.)
        self.assertAlmostEqual(r["nearest"]["liq"], t["price"]*1.1/1.004)
        self.assertAlmostEqual(r["months"][0]["dd"], t["dd"])

    def test_crossing_threshold_still_counts_forced_exit(self):
        self.marks[2, 1438] = 89
        t, r = self.simulate()
        self.assertEqual(t["reason"], "liquidation")
        self.assertEqual(r["months"][0]["liquidations"], 1)
        self.assertLessEqual(r["nearest"]["gapPct"], 0)

    def test_monthly_export_preserves_execution_and_retains_zero_entry_months(self):
        from abupy_ui.crypto import returns_study as study
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import csv
        orders = {"ETH": [dict(time=stamp(2, 1)-10*M, level=100., price=100., direction="long",
                               atr=1., score=2)]}
        rules = {("ETH", "long"): "base"}
        self.coin.funding.update({1920: D(0), 2400: D(0)})
        original = study.simulate(self.market, orders, "base", rules)
        tracked = study.simulate(self.market, orders, "base", rules, monthly_report=True)
        stats = tracked.pop("monthly")
        self.assertEqual(original, tracked)
        with TemporaryDirectory() as tmp:
            monthly.export({"base": {"fixed": stats, "reinvest": stats}}, Path(tmp))
            with (Path(tmp)/"monthly.csv").open(encoding="utf-8-sig") as f:
                months = list(csv.DictReader(f))
                self.assertEqual(len(months), 4)
                self.assertEqual([m["触价数"] for m in months], ["1", "0", "1", "0"])
            with (Path(tmp)/"monthly-trades.csv").open(encoding="utf-8-sig") as f:
                positions = list(csv.DictReader(f))
                self.assertEqual(len(positions), 2)
                self.assertAlmostEqual(float(positions[0]["净额 U"]), original["net"])
                self.assertAlmostEqual(float(positions[0]["开仓前权益 U"]), 700)
            html = (Path(tmp)/"monthly.html").read_text()
            self.assertNotIn("__MONTHLY__", html)
            self.assertIn("2024-02", html)

    def test_position_returns_include_costs_once_and_split_monthly_marks(self):
        self.raw[:4, 1432:1442] = np.array([[102., 103., 101., 102.]]).T
        self.marks[3, 1439] = 101.
        t, result = self.simulate()
        jan, feb = result["months"]
        p, carry = jan["positions"][0], feb["positions"][0]
        self.assertAlmostEqual(p["equity"], 700)
        self.assertAlmostEqual(p["margin"], t["q"]*t["price"]/10)
        self.assertAlmostEqual(p["marginPct"], 100*p["margin"]/700)
        self.assertAlmostEqual(p["roe"], 100*t["net"]/p["margin"])
        self.assertAlmostEqual(p["accountPct"], 100*t["net"]/700)
        self.assertAlmostEqual(p["gross"]-p["fees"]-p["slip"]+p["funded"], t["net"])
        self.assertAlmostEqual(p["monthNet"], jan["net"])
        self.assertAlmostEqual(carry["monthNet"], feb["net"])
        self.assertAlmostEqual(p["monthNet"]+carry["monthNet"], t["net"])
        self.assertEqual(result["partialCount"], 1)
        self.assertAlmostEqual(result["avgMarginPct"], p["marginPct"])
        self.assertAlmostEqual(result["avgAccountPct"], p["accountPct"])

    def test_count_only_in_window_signals_and_distinguish_blocked_hits(self):
        from abupy_ui.crypto import returns_study as study
        def event(i, level=100.):
            return dict(time=self.origin+i*M, level=level, price=100., direction="long", atr=1., score=1)
        orders = {"ETH": [event(-5), event(5), event(10), event(20), event(30, 105.), event(2880)]}
        self.raw[:4, 16] = [100., 100., 96., 97.]
        rules = {("ETH", "long"): "base"}
        r = study.simulate(self.market, orders, "base", rules, "reinvest", monthly_report=True)
        stats = r["monthly"]
        self.assertEqual(stats["entries"], 1)
        self.assertEqual(stats["entryFlow"], dict(signals=4, hits=3, hitDays=1, busy=1,
                                                  cooldown=1, unfilled=0, filled=1))
        self.assertEqual(stats["months"][0]["entryFlow"], stats["entryFlow"])
        self.assertEqual(stats["months"][1]["entryFlow"]["hits"], 0)
        self.assertEqual(stats["months"][1]["positions"], [])
        self.assertAlmostEqual(stats["avgMarginPct"], 25, places=2)
        self.assertEqual(stats["entriesPerDay"], .5)

    def test_delayed_last_minute_hit_is_unfilled(self):
        from abupy_ui.crypto import returns_study as study
        event = dict(time=stamp(2, 2)-5*M, level=101., price=100., direction="long", atr=1., score=1)
        self.raw[1, -1] = 101.
        stats = study.simulate(self.market, {"ETH": [event]}, "nextOpen", {("ETH", "long"): "base"},
                               "reinvest", monthly_report=True)["monthly"]
        self.assertEqual(stats["entryFlow"]["unfilled"], 1)
        self.assertEqual(stats["entryFlow"]["filled"], 0)
        self.assertIsNone(stats["avgMarginPct"])
        self.assertEqual(stats["entriesPerDay"], 0)

    def test_touch_and_delayed_fill_can_be_in_different_months(self):
        from abupy_ui.crypto import returns_study as study
        e = dict(time=stamp(2, 1)-5*M, level=101., price=100., direction="long", atr=1., score=1)
        self.raw[1, 1439] = 101.
        self.coin.funding.update({1920: D(0), 2400: D(0)})
        stats = study.simulate(self.market, {"ETH": [e]}, "nextOpen", {("ETH", "long"): "base"},
                               "reinvest", monthly_report=True)["monthly"]
        jan, feb = stats["months"]
        self.assertEqual((jan["entryFlow"]["filled"], feb["entryFlow"]["filled"]), (1, 0))
        self.assertEqual((jan["entries"], feb["entries"]), (0, 1))
        self.assertEqual(jan["positions"], [])
        self.assertAlmostEqual(feb["positions"][0]["monthNet"], feb["net"])
