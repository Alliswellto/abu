"""Consistency of the ETH funding-spread paper trial and historical screen."""
import tempfile
import unittest
from pathlib import Path

import numpy as np

from abupy_ui.crypto import eth_carry as carry, eth_forward as ef
from abupy_ui.crypto.tests.test_binance_paper_account import SPEC, T, quote
from abupy_ui.crypto.tests.test_eth_forward import signal
from abupy_ui.crypto.timing import FIVE, MINUTE


class CarryTests(unittest.TestCase):
    def setUp(self):
        self.origin = T-7*carry.PERIOD
        self.end = T+7*FIVE
        n = (self.end-self.origin)//FIVE
        c = np.full(n, 100.)
        c[-2:] = [103., 104.]
        self.v = np.array([c+1,c-1,c,np.ones(n),np.full(n,103.5),np.full(n,100.)])
        self.t = np.repeat([[101.],[1.]], n//3, axis=1)
        self.fees = {s:[dict(fundingTime=t+offset,realizedRate=rate)
                        for t in (T-carry.PERIOD,T)] for s,rate,offset in
                     [('BTC','.00010001',2),('ETH','0',0)]}

    def last(self):
        return carry.latest(self.origin,self.v,self.t,self.end,self.fees)[0]

    def test_only_observed_settlements_and_closed_bars_match_replay(self):
        e = self.last()
        self.assertEqual((e['source'],e['time'],e['level'],e['atr']),('carry',self.end,105.,1.))
        self.assertTrue(e['detail']['carry'])
        self.assertEqual(e['decision']['risk'],.015)
        self.assertEqual(ef.EthAccount._settings('ETH',e)[0],24)
        self.assertIn('2.0002',e['detail']['reason'])
        gaps = {T:10001,T-carry.PERIOD:10001}
        self.assertEqual(carry.signals(self.origin,self.v,self.t,gaps),[e])
        self.assertFalse(carry.signals(self.origin,self.v,self.t,gaps,lag=15))
        self.fees['BTC'].append(dict(fundingTime=T+carry.PERIOD,realizedRate='-1'))
        self.assertEqual(self.last(),e)
        self.t[0,-1]=105
        self.assertIsNone(self.last())

    def test_missing_conflicting_and_threshold_rates_are_not_eligible(self):
        self.fees['BTC'][1]['realizedRate']='.00009999'
        self.assertIsNone(self.last())
        self.fees['BTC'][1]['realizedRate']='.0003'
        self.fees['BTC'][0]['realizedRate']='0'
        self.assertIsNone(self.last())
        self.fees['BTC'][0]['realizedRate']='.0002'
        self.assertTrue(self.last())
        self.fees['ETH'].append(dict(fundingTime=T+5,realizedRate='0.0001'))
        self.assertIsNone(self.last())
        self.fees['ETH']=[]
        self.assertIsNone(self.last())

    def test_filters_confirmed_distance_and_relative_price(self):
        self.v[5,-2]=101
        self.assertIsNone(self.last())
        self.v[5,-2]=100
        self.t[1,-1]=3
        self.assertIsNone(self.last())
        self.t[1,-1]=1
        self.v[4,-2]=102
        self.assertIsNone(self.last())

    def test_one_event_per_eight_hours_even_if_original_has_priority_or_restarts(self):
        with tempfile.TemporaryDirectory() as path:
            def trial(start):
                return ef.EthTrial(Path(path),start,{'ETH':SPEC})
            first = trial(T)
            e = self.last()
            first.check(self.end,[signal(self.end)],[],carry=e)
            self.assertEqual(first.orders['carry'],first.orders['combined'])
            second = trial(self.end+1)
            soon = self.end+FIVE
            second.check(soon,[],[],carry=dict(e,time=soon))
            self.assertFalse(second.orders['carry'])
            expiry = self.end+carry.PERIOD
            second.check(expiry,[],[],carry=dict(e,time=expiry,validUntil=expiry+FIVE))
            self.assertEqual(len(second.orders['carry']),1)
            self.assertFalse(second.orders['combined'])

    def test_only_new_ledger_trades_after_registration_and_charges_fees(self):
        with tempfile.TemporaryDirectory() as path:
            trial = ef.EthTrial(Path(path),T,{'ETH':SPEC})
            trial.check(self.end,[],[],carry=self.last())
            for i in [1,2]:
                trial.observe({'ETH':quote(self.end+i,105)}, {}, self.end+i)
                accounts=trial.snapshot()['accounts']
                self.assertEqual([k for k,a in accounts.items() if a['position']],[] if i==1 else ['carry'])
            p=accounts['carry']['position']
            self.assertTrue(p['detail']['carry'])
            self.assertEqual(p['riskLimit'],.015)
            self.assertLessEqual(p['plannedRisk'],10.50)
            self.assertGreater(accounts['carry']['fees'],0)
            self.assertEqual(p['holdUntil'],self.end+2+1440*MINUTE)
            self.assertEqual(accounts['combined']['signalCount'],0)

    def test_archive_uses_unrounded_settlement_cross_checked_with_public_funding(self):
        from decimal import Decimal
        from abupy_ui.crypto import execution as ex
        raw = np.full((5,481),1234.56)
        coins = {}
        for s in ("BTC","ETH"):
            payments = {i:Decimal(self.fees[s][n]['realizedRate'])*Decimal("1234.56")
                        for n,i in enumerate((0,480))}
            coins[s]=ex.Coin(raw,raw[:4],payments,SPEC)
        w = ex.Market(T-carry.PERIOD,T,T+MINUTE,coins)
        self.assertEqual(carry.historical_gaps(w),{T:10001,T-carry.PERIOD:10001})
        del coins["BTC"].funding[480]
        self.assertNotIn(T,carry.historical_gaps(w))
        first = self.last()
        half = carry.with_risk(first,.0075)
        self.assertIn('0.75%',half['detail']['reason'])
        self.assertEqual(half['decision']['risk'],.0075)
        self.assertEqual(first['decision']['risk'],.015)

    def test_runner_prewarm_fetches_both_slots_and_skips_unavailable_spread_only(self):
        from abupy_ui.crypto.binance_forward import Runner
        from types import SimpleNamespace
        from unittest.mock import patch
        import json
        with tempfile.TemporaryDirectory() as path, \
                patch('abupy_ui.crypto.binance_public.BinancePublicFeed') as feed, \
                patch('abupy_ui.crypto.binance_forward.EnsembleSignals') as model, \
                patch('abupy_ui.crypto.binance_forward.time.time',return_value=(T+1)/1000):
            path=Path(path)
            specs={s:SPEC for s in ('BTC','ETH')}
            (path/'market-specs.json').write_text(json.dumps(specs,default=str))
            model.return_value.training_sha256='mock'
            runner=Runner(path,path/'training.json','unused')
            runner.stop.wait=lambda seconds:runner.stop.set()
            runner.exchange_now=lambda:self.end+5
            feed.return_value.funding_since.return_value=self.fees
            runner.funding_worker()
            start,end=feed.return_value.funding_since.call_args.args
            self.assertLessEqual(start,T-carry.PERIOD)
            self.assertEqual(end,self.end+5)
            runner.packet=dict(end=self.end,specs=specs)
            data=(self.v,None,np.vstack([self.t[0],self.t]))
            model.return_value.generate.return_value=({},None,SimpleNamespace(origin=self.origin),data)
            with patch.object(ef,'latest',return_value=([],[])):
                runner.stop.clear()
                runner.signal_worker()
                self.assertEqual(runner.eth.orders['carry'],[self.last()])
            runner.funding={}
            at=self.end+FIVE
            runner.packet['end']=at
            model.return_value.generate.return_value=({},None,SimpleNamespace(origin=self.origin+FIVE),data)
            with patch.object(ef,'latest',return_value=([signal(at)],[])):
                runner.stop.clear()
                runner.signal_worker()
            self.assertIn("跳过",runner.eth_snapshot()['carryStatus'])
            self.assertTrue(all(orders[0]['source']=='breakout' for orders in runner.eth.orders.values()))
