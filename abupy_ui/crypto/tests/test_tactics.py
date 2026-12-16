"""Entry, risk and opportunity controls for the offline tactics comparison."""
import unittest
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import execution as ex, tactics_study as study
from abupy_ui.crypto.timing import MINUTE as M, FIVE


class TacticsTests(unittest.TestCase):
    def setUp(self):
        self.raw = np.repeat(np.array([[100.], [100.1], [99.9], [100.], [1.]]), 1440, axis=1)
        self.coin = ex.Coin(self.raw, self.raw[:4].copy(), {480: D(0), 960: D(0)},
                            dict(unit=D(1), tickSz=D('.01'), minSz=D('.001'), lotSz=D('.001')))
        self.market = ex.Market(0, 0, 1440*M, {'BTC': self.coin})
        self.event = dict(time=10*M, level=100., price=100., direction='long', atr=1., score=1,
                          source='recovery', pullback=True)

    def enter(self, delayed=False, end=100):
        return study.enter(self.coin, self.event, 10, 'floor', delayed, end)

    def test_skip_trigger_minute_wait_one_tick_beyond_rounded_price(self):
        self.raw[2, 10:13] = [94, 99.66, 99.65]
        self.assertEqual(self.enter(), (12, 99.66, 13))
        self.raw[2, 11:13] = [99.65, 99.66]
        self.assertEqual(self.enter(), (11, 99.66, 12))
        self.assertEqual(self.enter(True), (None, None, 27))
        self.assertEqual(self.enter(True, 12), (None, None, 12))

    def test_short_gap_expiry_volume_and_last_allowed_minute(self):
        self.event['direction'] = 'short'
        self.raw[1, 11:30] = 100.34
        self.raw[1, 11] = self.raw[1, 26] = 101
        self.raw[4, 11] = 0
        self.assertEqual(self.enter(), (None, None, 26))
        self.raw[1, 25] = 100.35
        self.assertEqual(self.enter(), (25, 100.34, 26))
        self.raw[0, 25] = self.raw[1, 25] = 101
        self.assertEqual(self.enter(), (25, 101., 26))

    def test_pending_order_reserves_single_wallet_then_expires(self):
        orders = {'BTC': [self.event, dict(self.event, time=15*M, pullback=False),
                          dict(self.event, time=30*M, pullback=False)]}
        result = ex.replay(self.market, orders, 'floor', 'base', entry_model=study.enter)
        self.assertEqual([t['entry'] for t in result['trades']], [30*M])

    def test_early_protection_only_after_5m_close(self):
        self.raw[1, 12:15] = 102.5
        self.raw[2, 13:16] = 98.5
        self.raw[3, 14] = 102.
        policy = study.policy('joint')
        orders = {'BTC': [dict(self.event, pullback=False)]}
        row = ex.replay(self.market, orders, 'floor', 'base', order_policy=policy)['trades'][0]
        self.assertEqual((row['exit'], row['reason']), (16*M, 'guard'))
        self.assertEqual(policy('BTC', self.event)[2], D('.015'))
        self.assertEqual(policy('ETH', dict(self.event, direction='short', source='breakout'))[::2],
                         (72*60, D('.03')))

    def test_recovery_is_lagged_causal_and_symmetric(self):
        for sign in (1, -1):
            values = np.full((6, 603), 100.)
            h, low, close, v, ma, other = values
            h[:], low[:], v[:] = 105., 95., 10.
            trend = np.full((2, 201), 100.)
            trend[1] = .3
            close[599-576] = 100+sign*5
            close[599], v[599], other[599] = 100+sign*3, 50., 100+sign*2
            def signals(lag):
                return [e for e in study.recoveries(0, values, trend, lag) if e['time'] == 600*FIVE]
            before = signals(5)
            self.assertEqual(len(before), 1)
            self.assertEqual(before[0]['direction'], 'long' if sign > 0 else 'short')
            self.assertEqual(signals(15), [])
            values[:, 600:] = np.nan
            trend[:, 200:] = np.nan
            self.assertEqual(before, signals(5))
            other[599] = 100
            self.assertEqual(signals(5), [])
            other[599], close[599-576] = 100+sign*2, 100
            self.assertEqual(signals(5), [])

    def test_core_has_priority_and_is_not_mutated(self):
        core = dict(self.event, source='breakout', pullback=False)
        orders = study.combine([core], [self.event, dict(self.event, time=15*M)], 'joint')
        self.assertEqual([(t['source'], t['pullback']) for t in orders],
                         [('breakout', False), ('recovery', True)])
        self.assertFalse(core['pullback'])
