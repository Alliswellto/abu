"""Causal entry features, order selection and model cutoffs. No sklearn required."""
import sys
import unittest
from contextlib import nullcontext
from types import ModuleType
from unittest.mock import Mock, patch

from abupy_ui.crypto import entry_points as ep
from abupy_ui.crypto.dual_strategy import FIVE, MINUTE
from abupy_ui.crypto.tests.test_contract_replay import T, bars


NOW = T + 49*FIVE
TREND = NOW - NOW % ep.FIFTEEN


def fixtures(side=1, count=49):
    def stream():
        return [dict(t=T+i*FIVE, end=T+(i+1)*FIVE, o=100, h=102, l=98, c=100, v=10, closed=True)
                for i in range(count)]

    def row(stamp, fast, slow):
        return dict(time=stamp, atr=2, maFast=fast, maSlow=slow, rsi=56, macdHist=.3)

    five = {s: stream() for s in ("BTC", "ETH")}
    five["BTC"][48].update(c=100+side, l=97 if side > 0 else 98, h=102 if side > 0 else 103, v=25)
    fast = {s: [row(b["end"], 101, 100) for b in seq] for s, seq in five.items()}
    medium = {s: [row(TREND-3*ep.FIFTEEN, 100, 100-side), row(TREND, 100+side, 100)] for s in five}
    return five, fast, medium


def pair(data):
    result, = ep.points("BTC", *data, NOW, NOW+FIVE)
    return result


class EntryFeaturesTest(unittest.TestCase):
    def test_reclaim_and_pullback_are_mirrored_and_only_use_prior_twenty_bars(self):
        for d, direction in ((1, "long"), (-1, "short")):
            data = fixtures(d)
            data[0]["BTC"][27].update(h=150, l=50, c=145, v=999)
            candidates = pair(data)
            self.assertTrue(all(isinstance(c, ep.Candidate) for c in candidates))
            selected = next(c for c in candidates if c.event["direction"] == direction)
            self.assertEqual((selected.vwap, selected.volume, selected.boundary), (100, 2.5, 100-2*d))
            self.assertEqual((selected.event["time"], selected.event["t"]), (NOW, NOW-FIVE))
            self.assertAlmostEqual(selected.event["level"], 100+d+d*.15*2)
            for key in ("reclaim", "pullback"):
                event = ep.choose(candidates, [], key)
                self.assertEqual(event["direction"], direction)
                self.assertTrue(event["reasons"])
                self.assertNotIn("reasons", selected.event)

    def test_boundary_touches_and_ambiguous_sweeps_do_not_qualify(self):
        for low, high, close in ((98, 102, 101), (97, 102, 98), (97, 103, 100)):
            data = fixtures()
            data[0]["BTC"][48].update(l=low, h=high, c=close)
            self.assertIsNone(ep.choose(pair(data), [], "reclaim"))
        for low, close in ((100, 101), (98, 100)):
            data = fixtures()
            data[0]["BTC"][48].update(l=low, c=close)
            self.assertIsNone(ep.choose(pair(data), [], "pullback"))
        for index in (0, 1):
            data = fixtures()
            data[2]["BTC"][index].update(maFast=100, maSlow=100)
            self.assertIsNone(ep.choose(pair(data), [], "pullback"))

    def test_cost_gate_and_missing_inputs(self):
        data = fixtures()
        data[0]["BTC"][48]["c"] = 100
        data[1]["BTC"][48]["atr"] = .30
        self.assertEqual(len(pair(data)), 2)
        for field, value in (("atr", .299), ("atr", None), ("macdHist", None)):
            data = fixtures()
            data[1]["BTC"][48][field] = value
            self.assertFalse(list(ep.points("BTC", *data, NOW, NOW+FIVE)))
        for b in data[0]["BTC"]:
            b["v"] = 0
        data[1]["BTC"][48]["macdHist"] = 1
        self.assertFalse(list(ep.points("BTC", *data, NOW, NOW+FIVE)))

    def test_feature_prefix_ignores_execution_bar_future_spread_and_unclosed_trend(self):
        expected = pair(fixtures())
        data = fixtures(count=54)
        five, fast, medium = data
        for symbol in five:
            five[symbol][49].update(c=1000 if symbol == "BTC" else 1, h=1000, l=1, v=1e6)
            fast[symbol][49].update(atr=100, rsi=5)
            medium[symbol].append(dict(medium[symbol][-1], time=TREND+ep.FIFTEEN, maFast=10))
        self.assertEqual(pair(data), expected)
        self.assertFalse(list(ep.points("BTC", *data, NOW-FIVE, NOW)))
        five["ETH"][48]["c"] += 1
        changed = pair(data)
        self.assertNotEqual(changed[0].features, expected[0].features)
        self.assertEqual(changed[0].event, expected[0].event)

    def test_mismatched_or_open_inputs_are_rejected_before_prediction(self):
        for index, symbol, field in ((0, "ETH", "end"), (1, "BTC", "time")):
            data = fixtures()
            data[index][symbol][48][field] += MINUTE
            with self.assertRaises(ValueError):
                pair(data)
        samples = {s: dict(start=T, end=T+FIVE, bars=bars(5)) for s in ("BTC", "ETH")}
        with patch.object(ep, "indicators") as worker:
            samples["BTC"]["bars"][-1]["closed"] = False
            with self.assertRaises(ValueError):
                ep.inputs(samples, "unused")
            samples["BTC"].update(end=T+2*FIVE, bars=bars(10))
            with self.assertRaises(ValueError):
                ep.inputs(samples, "unused")
            worker.assert_not_called()


