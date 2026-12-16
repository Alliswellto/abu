"""Adversarial synthetic candles and blind annual selection for the fourth round."""
import unittest

from abupy_ui.crypto import rotation
from abupy_ui.crypto.timing import FIVE, FIFTEEN


class EntryTests(unittest.TestCase):
    def setUp(self):
        # Latest decision at index 599. Reference 598. Prior hour ends at 586.
        self.rows = [dict(t=i*FIVE, end=(i+1)*FIVE, c=100., h=101., l=99., v=10., closed=True)
                     for i in range(600)]
        for r in self.rows[587:599]:
            r.update(c=103, h=104, v=20.)
        self.rows[599].update(c=105, h=106, v=0)
        self.fast = [dict(time=b["end"], maFast=104.) for b in self.rows]
        self.medium = [dict(time=b["end"], maSlow=100., atr=.25) for b in self.rows[2::3]]

    def entries(self, delay=FIVE):
        result = rotation.longs(self.rows, self.fast, self.medium, delay=delay)
        return {k for k,v in result.items() if v}

    def test_non_overlapping_volume_excludes_signal_candle(self):
        self.assertEqual(self.entries(), {"fast","pulse","quiet","volume"})
        self.rows[586]["v"] += 1
        self.rows[-1]["v"] = 1e6
        self.assertEqual(self.entries(), {"fast","pulse"})
        self.rows[586]["v"] -= 1
        self.rows[598]["v"] -= 1
        self.assertEqual(self.entries(), {"fast","pulse"})

    def test_only_fully_completed_atr_at_both_endpoints(self):
        self.medium[195]["atr"] = 2  # first 15m close after the hour's start
        self.assertEqual(self.entries(), {"fast","pulse","quiet","volume"})
        self.medium[194]["atr"] = .30
        self.assertEqual(self.entries(), {"fast","pulse","volume"})
        self.medium[194]["atr"] = .45
        self.assertEqual(self.entries(), {"fast","volume"})
        self.medium[-1]["maSlow"] = 105 - 3*self.medium[-1]["atr"]
        self.assertFalse(self.entries())

    def test_delay_preserves_decision_time_and_validates_input(self):
        self.assertEqual(self.entries(FIFTEEN), {"fast","pulse"})
        point, = rotation.longs(self.rows, self.fast, self.medium, delay=FIFTEEN)["pulse"]
        self.assertEqual((point["time"],point["level"]), (600*FIVE,106))
        self.assertTrue(point["reasons"])
        with self.assertRaises(ValueError):
            self.entries(0)
        self.rows[-1]["closed"] = False
        with self.assertRaises(ValueError):
            self.entries()

    def test_twelve_hour_only_move_requires_confirming_volume(self):
        self.rows[586]["c"] = 103
        self.rows[454]["c"] = 96
        self.assertEqual(self.entries(), {"volume","quiet"})


class SelectionTests(unittest.TestCase):
    def window(self, year):
        rows = {key: dict(withoutBest=12, byDirection={"long":dict(trades=10)}) for key in rotation.LABELS}
        stresses = {key:{k:dict(netPnl=14) for k in ("fee","delay","reverse")} for key in rows}
        return dict(year=year, variants=rows, stresses=stresses)

    def test_future_year_cannot_vote_and_minimum_is_per_year(self):
        windows = {y:self.window(y) for y in range(2021,2027)}
        windows[2022]["stresses"]["fast"]["delay"]["netPnl"] = -3
        windows[2023]["stresses"]["fast"]["reverse"]["netPnl"] = 0
        windows[2025]["variants"]["pulse"]["withoutBest"] = -999
        result = rotation.select(2025, windows)
        self.assertEqual(result["years"], [2022,2023,2024])
        self.assertEqual(result["scores"]["fast"], 3)
        self.assertEqual(result["selected"], "pulse")
        self.assertEqual(result, rotation.select(2025, {k:v for k,v in windows.items() if k<2025}))
        self.assertEqual(rotation.select(2026, windows)["selected"],"quiet")
        del windows[2024]
        with self.assertRaises(ValueError):
            rotation.select(2025, windows)

    def test_no_winner_with_too_few_longs(self):
        windows = {y:self.window(y) for y in range(2022,2025)}
        for r in windows[2022]["variants"].values():
            r["byDirection"]["long"]["trades"] = 9
        with self.assertRaises(ValueError):
            rotation.select(2025, windows)
        windows[2022]["variants"]["baseline"]["byDirection"]["long"]["trades"] = 10
        self.assertEqual(rotation.select(2025, windows)["selected"],"baseline")


