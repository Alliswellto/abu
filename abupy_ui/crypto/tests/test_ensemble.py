"""Joint trading decisions must precede fills and use completed training windows."""
import unittest
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import ensemble_study as es, execution as ex
from abupy_ui.crypto.timing import MINUTE as M


class EnsembleTests(unittest.TestCase):
    def setUp(self):
        self.event = dict(direction="long", level=100., price=100., time=10*M,
                          atr=1., score=2, source="core",
                          detail=dict(edge=[-.4, .5], guard=[.2, .4], extend=[.1, .6], space=.5))

    def test_decisions_require_consensus_and_respond_to_space(self):
        decision = es.decide("BTC", self.event, "GXRE")
        self.assertEqual((decision["action"], decision["risk"]), ("guard", D(".03")))
        self.event["detail"].update(space=None, guard=[.8, -.1])
        d = es.decide("BTC", self.event, "GXRE")
        self.assertEqual((d["action"], d["risk"]), ("extend", None))
        self.event["direction"] = "short"
        self.assertEqual(es.decide("ETH", self.event, "GXRE")["action"], "normal")
        self.assertEqual(es.decide("BTC", self.event, "base")["action"], "normal")

    def test_no_extra_order_without_both_estimators_and_extra_component(self):
        self.event["source"] = "early"
        self.assertIsNone(es.decide("ETH", self.event, "GXRE"))
        self.event["detail"]["edge"] = [4., .01]
        self.assertIsNone(es.decide("ETH", self.event, "GXR"))
        self.assertEqual(es.decide("ETH", self.event, "E")["risk"], D(".03"))

    def test_scoring_cannot_see_recent_window_or_accept_missing_annual_cases(self):
        def result(net):
            return {k: dict(net=net, dd=15., positive=5) for k in es.CASES}
        history = {year: {"base": result(50), "R": result(75)} for year in es.VALIDATE}
        self.assertEqual(es.rank(history)[0]["name"], "R")
        del history[2022]["R"]["allShock"]
        self.assertEqual(es.rank(history)[0]["name"], "base")
        history[2022]["R"]["allShock"] = dict(unavailable="missing")
        self.assertEqual(es.rank(history)[0]["name"], "base")
        with self.assertRaises(ValueError):
            es.rank(dict(history, **{"202526": {}}))

    def test_training_and_prediction_cutoffs(self):
        with self.assertRaises(ValueError):
            es.estimates((50, None, None), [[1.]], 49)
        raw = np.repeat(np.array([[100.], [100.2], [99.8], [100.], [1.]]), 1440, axis=1)
        m = ex.Market(0, 0, 1440*M, {"ETH": ex.Coin(raw, raw[:4], {}, {})})
        self.assertEqual(es.samples(m, {"ETH": [self.event]})["rows"], [])

    def test_linked_defense_and_trend_are_mutually_exclusive(self):
        self.event["detail"].update(peer=2., edge=[-.2, -.4], extend=[.9, .8])
        d = es.decide("BTC", self.event, "linked")
        self.assertEqual((d["action"], d["risk"]), ("guard", D(".03")))
        self.assertEqual(es.decide("BTC", self.event, "noG")["action"], "normal")
        self.assertIsNone(es.decide("BTC", self.event, "noR")["risk"])
        self.event["detail"].update(space=2.)
        d = es.decide("BTC", self.event, "linked")
        self.assertEqual((d["action"], d["risk"]), ("extend", None))
        self.event["detail"].update(peer=-1.)
        self.assertEqual(es.decide("BTC", self.event, "linked")["action"], "normal")

    def test_volume_is_calculated_from_only_previous_candles(self):
        y = es.previous(np.arange(6.), 2)
        self.assertTrue(np.all(np.isnan(y[:2])))
        np.testing.assert_equal(y[2:], [1., 3., 5., 7.])

    def test_training_excludes_future_results_and_separates_effects(self):
        raw = np.repeat(np.array([[100.], [100.2], [99.8], [100.], [1.]]), 5000, axis=1)
        marks = raw[:4].copy()
        funding = {i: D(0) for i in range(480, 5000, 480)}
        coin = ex.Coin(raw, marks, funding, dict(unit=D(1), tickSz=D(".01"), minSz=D(".001"), lotSz=D(".001")))
        market = ex.Market(0, 0, 5000*M, {"ETH": coin})
        raw[1, 11] = 102.1
        raw[2, 12] = 96.5
        event = dict(self.event, features=[.15])
        later = dict(event, time=20*M)
        beyond = dict(event, time=1000*M)
        batch = es.samples(market, {"ETH": [event, later, beyond]})
        self.assertEqual(len(batch["rows"]), 1)
        net, guard, extend = batch["rows"][0][2]
        self.assertLess(net, 0)
        self.assertGreater(guard, 0)
        self.assertEqual(extend, 0)

    def test_order_specific_management_does_not_change_earlier_order(self):
        raw = np.repeat(np.array([[100.], [100.2], [99.8], [100.], [1.]]), 4320, axis=1)
        coin = ex.Coin(raw, raw[:4].copy(), {i: D(0) for i in range(480,4320,480)},
                       dict(unit=D(1), tickSz=D(".01"), minSz=D(".001"), lotSz=D(".001")))
        market = ex.Market(0, 0, 4320*M, {"ETH": coin})
        raw[1, 11] = 102.
        raw[2, 12] = 98.
        result = es.simulate(market, {"ETH": [self.event]}, "base", "GR")
        t, = result["trades"]
        self.assertEqual((t["action"], t["reason"], t["capPct"]), ("guard", "guard", 3))
        self.assertLessEqual(t["riskPct"], 3)
        self.assertNotIn("decision", self.event)
        self.assertNotIn("why", self.event["detail"])

    def test_select_and_export_keep_exploratory_results_out_of_rank(self):
        def result(net):
            return {k: dict(net=net, dd=15., positive=5) for k in es.CASES}
        history = {year: {"base": result(50), "R": result(75), "linked": result(200)} for year in es.VALIDATE}
        self.assertEqual(es.selection(history)["selected"], "R")

    def test_signal_inputs_ignore_future_prices_and_unfinished_fifteen_minutes(self):
        # At 3010 minutes, two 5m bars of the next 15m candle have elapsed.
        end = 3010
        raw = np.repeat(np.array([[100.], [100.2], [99.8], [100.], [1.]]), 3300, axis=1)
        market = ex.Market(0, 0, 3300*M, {"BTC": ex.Coin(raw, raw[:4], {}, {})})
        event = dict(self.event, time=end*M)
        bars = np.repeat(np.array([[101.], [99.], [100.], [1.], [100.], [200.]]), 660, axis=1)
        fast, slow = np.ones((5, 660)), np.ones((5, 220))
        def compute():
            return es.describe(market, "BTC", event, bars, fast, slow, 5)
        initial = compute()
        raw[:, end:] = np.nan
        bars[:, end//5:] = np.nan
        fast[:, end//5:] = np.nan
        slow[:, end//15:] = np.nan
        self.assertEqual(compute(), initial)

    def test_counterfactual_restores_just_one_order_and_keeps_the_original_predictions(self):
        raw = np.repeat(np.array([[100.], [100.2], [99.8], [100.], [1.]]), 4320, axis=1)
        coin = ex.Coin(raw, raw[:4].copy(), {i: D(0) for i in range(480, 4320, 480)},
                       dict(unit=D(1), tickSz=D(".01"), minSz=D(".001"), lotSz=D(".001")))
        market = ex.Market(0, 0, 4320*M, {"ETH": coin})
        raw[2, [12, 112]] = 96.
        book = {"ETH": [self.event, dict(self.event, time=100*M)]}
        result = es.simulate(market, book, "base", "R")
        original = es.simulate(market, book, "base", "base")
        es.attribute(market, book, "base", "R", result)
        a, b = result["trades"]
        self.assertTrue(all(original["net"] < t["without"] < result["net"] for t in (a, b)))
        self.assertEqual(self.event["detail"], {k: v for k, v in a["detail"].items() if k != "why"})
        self.assertNotIn("without", original["trades"][0])
        self.assertAlmostEqual(result["withoutBestTwo"], original["net"])
        self.assertTrue(all(t["bestTwo"] for t in (a, b)))

    def test_output_keeps_failed_scenarios_and_escapes_script_end(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import csv
        output = dict(selected="base", labels=es.LABELS, ranking=[dict(name="base", score=0.)],
                      results={"base": {"base": dict(unavailable="</script>价格缺失")}})
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            es.export(output, root)
            html = (root/"ensemble.html").read_text(encoding="utf-8")
            self.assertNotIn("__ENSEMBLE__", html)
            self.assertNotIn("</script>价格缺失", html)
            with (root/"ensemble.csv").open(encoding="utf-8-sig") as f:
                header, result = csv.reader(f)
                self.assertEqual(len(header), len(result))
                self.assertIn("</script>价格缺失", result)
