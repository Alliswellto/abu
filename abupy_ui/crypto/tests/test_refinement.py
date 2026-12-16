"""Closed-bar decisions, trigger priority and rolling account safety."""
import hashlib
import json
import unittest

from abupy_ui.crypto import contract_replay as engine, cycle, refinement, refinement_study as study
from abupy_ui.crypto.timing import FIVE, MINUTE, FIFTEEN
from abupy_ui.crypto.tests.test_contract_replay import bars, T, signal, spec, funding


class ProtectionTest(unittest.TestCase):
    # T is 2000 minutes after midnight. First aligned 15m close is at T+10m.
    def sample(self):
        rows = bars(45)
        rows[9].update(l=98, c=99)
        rows[25].update(o=100.25, h=100.5)
        return rows

    def run_case(self, rows, guard=True, side="short", settlements=(), **kwargs):
        data = {"BTC": dict(bars=rows, funding=settlements, instrument=spec())}
        m = engine._prepare(data, T, rows[-1]["end"])
        orders = {"BTC": [dict(signal(side=side), level=100, price=100, atr=1)]}
        return cycle.replay(m, orders, short_guard=guard, **kwargs)["trades"][0]

    def test_next_open_not_same_close_and_no_retroactive_protection(self):
        rows = self.sample()
        self.assertEqual((T+10*MINUTE) % FIFTEEN, 0)
        trade = self.run_case(rows)
        self.assertEqual((trade["exitReason"], trade["exitTime"], trade["exitReference"]),
                         ("guard", T+25*MINUTE, 100.25))
        self.assertEqual(trade["guardArmedAt"], T+10*MINUTE)
        self.assertGreater(trade["guardArmNet"], trade["guardThreshold"])
        self.assertLessEqual(trade["guardTriggerNet"], 0)
        self.assertLess(trade["netPnl"], 0)
        for kwargs in (dict(guard=False), dict(side="long")):
            self.assertEqual(self.run_case(rows, **kwargs)["exitReason"], "window_end")
        rows[9]["c"] = 100
        self.assertEqual(self.run_case(rows)["exitReason"], "window_end")

    def test_jump_and_funding_on_exit_open_take_priority(self):
        rows = self.sample()
        rows[25].update(o=105, h=106)
        trade = self.run_case(rows, settlements=[funding(T+25*MINUTE, .001)])
        self.assertEqual((trade["exitReason"], trade["exitReference"]), ("stop_gap", 105))
        self.assertGreater(trade["fundingCash"], 0)

    def test_fee_and_funding_change_arming(self):
        rows = self.sample()
        rows[9]["c"] = 99.2
        self.assertEqual(self.run_case(rows)["exitReason"], "guard")
        self.assertEqual(self.run_case(rows, fee_rate=.004)["exitReason"], "window_end")
        self.assertEqual(self.run_case(rows, settlements=[funding(T+MINUTE,-.01)])["exitReason"], "window_end")

    def test_limit_is_armed_after_close_and_rounded_before_slippage(self):
        rows = self.sample()
        rows[10].update(o=99, l=98.9, h=100.01, c=99)
        trade = self.run_case(rows, guard=False, profit_lock=True)
        self.assertEqual(trade["guardArmedAt"], T+10*MINUTE)
        self.assertGreater(rows[9]["h"], trade["profitStop"])
        self.assertEqual((trade["exitReason"], trade["exitTime"]), ("lock", T+11*MINUTE))
        self.assertEqual((trade["profitStop"], trade["exitReference"], trade["exitPrice"]),
                         (99.4, 99.4, 99.5))
        self.assertEqual(trade["guardTarget"], trade["guardThreshold"]/2)
        self.assertGreaterEqual(trade["netPnl"], trade["guardTarget"])
        # A payment due at the following open is settled, without moving the trigger.
        paid = self.run_case(rows, guard=False, profit_lock=True,
                             settlements=[funding(T+10*MINUTE, -.01)])
        self.assertEqual(paid["profitStop"], trade["profitStop"])
        self.assertAlmostEqual(paid["netPnl"], trade["netPnl"]+paid["fundingCash"])
        self.assertLess(paid["netPnl"], 0)

    def test_open_exit_precedes_later_intraminute_protection(self):
        rows = self.sample()
        rows[10].update(o=99, l=98.9, h=100.01, c=99)
        early = {"BTC": {"short": {T+10*MINUTE}}}
        trade = self.run_case(rows, guard=False, profit_lock=True, early_exits=early)
        self.assertEqual((trade["exitReason"],trade["exitTime"],trade["exitReference"]),
                         ("abu_exit", T+10*MINUTE, 99))
        gap = self.run_case(self.sample(), guard=False, profit_lock=True, early_exits=early)
        self.assertEqual(gap["exitReason"], "lock_gap")

    def test_profit_stop_gap_uses_open_and_hard_stop_has_priority(self):
        rows = self.sample()
        for price, reason in ((100, "lock_gap"), (105, "stop_gap")):
            rows[10].update(o=price, h=price+1)
            trade = self.run_case(rows, guard=False, profit_lock=True)
            self.assertEqual((trade["exitReason"], trade["exitTime"], trade["exitReference"]),
                             (reason, T+10*MINUTE, price))
            self.assertLess(trade["netPnl"], 0)
        with self.assertRaises(ValueError):
            self.run_case(rows, guard=True, profit_lock=True)
        self.assertEqual(self.run_case(self.sample(), guard=False, side="long", profit_lock=True)
                         ["exitReason"], "window_end")


