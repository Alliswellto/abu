import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from abupy_ui.crypto import flow_study as flow
from abupy_ui.crypto.tests.test_contract_replay import MINUTE, T, bars
from abupy_ui.crypto.tests.test_entry_points import fixtures, pair


class TradeFlowTest(unittest.TestCase):
    def test_closed_prefix_counts_and_signed_share(self):
        data = [dict(b, buy=8, count=7) for b in bars(66)]
        peer = [dict(b, buy=3, count=9) for b in bars(66)]
        at = T+65*MINUTE
        a, b = flow.transaction_features(data, peer, at, 1)
        self.assertAlmostEqual(a[1], .6)
        self.assertAlmostEqual(a[4], -.4)
        self.assertAlmostEqual(a[5], 1)
        self.assertEqual(b,[0,1,1])
        data[-1].update(buy=0, c=200, v=1000, count=20, closed=False)
        peer[-1]["buy"] = 0
        self.assertEqual(flow.transaction_features(data, peer, at, 1), (a,b))
        data[64].update(v=0,buy=0,count=0)
        self.assertIsNone(flow.transaction_features(data, peer, at, 1))
        peer[60]["closed"] = False
        with self.assertRaises(ValueError):
            flow.transaction_features(data, peer, at, 1)

    def test_reference_does_not_determine_side_or_bypass_cost_veto(self):
        p = pair(fixtures())
        ref = flow.choose(p,None,"pullback")
        self.assertEqual(ref["direction"], "long")
        self.assertIsNone(flow.decide(p,ref,[-.1,0],None,None))
        sell = flow.decide(p,ref,[.4,.5],[0.1]*6,[1.0]*3)
        self.assertEqual(sell["direction"],"short")
        self.assertIn("反向", sell["reasons"][0])
        self.assertLess(sell["level"], sell["price"])
        self.assertEqual(ref["direction"], "long")

    def test_diagnostics_include_unfilled_opportunities_exclude_short_horizon(self):
        p = pair(fixtures())
        ref = flow.choose(p,None,"pullback")
        t = ref["time"]
        market = SimpleNamespace(end=t + flow.HORIZON)
        candidates = [(p,None,None,None,ref)]
        with patch.object(flow,"trade_outcome",side_effect=[None,2]):
            d = flow.direction_audit(market,"BTC",candidates,dict(price=[-.1,-1],flow=[-2,-1]))
        self.assertEqual((d["count"],d["disagreements"]),(1,1))
        self.assertEqual(d["flow"],2)
        self.assertEqual(d["public"],0)
        with patch.object(flow,"trade_outcome",side_effect=[None,2]):
            r = flow.paired(market,{("BTC",t):ref},{"BTC":[p[1].event]})
        self.assertEqual((r["count"],r["flips"],r["publicMean"],r["delta"]),(1,1,0,2))
        market.end -= MINUTE
        self.assertIsNone(flow.paired(market,{},{"BTC":[ref]})["delta"])
        self.assertEqual(flow.direction_audit(market,"BTC",candidates,{})["count"],0)

    def test_published_study_reconciles_and_training_is_strictly_earlier(self):
        flow.check_plan()
        doc = json.loads((flow.REPORTS/"flow-study.json").read_text())
        self.assertEqual(flow.markdown(doc),(flow.REPORTS/"flow-study.md").read_text())
        self.assertEqual(doc["planHash"],flow.PLAN)
        self.assertFalse(doc["passed"])
        for w in doc["windows"]:
            self.assertLessEqual(w["trainedThrough"],w["start"])
            self.assertLessEqual(w["directionAudit"]["count"], w["observations"])
            self.assertEqual(w["observations"], w["variants"]["public"]["armed"])
            for m in w["variants"].values():
                self.assertLessEqual(m["flips"],m["armed"])
                self.assertLessEqual(m["trades"],m["armed"])
                self.assertAlmostEqual(sum(t["netPnl"] for t in m["fills"]), m["netPnl"])
                self.assertAlmostEqual(m["equity"],700+m["netPnl"])
                for t in m["fills"]:
                    self.assertTrue(w["start"] <= t["signalTime"] <= t["entryTime"] < t["signalTime"]+flow.FIVE)
                    self.assertLessEqual(t["exitTime"],w["end"])
