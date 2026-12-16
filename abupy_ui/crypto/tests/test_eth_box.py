"""Synthetic execution windows for the ETH consolidation study."""
import math
import unittest
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import eth_box_study as box
from abupy_ui.crypto import execution as ex, monthly
from abupy_ui.crypto.timing import MINUTE as M


def event(i, source="breakout", side="long"):
    return dict(time=i*M, direction=side, price=100., level=100., atr=1., obstacle=False,
                source=source, score=2 if source == "breakout" else 1)


class BoxStudyTests(unittest.TestCase):
    def setUp(self):
        bars = np.repeat(np.array([[100.], [100.1], [99.9], [100.], [1.]]), 1440, axis=1)
        self.w = ex.Market(0,0,1440*M,{"ETH":ex.Coin(
            bars, bars[:4].copy(), {480:D(0),960:D(0)},
            dict(unit=D(1),tickSz=D(".01"),minSz=D(".001"),lotSz=D(".001")))})

    def test_hits_not_known_before_close_and_stale_or_opposite_do_not_count(self):
        events = [event(5), event(10), event(15), event(250), event(255), event(15,side="short")]
        tagged = box.tag(self.w, events, [event(10,"box")])
        self.assertEqual([e["same"] for e in tagged],[False,True,False,False,False,False])
        self.assertEqual([e["recent"] for e in tagged],[False,False,True,True,False,False])
        self.assertNotIn("recent",events[0])
        self.w.coins["ETH"].bars[1,10:15] = 99.
        tagged = box.tag(self.w, events, [event(10,"box")])
        self.assertTrue(tagged[1]["same"])
        self.assertFalse(tagged[2]["recent"])

    def test_rolling_decision_excludes_current_exit_and_expired_samples(self):
        day = monthly.DAY
        now = 500*day
        closed = [dict(exit=now-i*day,accountPct=-1.) for i in range(1,7)]
        others = [dict(exit=now-i*day,accountPct=90.) for i in (-1,0,366)]
        self.assertEqual(box.past(now,closed[:5]+others,365),(5,None))
        n,growth = box.past(now,closed+others,365)
        self.assertEqual(n,6)
        self.assertAlmostEqual(growth,100*(.99**6-1))
        self.assertIsNone(box.past(now,closed+others,5)[1])

    def test_gate_requires_profit_after_dropping_three_winners(self):
        history = [dict(exit=i*M,accountPct=p) for i,p in enumerate([4,4,4,-1,-1,-1])]
        self.assertLess(box.past(10*M,history,365,trim=3)[1],0)
        self.assertGreater(box.past(10*M,history,365)[1],0)
        self.assertEqual(box.past(10*M,history[:4],365,trim=3)[1],None)

    def test_priority_and_risk_reduction_do_not_change_price_or_side(self):
        original = event(10)
        extra = event(10,"box")
        core = box.tag(self.w,[original],[extra])
        self.assertEqual(box.combine(core,[extra]),core)
        a = box.run(self.w,"base","mid",core)["trades"][0]
        b = box.run(self.w,"base","fixed",core)["trades"][0]
        for k in ("direction","entry","exit","price","target","stop"):
            self.assertEqual(a[k],b[k])
        self.assertEqual((a["capPct"],b["capPct"]),(3.,1.5))
        self.assertLess(b["q"],a["q"])
        self.assertEqual(box.run(self.w,"base","adaptive",core)["lowerN"],0)

    def test_overlapping_orders_are_categorized_once_at_actual_entry(self):
        base = [dict(entry=100*M,exit=150*M,direction="long")]
        candidates = [dict(entry=i*M,direction="long",net=1,fees=.1,funded=-.01,slip=.05)
                      for i in (99,100,101,150,209,210)]
        groups = box.overlap(candidates,base)
        self.assertEqual(sum(t["n"] for t in groups),6)
        self.assertEqual({t["key"]:t["n"] for t in groups if t["n"]},
                         dict(free=2,same=1,held=1,cooldown=2))
        self.assertAlmostEqual(math.fsum(t["gross"]for t in groups),6*1.16)

    def test_width_uses_range_before_move_and_cost_floor(self):
        e = dict(event(10,"box","short"),upper=101.,lower=99.)
        self.assertEqual(box.structure("width",e,100.),(D("102"),D("98")))
        self.assertEqual(box.structure("edge",e,100.),(D("100.9"),D("99.1")))

    def test_missed_matches_signals_and_uses_hit_for_busy_and_cooldown(self):
        def trade(hit,source="breakout"):
            return dict(signal=(hit-1)*M,hit=hit*M,entry=(hit+1)*M,exit=(hit+10)*M,
                        source=source,net=2,direction="long")
        active = trade(100,"box")
        later = trade(180)
        base = [trade(i) for i in (101,109,110,169,170,180)]
        conflicts = box.missed(base, [active,later])
        self.assertEqual([reason for _,_,reason in conflicts],
                         ["持仓中","持仓中","冷却中","冷却中","未匹配占用"])
        self.assertEqual(conflicts[0][1],active)
        self.assertIsNone(conflicts[-1][1])
        self.assertEqual(box.missed([trade(100)],[dict(active,signal=95*M)])[0][2],"等待成交")

    def test_adaptive_reduces_only_overlap_when_shadow_exits_are_negative(self):
        history = [dict(exit=i*M,accountPct=-1.) for i in range(1,7)]
        core = box.tag(self.w,[event(10)],[event(10,"box")])
        a = box.run(self.w,"base","adaptive",core,history)["trades"][0]
        self.assertEqual((a["capPct"],a["lookbackCount"],a["reduced"]),(1.5,6,True))
        plain = box.tag(self.w,[event(10)],[])
        self.assertEqual(box.run(self.w,"base","adaptive",plain,history)["lowerN"],0)
        self.assertEqual(box.run(self.w,"base","adaptive",core,history[:5])["lowerN"],0)

    def test_box_confirmation_is_directional_and_uses_only_closed_touches(self):
        boxes = [event(i,"box") for i in (10,70,75,320)]
        candidates = dict(flat=[event(10),event(10),event(70)],scaled=[event(70),event(75)],
                          adaptive=[event(75,side="short")])
        result = box.qualify(self.w,boxes,candidates)
        self.assertEqual([e["votes"] for e in result],[1,2,1,0])
        self.assertEqual([e["repeat"] for e in result],[False,False,True,False])
        self.assertNotIn("repeat",boxes[0])

    def test_equal_risk_control_actually_uses_core_exit_and_budget(self):
        e = event(10,"box")
        a = box.run(self.w,"base","parity",[e])["trades"][0]
        b = box.run(self.w,"base","mixed",[e])["trades"][0]
        self.assertEqual((a["capPct"],b["capPct"]),(3.,1.5))
        self.assertGreater(a["target"],b["target"])
        self.assertNotIn("1.5%",a["explanation"])