class DirectionTest(unittest.TestCase):
    def test_momentum_uses_only_available_fifteen_minute_level(self):
        from abupy_ui.crypto.refinement import momentum_longs
        stamp = T - T % FIFTEEN
        point = dict(signal(), price=103)
        trend = [dict(time=stamp, maSlow=100, atr=1), dict(time=stamp+FIFTEEN, maSlow=20, atr=3)]
        self.assertEqual(list(momentum_longs([point], trend)), [])
        self.assertEqual(list(momentum_longs([dict(point, direction="short", price=110)], trend)), [])
        point.update(price=103.01)
        one, = momentum_longs([point], trend)
        self.assertEqual(one, next(momentum_longs([point], trend[:1])))
        self.assertIn("3.010", one["reasons"][-1])
        self.assertEqual(point["reasons"], [])

    def test_btc_only_reference_uses_both_coins_but_never_trades_eth(self):
        from abupy_ui.crypto.refinement import books
        from abupy_ui.crypto.tests.test_timing_study import five_bars
        five = {s: five_bars(600) for s in ("BTC", "ETH")}
        fast = {s: [dict(time=b["end"], maFast=100) for b in bars] for s,bars in five.items()}
        medium = {s: [dict(time=b["end"], maSlow=100, atr=1) for b in bars[2::3]] for s,bars in five.items()}
        for rows in five.values():
            rows[-2].update(c=105,h=105)
            rows[-1].update(c=106,h=106)
        runs = books(five, fast, medium, {"BTC": {}})
        self.assertFalse(runs["baseline"]["BTC"])
        self.assertTrue(runs["split"]["BTC"])
        self.assertEqual(runs["longOnly"], runs["split"])
        self.assertFalse(any(v["ETH"] for v in runs.values()))
        five["ETH"][-2]["c"] = 99
        self.assertFalse(books(five, fast, medium, {"BTC": {}})["split"]["BTC"])


class RefinementArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = json.loads((study.REPORTS/"cycle-study.json").read_bytes())
        cls.windows = cls.raw["refinement"]["windows"]

    def test_plan_windows_and_benchmark(self):
        self.assertEqual(study.PLAN, hashlib.sha256((study.REPORTS/"refinement-plan.md").read_bytes()).hexdigest())
        self.assertEqual([w["year"] for w in self.windows], list(study.PERIODS))
        self.assertEqual(study.report(self.windows, self.raw), self.raw["refinement"])
        self.assertEqual(set(study.EXTRA), {2021, study.DECEMBER})
        with self.assertRaises(ValueError):
            study.report(self.windows[:-1], self.raw)
        for w in self.windows:
            self.assertEqual(w["symbols"], ["BTC"] if w["year"] == 2021 else ["BTC", "ETH"])
            self.assertEqual(w["checks"], study.checks(w["variants"], w["stress"]))
            self.assertEqual(set(w["variants"]), set(refinement.LABELS))
            for key in ("stress", "lockStress"):
                self.assertEqual(set(w[key]), {"delay", "fee"})

    def test_continuity_requires_matching_dates_and_unchanged_fills(self):
        groups = {w["year"]: w for w in self.windows}
        full = groups[study.CONTINUOUS]
        with self.assertRaises(ValueError):
            study.verify_continuity({**groups, study.CONTINUOUS: dict(full, end=full["end"]+MINUTE)})
        variants = dict(full["variants"])
        variants["lock"] = dict(variants["lock"], fills=variants["lock"]["fills"][1:])
        with self.assertRaises(ValueError):
            study.verify_continuity({**groups, study.CONTINUOUS: dict(full, variants=variants)})

    def test_balances_and_protection_clock(self):
        for w in self.windows:
            for key, row in w["variants"].items():
                with self.subTest(year=w["year"], variant=key):
                    self.assertEqual(len(row["fills"]), row["trades"])
                    equity = 700
                    last = w["start"]
                    for t in row["fills"]:
                        self.assertIn(t["symbol"], w["symbols"])
                        self.assertTrue(last <= t["entryTime"] < t["exitTime"] <= w["end"])
                        self.assertTrue(0 <= t["entryTime"]-t["signalTime"] < FIVE)
                        last = t["exitTime"]
                        side = 1 if t["direction"] == "long" else -1
                        change = side * (t["exitPrice"]-t["entryPrice"])*t["contracts"]
                        self.assertAlmostEqual(change-t["fees"]+t["fundingCash"], t["netPnl"])
                        equity += t["netPnl"]
                        if "guardArmedAt" in t:
                            self.assertIn(key, ("split", "guard", "lock"))
                            self.assertEqual(t["direction"], "short")
                            self.assertTrue(t["entryTime"] < t["guardArmedAt"] <= t["exitTime"])
                            self.assertEqual(t["guardArmedAt"] % FIFTEEN, 0)
                            self.assertGreaterEqual(t["guardArmNet"], t["guardThreshold"])
                        if t["exitReason"] in ("lock", "lock_gap"):
                            self.assertEqual(key, "lock")
                            self.assertGreaterEqual(t["exitPrice"], t["profitStop"])
                            self.assertEqual(t["guardTarget"], t["guardThreshold"]/2)
                    self.assertAlmostEqual(equity, row["equity"])
                    self.assertAlmostEqual(equity-700, row["netPnl"])
                    self.assertAlmostEqual(row["grossPnl"]-row["fees"]-row["slippage"]
                                           +row["fundingCash"], row["netPnl"])