class EntrySelectionTest(unittest.TestCase):
    def test_choose_only_one_strictly_higher_positive_prediction(self):
        candidates = pair(fixtures())
        for scores, side in (((1, -1), "long"), ((1, 2), "short"), ((0, .01), "short"), ((3, 2), "long")):
            self.assertEqual(ep.choose(candidates, scores, "model")["direction"], side)
        for scores in ((), (1,), (1, 2, 3), (0, 0), (.1, .1), (-1, -2), (0, -.01),
                       (float("nan"), 1), (1, float("nan")), (float("inf"), -1), (1, -float("inf"))):
            with self.subTest(scores=scores):
                self.assertIsNone(ep.choose(candidates, scores, "model"))

    def test_prediction_pairs_are_kept_in_symbol_and_direction_order(self):
        five, fast, medium = fixtures(count=51)
        for series in medium.values():
            series.extend([dict(row, time=row["time"]+ep.FIFTEEN) for row in series])
        with patch.object(ep, "predict", side_effect=([1, 0, -.1, 0], [0, 1, .5, .1])) as predict:
            rules = ep.generate("stub", five, fast, medium, NOW, NOW+2*FIVE)
        for i, s in enumerate(("BTC", "ETH")):
            pairs = ep.points(s, five, fast, medium, NOW, NOW+2*FIVE)
            self.assertEqual(predict.call_args_list[i].args, ("stub", [c.features for p in pairs for c in p], NOW))
        self.assertEqual([(x["time"], x["direction"]) for x in rules["model"]["BTC"]], [(NOW, "long")])
        self.assertEqual([(x["time"], x["direction"]) for x in rules["model"]["ETH"]],
                         [(NOW, "short"), (NOW+FIVE, "long")])


class EntryTrainingTest(unittest.TestCase):
    def setUp(self):
        ensemble = ModuleType("sklearn.ensemble")
        ensemble.HistGradientBoostingRegressor = Mock()
        ensemble.ExtraTreesRegressor = Mock()
        sklearn = ModuleType("sklearn")
        sklearn.ensemble = ensemble
        limits = ModuleType("threadpoolctl")
        limits.threadpool_limits = lambda limits: nullcontext()
        modules = patch.dict(sys.modules, {"sklearn": sklearn, "sklearn.ensemble": ensemble, "threadpoolctl": limits})
        modules.start()
        self.addCleanup(modules.stop)
        self.boost = ensemble.HistGradientBoostingRegressor.return_value
        self.forest = ensemble.ExtraTreesRegressor.return_value
        self.end = T+24*FIVE
        self.batch = dict(start=T, end=self.end, rows=[(T, [1], -1), (self.end-12*FIVE, [2], 3)])

    def test_training_rejects_outside_stamps_incomplete_horizon_and_overlap(self):
        batch = self.batch
        for batches in ([], [dict(batch, rows=[])], [batch, batch], [dict(batch, end=T)],
                        [dict(batch, rows=[(T-1, [1], 1)])],
                        [dict(batch, rows=[(self.end-12*FIVE+1, [1], 1)])]):
            with self.subTest(batches=batches), self.assertRaises(ValueError):
                ep.fit(batches)
        self.boost.fit.assert_not_called()
        self.forest.fit.assert_not_called()

    def test_final_cutoff_is_inclusive_for_prediction_never_for_earlier_data(self):
        later = dict(start=self.end, end=self.end+12*FIVE, rows=[(self.end, [3], 4)])
        model = ep.fit([self.batch, later])
        self.assertEqual(model[0], later["end"])
        for learner in (self.boost, self.forest):
            learner.fit.assert_called_once_with([[1], [2], [3]], [-1, 3, 4])
        with self.assertRaises(ValueError):
            ep.predict(model, [[4]], later["end"]-1)
        self.assertEqual(ep.predict(model, [], later["end"]), [])
        self.boost.predict.assert_not_called()
        self.forest.predict.assert_not_called()
        self.boost.predict.return_value = 4
        self.forest.predict.return_value = -2
        self.assertEqual(ep.predict(model, [[4]], later["end"]), 1)
