import unittest
import numpy as np

from abupy_ui.crypto import execution as ex, execution_study as study
from abupy_ui.crypto.timing import MINUTE


class StudyTests(unittest.TestCase):
    def test_score_uses_only_prespecified_years_and_worst_execution(self):
        cases = {k: dict(net=10, loss=2) for k in ex.CASES}
        cases['allShock'] = dict(net=8, loss=3)
        cases['nextOpen'] = dict(net=9, loss=5)
        cases['fee'] = dict(net=-99, loss=100)
        windows = {y: {k: cases for k in ex.RULES} for y in (2022, 2023, 2024)}
        windows[202526] = {}
        scores = study.scores(windows)
        self.assertEqual(scores['touch'], 9)
        self.assertEqual(max(scores, key=scores.get), 'touch')
        del windows[2023]
        with self.assertRaises(ValueError):
            study.scores(windows)

    def test_common_2020_end_precedes_unobservable_exposure(self):
        market = ex.Market(1577836800000, 1578009600000, 1609459200000, {})
        self.assertEqual(study.review_market(2020, market).end, 1608163200000)
        self.assertEqual(study.review_market(2021, market).end, market.end)

    def test_no_future_in_model_inputs(self):
        bars = np.array([[99., 101., 98., 100., 5.] for _ in range(3000)]).T.copy()
        coin = ex.Coin(bars, None, {}, {})
        m = ex.Market(0, 2880*MINUTE, 3000*MINUTE, {'BTC': coin, 'ETH': coin})
        event = dict(time=2900*MINUTE, level=101., atr=1.)
        before = study.features(m, 'ETH', event)
        bars[:, 2900:] *= 10
        self.assertEqual(study.features(m, 'ETH', event), before)
        bars[3, 2899] = 99.
        self.assertNotEqual(study.features(m, 'ETH', event), before)

    def test_do_not_train_on_truncated_future(self):
        bars = np.array([[99., 101., 98., 100., 5.] for _ in range(3000)]).T.copy()
        m = ex.Market(0, 2880*MINUTE, 3000*MINUTE, {'BTC': ex.Coin(bars, None, {}, {})})
        orders = {'BTC': [dict(time=2900*MINUTE, level=101., atr=1., direction="long", score=1)]}
        self.assertEqual(study.training(m, orders)['rows'], [])