class StudyTests(unittest.TestCase):
    def test_profit_and_sample_checks_stay_separate(self):
        from abupy_ui.crypto import rotation_study as study
        side = {"trades":12,"wins":12,"lower95":81.6,"winRate":100,"netPnl":4}
        row = dict(maxDrawdownPct=3, netPnl=8, withoutBest=3, byDirection={"long":side, "short":side})
        runs = {k:dict(netPnl=1) for k in rotation.SHOCKS}
        self.assertTrue(study.checks(row, runs, 2)["profit"])
        self.assertFalse(study.checks(row, runs, 2)["directions"])
        self.assertFalse(study.checks(row, runs, 9)["profit"])
        self.assertFalse(study.checks(dict(row, withoutBest=0), runs, 2)["profit"])
        self.assertFalse(study.checks(dict(row, maxDrawdownPct=16), runs, 2)["profit"])
        for stress in rotation.SHOCKS:
            self.assertFalse(study.checks(row, dict(runs, **{stress:dict(netPnl=-.01)}), 2)["profit"])

    def test_old_candidate_must_reproduce_costs_and_fills(self):
        from abupy_ui.crypto import rotation_study as study
        metrics = dict(netPnl=1, maxDrawdownPct=4, trades=1, fees=.1, slippage=.05,
                       fundingCash=-.01, fills=[dict(netPnl=1)])
        context = dict(start=0,end=300000,coverage={})
        old = dict(context, variants={"lock":metrics}, lockStress={"fee":{}, "delay":{}})
        new = dict(context, variants={"baseline":metrics},stresses={"baseline":dict(old["lockStress"],reverse={})})
        study.verify(new, old)
        with self.assertRaises(ValueError):
            study.verify(dict(new,coverage={"ETH":{}}), old)
        with self.assertRaises(ValueError):
            study.verify(dict(new,variants={"baseline":dict(metrics,fills=[])}), old)


class ConfirmationTests(unittest.TestCase):
    setUp = EntryTests.setUp

    def test_before_hour_vs_preceding_day_uses_only_complete_bars(self):
        from abupy_ui.crypto.confirmation_study import relative
        self.assertEqual(self.medium[194]["time"], 585*FIVE)
        self.medium[194]["atr"] = .35
        self.medium[195]["atr"] = 100
        current, prior = relative(self.rows, self.medium, 600*FIVE, FIVE)
        self.assertAlmostEqual(current, .0035)
        self.assertAlmostEqual(prior, .0025)
        self.medium[97]["atr"] = 100  # too old to enter the 96-bar window
        self.assertEqual(relative(self.rows, self.medium, 600*FIVE, FIVE), (current,prior))
        self.medium[98]["atr"] = .75
        self.assertGreater(relative(self.rows, self.medium, 600*FIVE, FIVE)[1], prior)
        self.medium[98]["time"] += FIVE
        with self.assertRaises(ValueError):
            relative(self.rows, self.medium, 600*FIVE, FIVE)

    def test_partition_and_shorts_preserved(self):
        from abupy_ui.crypto.confirmation_study import partition
        point = dict(time=600*FIVE,direction="long",reasons=["test"])
        short = dict(time=601*FIVE,direction="short",reasons=["short"])
        extra = dict(time=602*FIVE,direction="long",reasons=[])
        original = dict(pulse={"BTC":[point,short,extra]},volume={"BTC":[point,short]},baseline={"BTC":[]})
        for atr,yes,no in ((.35,"rising","cool"),(.20,"cool","rising")):
            self.medium[194]["atr"] = atr
            groups = partition(original,{"BTC":self.rows},{"BTC":self.medium},FIVE)
            self.assertEqual(groups[no]["BTC"],[short])
            for key in ("agree",yes):
                self.assertEqual([e["time"] for e in groups[key]["BTC"]],[point["time"],short["time"]])
                self.assertGreater(len(groups[key]["BTC"][0]["reasons"]),1)
            self.assertEqual(point["reasons"],["test"])


