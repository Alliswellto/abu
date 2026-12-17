"""Offline checks for the ETH-only forward comparison."""
import json
from decimal import Decimal as D
from pathlib import Path
import tempfile
import unittest

import numpy as np

from abupy_ui.crypto import eth_forward as ef, execution as ex
from abupy_ui.crypto.timing import FIVE, MINUTE
from abupy_ui.crypto.tests.test_binance_paper_account import SPEC, T, quote


def signal(stamp=T, **extra):
    return dict(dict(time=stamp, level=100., direction='long', price=99., atr=1., score=2,
                     source='breakout', obstacle=True, barrier=101., same=True, recent=False,
                     overlap=True), **extra)


class EthTrialTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.trial = ef.EthTrial(self.path, T-100, {'BTC':SPEC, 'ETH':SPEC})

    def tick(self, stamp, px=100, funding=None):
        self.trial.observe({'ETH':quote(stamp,px),'BTC':quote(stamp,500)},funding or {},stamp)
        return self.trial.snapshot()['accounts']

    def test_same_quotes_independent_wallets_correct_quantities_and_next_minute_stop(self):
        self.trial.check(T,[signal()],[])
        a = self.tick(T+1)
        for item in a.values():
            self.assertEqual(item['equity'],700)
            self.assertFalse(item['position'])
        opened = self.tick(T+2)
        self.assertEqual(len(opened),7)
        for item in opened.values():
            self.assertEqual(item['position']['symbol'],'ETH')
            self.assertEqual(item['position']['target'],103.)
            self.assertLessEqual(item['margin'],175)
        self.assertEqual(len(self.tick(T+3,104)['mid']['fills']),1)
        a = self.tick(T+MINUTE,104)
        for key,part in [('mid',2),('adaptive',2),('cross',1),('regime',2),('combined',1),('carry',1),('runner',1)]:
            p = a[key]['position']
            self.assertAlmostEqual(p['reductions'][0]['quantity'],
                                   float(ex._cut_quantity(D(str(p['initialQuantity'])),D('.001'),part)))
            self.assertTrue(p['detail']['reason'])
        self.assertTrue(self.tick(T+MINUTE+10,99)['mid']['position'])
        a = self.tick(T+2*MINUTE,99)
        self.assertNotEqual(a['cross']['equity'],a['mid']['equity'])
        self.assertEqual(a['mid']['trades'][0]['exitReason'],'floor')
        self.assertEqual(a['adaptive']['equity'],a['mid']['equity'])

    def test_runner_changes_only_the_first_cut_for_a_clear_breakout(self):
        self.trial.check(T,[signal(obstacle=False)],[])
        self.tick(T+1)
        initial = self.tick(T+2)
        core,runner = [initial[k]['position'] for k in ('combined','runner')]
        for field in ('entryTime','entryPrice','initialQuantity','target','initialStop','riskLimit','holdUntil'):
            self.assertEqual(core[field],runner[field])
        self.assertEqual(runner['target'],103.75)
        self.assertIn("先平四分之一",runner['detail']['reason'])
        self.assertIn("先平一半",core['detail']['reason'])
        parts=self.tick(T+MINUTE,104)
        for key,quarter in [('combined',2),('runner',1)]:
            p=parts[key]['position']
            expected=ex._cut_quantity(D(str(p['initialQuantity'])),SPEC['lotSz'],quarter)
            self.assertEqual(p['reductions'][0]['quantity'],float(expected))
        closed=self.tick(T+1440*MINUTE+3,110)
        self.assertGreater(closed['runner']['net'],closed['combined']['net'])
        self.assertEqual(closed['runner']['trades'][0]['exitReason'],'timeout')
        self.assertEqual(closed['carry']['net'],closed['combined']['net'])

    def test_runner_keeps_flush_and_adaptive_limits(self):
        from abupy_ui.crypto import eth_forward_study as study
        prev=[dict(exit=T-i,accountPct=-1,overlap=True) for i in range(1,7)]
        books=study.order_books([signal(obstacle=False)],[signal(T+FIVE,source="flush")],prev,runner=True)
        self.assertEqual(books['runner'][1],books['combined'][1])
        self.assertEqual(books['runner'][0]['decision']['risk'],.015)
        self.assertEqual(books['runner'][0]['decision']['quarters'],1)
        self.assertEqual(books['combined'][0]['decision']['quarters'],2)
        self.assertNotIn('runner',study.order_books([],[],[]))

    def test_duplicate_check_restart_and_stale_plan(self):
        self.trial.check(T,[signal()],[])
        self.trial.check(T,[signal()],[])
        self.tick(T+1)
        self.assertEqual(self.trial.snapshot()['checks'],1)
        self.trial = ef.EthTrial(self.path,T+2,{'ETH':SPEC})
        self.assertEqual(self.trial.snapshot()['checks'],1)
        self.trial.check(T,[signal()],[])
        self.assertFalse(self.tick(T+3)['mid']['fills'])
        self.trial.check(T+FIVE,[signal(T+FIVE,obstacle=False)],[])
        self.tick(T+FIVE+1)
        p=self.tick(T+FIVE+2)['mid']['position']
        self.assertEqual(p['target'],103.75)
        self.trial = ef.EthTrial(self.path,T+FIVE+3,{'ETH':SPEC})
        self.assertEqual(self.tick(T+FIVE+4)['mid']['position']['entryTime'],T+FIVE+2)
        json.dumps(self.trial.snapshot(),allow_nan=False)

    def test_flush_opens_only_opted_in_ledgers_and_core_takes_priority(self):
        flush=signal(source='flush',score=1)
        self.trial.check(T,[],[flush])
        self.tick(T+1)
        a=self.tick(T+2)
        self.assertEqual([k for k,v in a.items() if v['position']],['combined','runner','carry','regime'])
        self.assertEqual(a['regime']['position']['riskLimit'],.015)
        self.assertEqual(a['regime']['position']['holdUntil'],T+2+72*60*MINUTE)
        self.assertEqual(ef.plans([signal()],[flush],[])['regime'][0]['source'],'breakout')

    def test_adaptive_requires_six_strictly_prior_overlapping_closed_trades(self):
        history=[dict(exitTime=T-i,initialEquity=700,netPnl=-7,detail=dict(overlap=True)) for i in range(6)]
        self.assertEqual(ef.plans([signal()],[],history)['adaptive'][0]['decision']['risk'],.03)
        history.append(dict(history[0],exitTime=T-10))
        plans=ef.plans([signal()],[],history)
        self.assertEqual(plans['adaptive'][0]['decision']['risk'],.015)
        self.assertEqual(plans['mid'][0]['decision']['risk'],.03)
        self.assertEqual(plans['combined'][0]['decision']['risk'],.015)
        self.assertEqual(plans['combined'][0]['decision']['quarters'],1)
        history[-1]['detail']={'overlap':False}
        self.assertEqual(ef.plans([signal()],[],history)['adaptive'][0]['decision']['risk'],.03)

    def test_latest_uses_each_complete_5m_boundary_but_no_unfinished_15m(self):
        for n in (700,701,702):
            c=np.full(n,100.);c[-20:]=104.
            volume=np.ones(n);volume[-20:]=10.
            v=np.array([c+.5,c-.5,c,volume,c-1,c])
            slow=np.repeat(np.array([[90.],[.2]]),n//3,axis=1)
            raw=np.repeat(np.array([c,c+.5,c-.5,c,volume]),5,axis=1)
            market=ex.Market(0,0,n*FIVE+MINUTE,{'ETH':ex.Coin(raw,raw[:4],{},SPEC)})
            core,extra=ef.latest(market,v,slow,n*FIVE)
            self.assertEqual(len(core),1)
            self.assertEqual(core[0]['time'],n*FIVE)
            self.assertTrue(core[0]['same'])
            self.assertFalse(extra)
            self.assertEqual(slow.shape[1],n//3)

    def test_oversized_flush_is_rejected_on_the_actual_executable_quote(self):
        flush=signal(source="flush",score=1,level=110.,atr=2.8)
        self.trial.check(T,[],[flush])
        self.tick(T+1,110)
        # Force a smaller executable reference in a unit-level sizing check.
        self.assertFalse(ef.safe_flush(flush,100.))
        self.assertTrue(ef.safe_flush(flush,110.))
        self.assertFalse(ef.safe_flush(dict(flush,level=100.),110.))

    def test_runner_uses_same_quote_and_separate_eth_view(self):
        from abupy_ui.crypto.binance_forward import Runner
        from unittest.mock import patch
        fields = {s:{k:str(v) for k,v in SPEC.items()} for s in ("BTC","ETH")}
        (self.path/"market-specs.json").write_text(json.dumps(fields))
        with patch("abupy_ui.crypto.binance_public.BinancePublicFeed") as feed, \
                patch("abupy_ui.crypto.binance_forward.EnsembleSignals") as model:
            model.return_value.training_sha256="mock"
            runner=Runner(self.path,self.path/"training.json","unused")
            stamp=runner.session_start+100
            feed.return_value.quote_snapshot.return_value=dict(now=stamp,quotes={
                "ETH":quote(stamp),"BTC":quote(stamp,500)})
            runner.stop.wait=lambda seconds:runner.stop.set()
            runner.quote_worker()
            feed.return_value.quote_snapshot.assert_called_once()
            self.assertEqual(runner.snapshot()["policy"],"noG")
            new=runner.eth_snapshot()
            self.assertEqual(new["lastMarketAt"],stamp)
            self.assertTrue(all(a["updatedAt"]==stamp for a in new["accounts"].values()))
            self.assertTrue((self.path/"eth-v1"/"status.json").is_file())
            self.assertNotIn("accounts",runner.snapshot())

    def test_replay_uses_forward_settings_and_keeps_core_priority(self):
        from abupy_ui.crypto import eth_forward_study as study
        history=[dict(exit=T-i,accountPct=-1,overlap=True) for i in range(1,7)]
        extra=[signal(source="flush"),signal(T+FIVE,source="flush")]
        books=study.order_books([signal()],extra,history)
        self.assertEqual(len(books['regime']),2)
        self.assertEqual(len(books['mid']),1)
        self.assertEqual(books['regime'][0]['source'],'breakout')
        self.assertEqual(study.policy('ETH',books['cross'][0])[1].quarters,1)
        self.assertEqual(study.policy('ETH',books['cross'][0])[2],D('.03'))
        self.assertEqual(study.policy('ETH',books['combined'][0])[2],D('.015'))
        self.assertEqual(study.policy('ETH',books['combined'][0])[1].quarters,1)
        self.assertEqual(study.policy('ETH',books['combined'][1])[0],72*60)
