"""Closed-bar and account invariants for ETH frequency research."""
import unittest
from types import SimpleNamespace

import numpy as np

from abupy_ui.crypto import eth_turnover_study as study
from abupy_ui.crypto.timing import MINUTE, FIVE


class TurnoverTests(unittest.TestCase):
    def bars(self):
        n=288*9
        c=np.full(n,100.)
        v=np.array([c+1,c-1,c,np.ones(n),c,c])
        trend=np.repeat([[100.],[1.]],n//3,axis=1)
        w=SimpleNamespace(origin=0,start=288*8*FIVE,end=n*FIVE)
        return w,v,trend

    def test_weekly_uses_only_delayed_trend_and_delays_scheduled_entry(self):
        w,v,t=self.bars()
        k=w.start//FIVE
        v[0,k:]=110.
        v[2,k:]=109.
        v[5,k:]=105.
        v[2,k-288:k-280]=110.
        e=study.restart(w,v,t,5)
        self.assertEqual(len(e),1)
        self.assertEqual(e[0]['time'],w.start+2*FIVE)
        self.assertEqual(e[0]['marketAt'],w.start+2*FIVE+MINUTE)
        self.assertEqual(study.restart(w,v,t,15)[0]['time'],w.start+4*FIVE)
        v[2,k-288:k-280]=100.
        self.assertFalse(study.restart(w,v,t,5))

    def test_session_waits_for_first_hour_and_does_not_use_future_bars(self):
        w,v,t=self.bars()
        k=w.start//FIVE
        v[2,k+11:]=102.
        v[0,k+11:]=102.
        v[5,k+11:]=101.
        v[2,k+12:]=104.
        v[0,k+12:]=105.
        e=study.session(w,v,t,5)[0]
        self.assertEqual(e['time'],w.start+13*FIVE)
        self.assertNotIn('marketAt',e)
        self.assertEqual(e['level'],105.)
        v[:,k+13:]=500
        self.assertEqual(study.session(w,v,t,5)[0],e)
