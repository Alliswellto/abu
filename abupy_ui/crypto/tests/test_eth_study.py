"""Causal ETH expansion rules and accounting for displaced trades."""
import unittest

import numpy as np

from abupy_ui.crypto import eth_study as study
from abupy_ui.crypto.timing import MINUTE


class SignalTests(unittest.TestCase):
    def setUp(self):
        self.n = 3000
        self.prices = np.full((3, self.n), 100.)
        self.close, self.peer, self.volume = self.prices
        self.volume[:] = 1.
        self.values = np.full((6, self.n // 5), 100.)
        self.values[0], self.values[1] = 101., 99.
        self.trend = np.full((2, self.n // 15), 100.)
        self.trend[1] = .42
        self.hist = np.zeros(self.n // 5)
        self.at = 2985
        self.k = self.at // 5 - 1
        self.close[self.at-1] = self.values[2, self.k] = 103.
        self.values[0, self.k] = 104.

    def extra(self, core=()):
        return study.extras(0, self.prices, self.values, self.trend, self.hist, 5, core)

    def pulse(self, lag=7):
        end = self.at-lag
        self.close[end-1], self.peer[end-1] = 103., 101.
        self.volume[end-15:end] = 3.

    def test_uses_only_closed_minutes_and_deduplicates(self):
        self.pulse()
        self.pulse(8)
        before = self.extra()['pulse']
        self.assertEqual([(e['time'], e['offset']) for e in before], [(self.at*MINUTE, 7)])
        self.prices[:, self.at:] = 10000.
        self.trend[:, self.at//15:] = 10000.
        self.assertEqual(self.extra()['pulse'], before)
        self.assertEqual(self.extra(before)['pulse'], [])

    def test_uses_atr_available_at_start_of_impulse(self):
        self.pulse()
        self.trend[1, (self.at-7-15)//15-1] = .6
        self.assertEqual(self.extra()['pulse'], [])

    def test_btc_must_lead_and_momentum_must_be_slowing(self):
        end = self.at-5
        self.close[end-1], self.peer[end-1] = 101.5, 102.
        self.volume[end-60:end] = 3.
        self.assertEqual(self.extra()['follow'][0]['time'], self.at*MINUTE)
        self.hist[self.k] = .2
        self.assertFalse(self.extra()['follow'])
        self.hist[self.k] = -.1
        self.peer[end-1] = 101.
        self.assertFalse(self.extra()['follow'])

    def test_first_partial_must_clear_stressed_cost_cushion(self):
        self.assertTrue(study.room(100., .4))
        self.assertFalse(study.room(100., .3999))
        self.pulse()
        self.trend[1, self.at//15-1] = .4
        self.assertEqual(self.extra()['pulse'], [])

    def test_retry_stops_on_first_touch_or_new_signal(self):
        e = dict(time=(self.at-5)*MINUTE, level=105., direction='long')
        self.assertEqual([v['time'] for v in self.extra([e])['retry']], [self.at*MINUTE])
        self.values[0, self.k] = 105.
        self.assertFalse(self.extra([e])['retry'])
        self.values[0, self.k] = 104.
        self.assertFalse(self.extra([e,dict(e,time=self.at*MINUTE)])['retry'])


def trade(t, net, symbol='ETH'):
    return dict(symbol=symbol, entry=t, exit=t+1, direction='long', net=net, fees=3., slip=1., funded=-.2)


class AccountingTests(unittest.TestCase):
    def test_added_positive_but_displaced_more(self):
        before = dict(net=39., trades=[trade(1, 29.), trade(5, 10.)])
        after = dict(net=16., trades=[trade(1, 5., 'BTC'), trade(5, 11.)])
        d = study.compare(before, after, dict(net=5.))
        self.assertEqual(d['added']['net'], 5.)
        self.assertAlmostEqual(d['added']['gross'], 9.2)
        self.assertEqual(d['removed']['net'], 29.)
        self.assertEqual(d['retainedChange'], 1.)
        self.assertEqual(d['delta'], -23.)
        self.assertFalse(d['passes'])

    def test_empty_or_unverified_cannot_pass(self):
        empty = dict(net=0., trades=[])
        gain = dict(net=4., trades=[trade(1, 4.)])
        self.assertFalse(study.compare(empty, empty, gain)['passes'])
        self.assertFalse(study.compare(empty, gain, empty)['passes'])
        self.assertTrue(study.compare(empty, gain, gain)['passes'])
        self.assertIn('unavailable', study.compare(empty, dict(unavailable='missing mark'), gain))

    def test_account_needs_base_and_combined_stress(self):
        self.assertFalse(study.passes({"base": {"passes": True}}))
        self.assertFalse(study.passes({"base": {"passes": True}, "allShock": {"passes": False}}))
        self.assertTrue(study.passes({"base": {"passes": True}, "allShock": {"passes": True}}))

    def test_extension_does_not_change_the_core_or_add_btc_in_eth_variant(self):
        book = {s: {k: [s+k] for k in ['core', 'pulse', 'retry', 'follow']} for s in ('BTC', 'ETH')}
        base = study.book(book, 'dual', 'core')
        self.assertEqual(study.book(book, 'dual', 'pulse'),
                         {'ETH': ['ETHcore', 'ETHpulse'], 'BTC': ['BTCcore']})
        self.assertEqual(study.book(book, 'dual', 'pulseBoth', solo=True),
                         {'ETH': ['ETHpulse'], 'BTC': ['BTCpulse']})
        self.assertEqual(base, {'ETH': ['ETHcore'], 'BTC': ['BTCcore']})
        self.assertEqual(study.book(book, 'eth', 'pulse'), {'ETH': ['ETHcore', 'ETHpulse']})

    def test_disjoint_periods_use_half_open_intervals_and_cover_other_symbols(self):
        before = [dict(trade(10, 50.), exit=20), dict(trade(30, 30.), exit=40)]
        after = [dict(trade(5, 7.), exit=10), dict(trade(18, 9., 'BTC'), exit=31),
                 dict(trade(40, -8.), exit=41)]
        self.assertEqual(study.disjoint(after, before), [after[0], after[2]])
        self.assertEqual(study.disjoint(before, after), [])

    def test_overlapping_changes_cannot_mask_unprofitable_extra_periods(self):
        old = dict(net=5., trades=[dict(trade(2, 5.), exit=7)])
        new = dict(net=8., trades=[dict(trade(1, 9.), exit=6), dict(trade(8, -1.), exit=10)])
        d = study.compare(old, new, dict(net=8.))
        self.assertEqual(d['disjoint']['net'], -1.)
        self.assertEqual(d['overlapChange'], 4.)
        self.assertFalse(d['passes'])
