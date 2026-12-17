"""Closed-bar ETH paper research. No external data."""
import unittest
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import eth_regime_study as study, execution as ex
from abupy_ui.crypto.timing import FIVE


class ETHRegimeTests(unittest.TestCase):
    def setUp(self):
        self.i = 903
        self.v = np.repeat(np.array([[101.], [99.], [100.], [1.], [100.], [200.]]), 930, axis=1)
        self.t = np.vstack((np.full(310,100.), np.arange(310,dtype=float)))
        j = self.i-1
        self.v[3,j-11:j+1] = 3.
        self.v[0:3,j] = [94.,91.,92.]
        self.v[0:3,j+1] = [95.,92.,93.]
        self.v[4,j:j+2] = 92.5

    def signals(self, lag=5):
        return study.flush_signals(0,self.v,self.t,lag)

    def test_tail_uses_latest_complete_15m_atr_even_if_5m_candle_is_newer(self):
        i = self.i
        event, = study.flush_signals(0, self.v[:,:i+1], self.t[:,:(i+1)//3])
        self.assertEqual(event, dict(time=(i+1)*FIVE,direction="long",source="flush",
                                     level=95.,price=93.,atr=300.,score=1))
        self.t[:,301:] = 10000
        self.v[:,i+1:] = 10000
        self.assertEqual(self.signals()[0], event)

    def test_stress_reference_shift_does_not_delay_the_crossover(self):
        self.assertEqual(len(self.signals()),1)
        self.assertEqual(self.signals(15),[])
        self.v[2,self.i-3]=92
        self.assertEqual(self.signals(15)[0]["time"],(self.i+1)*FIVE)

    def test_hourly_volume_ends_before_crossover_and_excludes_impulse_from_baseline(self):
        self.v[3,self.i-12:self.i]=2
        self.v[3,self.i]=1000
        self.assertEqual(self.signals(),[])
        self.v[3,self.i-12]=2.1
        self.assertEqual(len(self.signals()),1)

    def test_one_signal_per_hour_including_unfilled_attempts(self):
        for i in [self.i+5,self.i+12]:
            self.v[2,i-1:i+1]=[92,93]
            self.v[4,i-1:i+1]=92.5
            self.v[3,i-1]=50
        self.assertEqual([e["time"] for e in self.signals()],[(self.i+1)*FIVE,(self.i+13)*FIVE])

    def test_missing_or_unaligned_history_is_rejected(self):
        for origin,v,t,lag in [(FIVE,self.v,self.t,5),(0,self.v,self.t[:,:10],5),(0,self.v,self.t,0)]:
            with self.assertRaises(ValueError):
                study.flush_signals(origin,v,t,lag)
        self.assertEqual(study.flush_signals(0,self.v[:,:20],self.t[:,:6]),[])

    def test_core_has_priority_and_risk_budget_remains_unchanged(self):
        extra, = self.signals()
        core = dict(extra,source="breakout",obstacle=False,direction="short")
        self.assertEqual(study.combine([core],[extra]),[core])
        plan = study.policy(72)
        hours,settings,risk = plan("ETH",core)
        self.assertEqual((hours,settings.target_r,risk),(4320,D("1.25"),D(".03")))
        hours,settings,risk = plan("ETH",extra)
        self.assertEqual((hours,settings.target_r,risk),(4320,D("1"),D(".015")))
        self.assertEqual(settings,ex.Management(reinvest=True))

    def test_conservative_screen_uses_pre_drop_low_and_requires_atr_room(self):
        i = self.i
        self.t[1,:] = 1.
        self.assertEqual(study.conservative_signals(0,self.v,self.t),[])
        self.v[2,i-50] = 91.
        event, = study.conservative_signals(0,self.v,self.t)
        self.assertTrue(study.distance_ok(event,95.))
        self.assertFalse(study.distance_ok(event,37.50))
        self.t[1,:] = 3.
        self.assertEqual(study.conservative_signals(0,self.v,self.t),[])

    def test_assess_rejects_an_improvement_with_liquidations_or_too_few_extras(self):
        core = dict(net=100.,activeDays=10,n=12,dd=14.)
        r = dict(net=120.,activeDays=14,n=16,dd=14.,liquidations=0,extraN=4,extraW3=3.,
                 compare=dict(episodes=dict(withoutThree=.1)))
        self.assertTrue(study.assess(core,r))
        for change in [dict(liquidations=1),dict(extraN=2),dict(extraW3=0),
                       dict(compare=dict(episodes=dict(withoutThree=None)))]:
            self.assertFalse(study.assess(core,dict(r,**change)))
