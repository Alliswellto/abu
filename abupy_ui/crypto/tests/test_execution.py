"""Regression checks for long-only futures research, with synthetic minutes."""
import unittest
from decimal import Decimal as D

import numpy as np
from abupy_ui.crypto import execution as ex
from abupy_ui.crypto.timing import MINUTE as M


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.raw = np.repeat(np.array([[100.], [100.2], [99.8], [100.], [1.]]), 1900, axis=1)
        self.mark = self.raw[:4].copy()
        self.coin = ex.Coin(self.raw, self.mark, {480: D('.01'), 960: D('0'), 1440: D('0')},
                            dict(unit=D(1), tickSz=D('.01'), minSz=D('.001'), lotSz=D('.001')))
        self.event = dict(direction='long', level=100., price=100., time=10*M, atr=1., score=1)
        self.market = ex.Market(0, 5*M, 1900*M, {'ETH': self.coin})
        self.orders = {'ETH': [self.event]}

    def run_rule(self, name='touch', case='base'):
        return ex.replay(self.market, self.orders, name, case)['trades']

    def test_no_fill_after_expiry_or_zero_volume(self):
        self.raw[1, 10:15] = 99
        self.assertEqual(self.run_rule(), [])
        self.raw[1, 10] = 101
        self.raw[4, 10] = 0
        self.assertEqual(self.run_rule(), [])

    def test_confirmation_only_after_trigger_minute_closes(self):
        self.raw[3, 10] = 99.9
        self.assertFalse(self.run_rule('confirm'))
        self.raw[3, 10] = 100.1
        self.assertEqual(self.run_rule('confirm')[0]['entry'], 11*M)
        self.assertEqual(self.run_rule('confirm', 'nextOpen')[0]['entry'], 12*M)

    def test_strength_only_sees_previous_five_minutes(self):
        self.raw[3, 9] = 99.9
        self.raw[3, 10] = 105
        self.assertFalse(self.run_rule('strong'))
        self.raw[3, 9] = 100.05
        self.raw[3, 10] = 99
        self.assertEqual(self.run_rule('strong')[0]['entry'], 10*M)

    def test_pullback_waits_for_trade_through_then_expires(self):
        self.raw[2, 11:16] = 100
        self.assertFalse(self.run_rule('retest'))
        self.assertEqual(self.run_rule('retest', 'nextOpen')[0]['entry'], 16*M)
        self.raw[2, 15] = 99.99
        t = self.run_rule("retest")[0]
        self.assertEqual(t["entry"], 15*M)
        self.assertAlmostEqual(t["stop"], 96.99)
        self.assertAlmostEqual(t["price"], 100.04)

    def test_stop_first_and_no_favorable_same_minute_credit(self):
        self.raw[1, 10:12] = 104
        self.raw[2, 11] = 95
        t = self.run_rule()[0]
        self.assertEqual((t['reason'], t['partQ'], t['exit']), ('stop', 0, 12*M))
        self.assertLess(t['net'], -50)

    def test_trail_is_inactive_until_after_completed_quarter_hour(self):
        self.raw[1, 11] = 104
        self.raw[:4, 14] = [100, 105, 99, 105]
        self.mark[3, 14] = 110
        t = self.run_rule('trail')[0]
        self.assertGreater(t["loss"], 85)
        self.assertEqual((t['reason'], t['exit']), ('trail_gap', 15*M))
        self.assertGreater(t['partQ'], 0)
        self.assertEqual(self.run_rule()[0]['reason'], 'timeout')

    def test_split_funding_settlement_before_current_bar_reduction(self):
        for when in [479, 480]:
            self.raw[1, when] = 104
            t = self.run_rule()[0]
            self.assertGreater(t['partQ'], 0)
            qty = t['q'] - (t['partQ'] if when < 480 else 0)
            self.assertAlmostEqual(t['funded'], -.01*qty)
            self.assertAlmostEqual(t['net'], t['partQ']*t['partPrice'] +
                                   (t['q']-t['partQ'])*t['exitPrice'] -
                                   t['q']*t['price']-t['fees']+t['funded'])
            self.raw[1, when] = 100.2

    def test_missing_marks_rejected_only_while_exposed(self):
        self.mark[:, 8] = np.nan
        self.assertTrue(self.run_rule())
        self.mark[:, 11] = np.nan
        with self.assertRaises(ValueError):
            self.run_rule()

    def test_floor_protection_only_arms_after_split_and_does_not_trail(self):
        self.raw[:4, 11] = [100., 105., 98., 104.]
        self.raw[:4, 12:16] = np.array([[103., 104., 102., 103.]]).T
        self.raw[:4, 16] = [101., 102., 100., 100.5]
        t = self.run_rule("floor")[0]
        self.assertEqual((t["partAt"], t["exit"], t["reason"]), (12*M, 17*M, "floor"))
        self.assertLess(t["exitPrice"], t["price"])

    def test_regime_ignores_incomplete_utc_day_and_requires_two_coins(self):
        today = 20 * 1440
        raw = np.full((5, today + 90), 100.)
        eth = ex.Coin(raw, None, {}, {})
        btc = ex.Coin(raw.copy(), None, {}, {})
        market = ex.Market(0, 5*M, (today + 90)*M, {"BTC": btc, "ETH": eth})
        self.assertFalse(ex.weak_market(market, (today-1)*M))
        eth.bars[3, today-1] = 102
        btc.bars[3, today:] = 200
        self.assertTrue(ex.weak_market(market, (today+60)*M))
        btc.bars[3, today-1] = 101
        self.assertFalse(ex.weak_market(market, today*M))
        eth.bars[3, today:] = 1
        self.assertFalse(ex.weak_market(market, (today+60)*M))

    def test_plan_not_dependent_on_old_four_atr_stop(self):
        self.event["atr"] = 26
        self.assertAlmostEqual(self.run_rule()[0]["stop"], 22)

    def test_reject_shifted_market_origin(self):
        with self.assertRaises(ValueError):
            ex.Market(M, 5*M, 1900*M, {'ETH': self.coin})

    def test_forced_close_precedes_trade_stop(self):
        self.mark[2, 11] = 89
        self.raw[2, 11] = 90
        t = self.run_rule()[0]
        self.assertEqual(t['reason'], 'liquidation')
        self.assertAlmostEqual(t['net'], -t['price']*t['q']*.101)

    def test_closed_and_mark_drawdown_are_different(self):
        self.mark[3, 12] = 105
        r = ex.replay(self.market, self.orders, 'touch', 'base')
        self.assertGreater(r['dd'], 10)
        self.assertGreater(r['loss'], 85)

    def test_shared_wallet_and_same_asset_cooldown(self):
        self.market.coins['BTC'] = self.coin
        self.orders['BTC'] = [self.event]
        self.raw[2, 11] = 96
        self.orders['BTC'].extend(dict(self.event, time=i*M) for i in [15, 730, 735])
        self.assertEqual([t['entry'] for t in self.run_rule()], [10*M, 735*M])


if __name__ == '__main__':
    unittest.main()