class ContinuousTests(unittest.TestCase):
    def test_continuity_does_not_accept_different_fills(self):
        from abupy_ui.crypto import confirmation_study as study
        def group(start, end, pnl):
            return dict(start=start, end=end, variants={
                k:dict(fills=[dict(exitTime=2,netPnl=pnl),dict(exitTime=end,netPnl=1)]) for k in study.LABELS})
        old, now = group(0,5,33), group(7,12,17)
        study.check_span(group(0,12,33), old, now)
        with self.assertRaises(ValueError):
            study.check_span(group(0,12,34), old, now)
        with self.assertRaises(ValueError):
            study.check_span(group(1,12,33), old, now)

    def test_cross_year_reconciliation(self):
        from abupy_ui.crypto import confirmation_study as study
        import json
        archive = json.loads((study.REPORTS/"cycle-study.json").read_bytes())
        rebased = archive["confirmation"]
        self.assertEqual(study.report(rebased["windows"], archive), rebased)
        sample = rebased["windows"][-1]
        self.assertEqual(sample["year"], study.SPAN)
        for key, row in sample["variants"].items():
            self.assertEqual(len(sample["quarters"][key]), 8)
            self.assertAlmostEqual(sum(sample["quarters"][key]), row["netPnl"])


class PublishedResearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import json
        from abupy_ui.crypto.rotation_study import REPORTS
        cls.archive = json.loads((REPORTS/"cycle-study.json").read_bytes())

    def test_selector_and_hashes(self):
        import hashlib
        from abupy_ui.crypto import confirmation_study as cs, rotation_study as rs
        for name, study in (("rotation", rs), ("confirmation", cs)):
            sha = hashlib.sha256((rs.REPORTS/(name+"-plan.md")).read_bytes()).hexdigest()
            self.assertEqual(study.PLAN, sha)
            self.assertEqual(self.archive[name]["planHash"], sha)
        info = self.archive["rotation"]
        history = {w["year"]:w for w in info["windows"]}
        self.assertEqual(len(history), len(rs.PERIODS))
        self.assertEqual(rs.report([history[k] for k in rs.PERIODS], self.archive), info)
        for w in history.values():
            if w["selection"]:
                self.assertTrue(all(history[k]["end"] <= w["start"] for k in w["selection"]["years"]))
                self.assertEqual(w["primary"],w["selection"]["selected"])
            else:
                self.assertNotIn(w["year"],rs.ROLLING)
        self.assertNotIn("confirmation", rs.read_previous())

    def test_independent_accounts_reconcile(self):
        from abupy_ui.crypto.cycle import COOLDOWN
        for name in ("rotation","confirmation"):
            for w in self.archive[name]["windows"]:
                for key, v in w["variants"].items():
                    with self.subTest(study=name, year=w["year"], key=key):
                        self.assertEqual(v["trades"], len(v["fills"]))
                        self.assertEqual(v["trades"], sum(d["trades"] for d in v["byDirection"].values()))
                        if w["year"] in (2020,2021):
                            self.assertFalse(v["byDirection"]["short"]["trades"])
                        equity = 700
                        last = w["start"]
                        ready = dict.fromkeys(w["symbols"],last)
                        for trade in v["fills"]:
                            sign = 1 if trade["direction"] == "long" else -1
                            t = trade["entryTime"]
                            self.assertTrue(0 <= t - trade["signalTime"] < FIVE)
                            self.assertTrue(max(last,ready[trade["symbol"]]) <= t < trade["exitTime"] <= w["end"])
                            self.assertLessEqual(trade["plannedRisk"], equity*.0075 + 1e-8)
                            self.assertLessEqual(trade["entryPrice"]*trade["contracts"], equity)
                            net = (trade["exitPrice"]-trade["entryPrice"])*trade["contracts"]*sign
                            net += trade["fundingCash"]-trade["fees"]
                            self.assertAlmostEqual(net,trade["netPnl"])
                            equity += net
                            last = trade["exitTime"]
                            ready[trade["symbol"]] = last + COOLDOWN
                        self.assertAlmostEqual(equity,v["equity"])
                        self.assertAlmostEqual(equity-700,v["netPnl"])
                        self.assertAlmostEqual(equity-700,v["grossPnl"]-v["slippage"]-v["fees"]+v["fundingCash"])
                        best = max([0]+[t["netPnl"] for t in v["fills"]])
                        self.assertAlmostEqual(v["withoutBest"], equity-700-best)
