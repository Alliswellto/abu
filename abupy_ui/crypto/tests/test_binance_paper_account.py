"""Causal execution and cash accounting for the Binance forward paper trial."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal as D
from pathlib import Path

from abupy_ui.crypto.binance_paper_account import BinancePaperAccount


T = 1_800_000_000_000
M = 60_000
SPEC = dict(unit=D(1), ctVal=D(1), ctMult=D(1), tickSz=D('.01'),
            lotSz=D('.001'), minSz=D('.001'), minNotional=D(5))


def quote(ts, price=100, *, mark=None):
    return dict(bid=price, ask=price, price=price,
                mark=price if mark is None else mark, ts=ts)


def plan(time=T, symbol='BTC', side='long', risk=None, action='normal'):
    return dict(symbol=symbol, time=time, validUntil=time+5*M, level=100,
                atr=1, direction=side, score=3,
                decision=dict(action=action, risk=risk, why='Synthetic causal signal'),
                detail=dict(edge=[1, 1]))


class BinancePaperAccountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'paper.sqlite3'
        self.specs = dict(BTC=SPEC, ETH=SPEC)
        self.account = BinancePaperAccount(self.path, T-1, self.specs)

    def observe(self, ts, price=100, plans=(), symbol='BTC', funding=None, mark=None):
        return self.account.observe({symbol: quote(ts, price, mark=mark)}, list(plans), funding or {}, ts)

    def enter(self, **kwargs):
        p = plan(**kwargs)
        self.observe(p['time']+1, plans=[p], symbol=p['symbol'])
        return self.observe(p['time']+2, plans=[p], symbol=p['symbol'])

    def test_extra_contract_specs_do_not_authorize_new_symbols(self):
        self.account.specs['SOL'] = SPEC
        s = self.enter(symbol='SOL')
        self.assertFalse(s['pending'])
        self.assertFalse(s['fills'])
        self.assertEqual(s['signalCount'], 0)
        self.assertEqual(s['walletBalance'], 700)

    def test_legacy_pending_order_cannot_bypass_the_entry_whitelist(self):
        self.account.specs['SOL'] = SPEC
        with closing(sqlite3.connect(self.path)) as db, db:
            state = self.account._load(db)
            state['pending']['old'] = dict(plan(symbol='SOL'), observedAt=T+1)
            self.account._save(db, state)
        s = self.observe(T+2, symbol='SOL')
        self.assertFalse(s['pending'])
        self.assertFalse(s['fills'])

    def test_legacy_position_can_still_exit(self):
        self.account.specs['SOL'] = SPEC
        self.enter()
        with closing(sqlite3.connect(self.path)) as db, db:
            state = self.account._load(db)
            state['position']['symbol'] = 'SOL'
            self.account._save(db, state)
        s = self.observe(T+3, 96, symbol='SOL')
        self.assertIsNone(s['position'])
        self.assertEqual(s['trades'][0]['symbol'], 'SOL')
        self.assertEqual(s['trades'][0]['exitReason'], 'stop')

    def test_initial_700_and_signal_cannot_fill_its_observation_tick(self):
        self.assertEqual(self.account.snapshot()['equity'], 700)
        s = self.observe(T+1, plans=[plan()])
        self.assertIsNone(s['position'])
        s = self.observe(T+2, plans=[plan()])
        self.assertEqual(len(s['fills']), 1)
        self.assertGreater(s['position']['entryPrice'], 100)
        self.assertLessEqual(s['position']['entryPrice'] * s['position']['quantity'], 1750)
        self.assertLess(s['equity'], 700)
        self.assertGreater(s['cash'], 0)

    def test_stale_future_or_repeated_quote_never_executes(self):
        self.observe(T+1, plans=[plan()])
        for ts in (T+1, T, T+50_000):
            self.account.observe({'BTC': quote(ts)}, [plan()], {}, T+2)
        self.assertFalse(self.account.snapshot()['fills'])
        self.account.observe({'BTC': quote(T+2)}, [plan()], {}, T+20_001)
        self.assertFalse(self.account.snapshot()['fills'])

    def test_receipt_clock_and_no_delayed_cross_symbol_entry(self):
        self.account.observe({s: quote(T+1, 99) for s in self.specs},
                             [plan(), plan(symbol='ETH')], {}, T+1)
        self.account.observe({'ETH': quote(T+3000), 'BTC': quote(T+2000, 99)}, [], {}, T+3200)
        self.account.observe({'ETH': quote(T+7000, 96), 'BTC': quote(T+4000, 99)}, [], {}, T+7800)
        # This BTC touch occurred while ETH still occupied the wallet.
        s = self.account.observe({'BTC': quote(T+5000)}, [], {}, T+9900)
        self.assertEqual([(x['symbol'], x['ts']) for x in s['fills']],
                         [('ETH', T+3200), ('ETH', T+7800)])
        self.assertFalse(s['pending'])
        self.assertIsNone(self.observe(T+10000)['position'])

    def test_new_mark_does_not_reuse_a_book_or_mask_new_book(self):
        self.observe(T+10, plans=[plan()])
        old = dict(quote(T+10), bookTs=T+10, markTs=T+20)
        self.assertFalse(self.account.observe({'BTC': old}, [], {}, T+21)['fills'])
        fresh = dict(old, bookTs=T+30, ts=T+20)
        s = self.account.observe({'BTC': fresh}, [], {}, T+31)
        self.assertEqual(s['position']['entryTime'], T+31)
        self.assertEqual((s['fills'][0]['bookTs'], s['fills'][0]['markTs']), (T+30, T+20))
        # Repeated book must not trigger a stop, but a new mark changes equity.
        q = dict(quote(T+30, 96, mark=99), bookTs=T+30, markTs=T+40)
        s = self.account.observe({'BTC': q}, [], {}, T+41)
        self.assertEqual(s['position']['lastMark'], 99)
        s = self.account.observe({'BTC': dict(q, mark=89, markTs=T+50)}, [], {}, T+51)
        self.assertEqual(s['trades'][0]['exitReason'], 'liquidation')
        self.assertEqual(s['trades'][0]['exitTime'], T+51)

    def test_each_component_must_be_valid_and_book_must_follow_registration(self):
        self.account.observe({}, [plan()], {}, T+10)
        for i, (book, mark) in enumerate(((11, 100), (100, 11), (9, 13), (None, 14))):
            q = dict(quote(T+11), bookTs=T+book if book else None, markTs=T+mark)
            s = self.account.observe({'BTC': q}, [], {}, T+20+i)
            self.assertFalse(s['fills'])
        self.assertTrue(self.observe(T+25)['fills'])

    def test_legacy_ledger_resumes_without_replaying_the_last_quote(self):
        self.enter()
        with closing(sqlite3.connect(self.path)) as db, db:
            state = self.account._load(db)
            state.pop('markTimes', None)
            self.account._save(db, state)
        self.account = BinancePaperAccount(self.path, T+3, self.specs)
        s = self.account.observe({'BTC': quote(T+2, 89)}, [], {}, T+4)
        self.assertEqual(s['position']['lastMark'], 100)
        self.assertEqual(len(s['fills']), 1)
        self.assertEqual(self.observe(T+5, 96)['trades'][0]['exitTime'], T+5)

    def test_pre_cooldown_touch_arriving_after_expiry_is_still_blocked(self):
        self.enter()
        self.observe(T+5000, 96)
        t = T+60*M
        self.observe(t+1000, 99, plans=[plan(time=t)])
        s = self.account.observe({'BTC': quote(t+4000)}, [], {}, t+6000)
        self.assertFalse(s['pending'])
        self.assertIsNone(self.observe(t+7000)['position'])

    def test_settlement_before_entry_receipt_is_never_charged(self):
        self.observe(T+1, plans=[plan()])
        s = self.account.observe({'BTC': quote(T+4000)}, [], {}, T+6000)
        self.assertEqual(s['position']['entryTime'], T+6000)
        funding = {'BTC': [dict(fundingTime=T+5000, realizedRate='.001', markPrice=100)]}
        self.assertEqual(self.observe(T+7000, funding=funding)['funding'], 0)

    def test_funding_between_source_time_and_receipt_does_not_depend_on_arrival(self):
        funding = {'BTC': [dict(fundingTime=T+5000, realizedRate='.001', markPrice=100)]}
        for price in (96, 104):
            outcomes = []
            for late in (False, True):
                self.account = BinancePaperAccount(Path(self.tmp.name)/f'{price}-{late}.sqlite3', T-1, self.specs)
                entered = self.enter()
                self.account.observe({'BTC': quote(T+4000, price)}, [], {} if late else funding, T+6000)
                s = self.account.observe({}, [], funding, T+7000)
                self.assertEqual(s['fills'][-1]['ts'], T+6000)
                self.assertEqual(s['fills'][-1]['bookTs'], T+4000)
                self.assertAlmostEqual(s['funding'], -entered['position']['quantity']*.1)
                outcomes.append((s['funding'], s['equity']))
            self.assertEqual(*outcomes)

    def test_single_lot_cannot_arm_protection_without_a_reduction(self):
        self.account.specs['BTC'] = dict(SPEC, lotSz=D(10), minSz=D(10))
        self.assertEqual(self.enter()['position']['quantity'], 10)
        s = self.observe(T+3, 104)
        self.assertIsNone(s['position']['protectedAt'])
        self.assertEqual(s['position']['stopPrice'], s['position']['initialStop'])
        self.assertIsNotNone(self.observe(T+4, 100)['position'])

    def test_expired_and_past_session_plans_do_not_open(self):
        self.observe(T+5*M, plans=[plan()])
        self.observe(T+5*M+1, plans=[plan()])
        self.assertFalse(self.account.snapshot()['fills'])
        old = plan(time=T-M)
        self.observe(T+5*M+2, plans=[old])
        self.observe(T+5*M+3, plans=[old])
        self.assertFalse(self.account.snapshot()['fills'])

    def test_restart_clears_pending_and_preserves_live_position(self):
        self.observe(T+1, plans=[plan()])
        self.account = BinancePaperAccount(self.path, T+2, self.specs)
        self.observe(T+3, plans=[plan()])
        self.assertFalse(self.account.snapshot()['fills'])
        later = T+5*M
        self.enter(time=later)
        pos = self.account.snapshot()['position']
        self.account = BinancePaperAccount(self.path, later+5, self.specs)
        self.assertEqual(self.account.snapshot()['position'], pos)
        self.observe(later+6, 90)
        self.assertIsNone(self.account.snapshot()['position'])
        self.assertEqual(len(self.account.snapshot()['trades']), 1)

    def test_stop_costs_and_restart_cannot_duplicate_close(self):
        entered = self.enter()
        q = D(str(entered['position']['quantity']))
        entry = D(str(entered['position']['entryPrice']))
        closed = self.observe(T+3, 96)
        self.assertIsNone(closed['position'])
        self.assertEqual(len(closed['trades']), 1)
        trade = closed['trades'][0]
        expected = (D(str(trade['exitPrice']))-entry)*q-D(str(trade['fees']))
        self.assertAlmostEqual(closed['equity'], float(D(700)+expected))
        self.assertAlmostEqual(trade['slippage'], float((entry-D(100))*q
                               +(D(96)-D(str(trade['exitPrice'])))*q))
        self.assertLess(trade['netPnl'], -50)
        self.account = BinancePaperAccount(self.path, T+4, self.specs)
        self.observe(T+5, 96, [plan()])
        self.assertEqual(len(self.account.snapshot()['fills']), 2)
        self.assertGreater(self.account.snapshot()['maxDrawdownPct'], 0)

    def test_half_take_profit_then_entry_price_protection(self):
        entered = self.enter()
        initial = entered['position']['quantity']
        s = self.observe(T+3, 104)
        self.assertAlmostEqual(s['position']['quantity'], initial/2, delta=.001)
        self.assertEqual(s['position']['stopPrice'], s['position']['entryPrice'])
        self.assertEqual(len(s['fills']), 2)
        s = self.observe(T+4, 100)
        self.assertIsNone(s['position'])
        self.assertEqual(s['trades'][0]['exitReason'], 'floor')
        self.assertGreater(s['trades'][0]['netPnl'], 0)
        self.assertEqual(len(s['fills']), 3)

    def test_two_symbols_share_one_position_and_same_symbol_cooldown(self):
        p = [plan(), plan(symbol='ETH')]
        self.account.observe({s: quote(T+1) for s in self.specs}, p, {}, T+1)
        s = self.account.observe({s: quote(T+2) for s in self.specs}, p, {}, T+2)
        self.assertEqual(s['position']['symbol'], 'BTC')
        self.assertEqual(len(s['fills']), 1)
        self.observe(T+3, 96)
        later = T+5*M
        self.enter(time=later)
        self.assertIsNone(self.account.snapshot()['position'])

    def test_risk_budget_and_short_profit_use_original_rules(self):
        s = self.enter(side='short', risk=D('.03'))
        self.assertLessEqual(s['position']['plannedRisk'], 21)
        s = self.observe(T+3, 96)
        self.assertLess(s['position']['quantity'], s['position']['initialQuantity'])
        s = self.observe(T+4, 100)
        self.assertGreater(s['trades'][0]['netPnl'], 0)

    def test_funding_is_applied_once_and_late_payment_uses_quantity_at_settlement(self):
        s = self.enter()
        original = s['position']['quantity']
        self.observe(T+3, 104)
        funding = {'BTC': [dict(fundingTime=T+2, realizedRate='.001', markPrice=100),
                           dict(fundingTime=T+3, realizedRate='.001', markPrice=100)]}
        s = self.observe(T+4, 102, funding=funding)
        # Entry exactly at settlement is not eligible. Reduction at settlement is later.
        self.assertAlmostEqual(s['position']['fundingCash'], -original*.1)
        self.observe(T+5, 102, funding=funding)
        self.assertEqual(self.account.snapshot()['funding'], s['funding'])
        self.observe(T+6, 100, funding=funding)
        late = {'BTC': [dict(fundingTime=T+4, realizedRate='.001', markPrice=100)]}
        closed = self.observe(T+7, 100, funding=late)
        self.assertAlmostEqual(closed['trades'][0]['fundingCash'], -original*.1-original/2*.1, delta=.001)
        self.assertAlmostEqual(closed['equity'], 700+closed['trades'][0]['netPnl'])

    def test_liquidation_caps_isolated_loss_and_timeout(self):
        opened = self.enter()
        s = self.observe(T+3, 90, mark=89)
        t = s['trades'][0]
        self.assertEqual(t['exitReason'], 'liquidation')
        self.assertAlmostEqual(t['pricePnl'], -opened['position']['entryPrice']*opened['position']['quantity']/10)
        later = T+65*M
        self.enter(time=later, symbol='ETH', side='short')
        s = self.observe(later+24*60*M+10, 100, symbol='ETH')
        self.assertIsNotNone(s['position'])
        s = self.observe(later+72*60*M+10, 100, symbol='ETH')
        self.assertIsNone(s['position'])
        self.assertEqual(s['trades'][-1]['exitReason'], 'timeout')


if __name__ == '__main__':
    unittest.main()
