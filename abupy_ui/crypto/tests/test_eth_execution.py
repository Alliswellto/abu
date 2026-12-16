"""ETH-only wallets. A signal is identified before changing the execution policy."""
import unittest
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import eth_execution_study as study, execution as ex
from abupy_ui.crypto.timing import MINUTE as M


class ETHExecutionTests(unittest.TestCase):
    def setUp(self):
        self.bars = np.repeat(np.array([[100.], [100.1], [99.9], [100.], [1.]]), 1440, axis=1)
        coin = ex.Coin(self.bars, self.bars[:4].copy(), {480:D(0),960:D(0)},
                       dict(unit=D(1), tickSz=D(".01"), minSz=D(".001"), lotSz=D(".001")))
        self.market = ex.Market(0,0,1440*M,{"ETH":coin})
        self.signal = dict(time=90*M, price=100., level=100., direction="long", atr=1.,
                           score=2, source="breakout")

    def test_pivot_needs_two_fully_closed_right_bars(self):
        self.bars[1,49] = 102.
        event = study.annotate(self.market, self.signal)
        self.assertEqual(event["barrier"],102.)
        self.assertTrue(event["obstacle"])
        self.bars[1,90:] = 107.
        self.assertEqual(study.annotate(self.market,self.signal),event)
        self.assertFalse(study.annotate(self.market,dict(self.signal,time=85*M))["obstacle"])
        self.bars[1,89] = 103.
        self.assertFalse(study.annotate(self.market,self.signal)["obstacle"])

    def test_identical_signal_different_placement_and_exits(self):
        self.bars[1,49] = 102.
        self.bars[2,90:93] = [98.,99.66,99.65]
        e = study.annotate(self.market,self.signal)
        old = study.simulate(self.market,[e],[],"base","base")
        new = study.simulate(self.market,[e],[],"base","joint")
        a,b = old["trades"][0],new["trades"][0]
        self.assertEqual((a["entry"],b["entry"]),(90*M,92*M))
        self.assertEqual((a["target"],b["target"]),(103.,104.16))
        self.assertLess(b["price"],a["price"])
        self.assertAlmostEqual(b["stop"],96.66)
        self.assertLessEqual(b["riskPct"],3.)
        self.assertEqual(study.compare(new,old)["improvedPrice"],1)
        self.assertEqual((new["signals"],new["touches"],new["activeDays"]),(1,1,1))

    def test_space_adjusts_target_without_requiring_a_pullback(self):
        self.bars[1,49] = 102.
        near = study.annotate(self.market, self.signal)
        self.bars[1,49] = 105.
        far = study.annotate(self.market, self.signal)
        def replay(event, key="space"):
            return study.simulate(self.market,[event],[],"base",key)["trades"]
        a,b = replay(near)[0],replay(far)[0]
        self.assertEqual((a["entry"],b["entry"]),(90*M,90*M))
        self.assertEqual((a["target"],b["target"]),(103.,104.5))
        self.assertEqual(a["stop"],b["stop"])
        self.assertIn("前方",a["explanation"])
        self.assertEqual(replay(near,"spaceWait"),[])
        self.assertEqual(replay(far,"spaceWait")[0]["target"],104.5)
        self.assertEqual(study.policy("space")("ETH",dict(near,direction="short"))[1].target_r,D(1))

    def test_supplement_never_replaces_same_time_core(self):
        e = study.annotate(self.market,self.signal)
        more = dict(e,source="recovery",score=1)
        r = study.simulate(self.market,[e],[more],"base","recovery")
        self.assertEqual((r["signals"],r["n"],r["extraN"]),(1,1,0))
        r = study.simulate(self.market,[],[more],"base","recovery")
        self.assertEqual((r["n"],r["extraN"]),(1,1))
        self.assertLessEqual(r["trades"][0]["riskPct"],1.5)
        self.assertIsNone(r["extraW3"])

    def test_expired_retest_does_not_turn_into_a_market_order(self):
        self.bars[1,49]=101.
        self.bars[2,106]=99.
        e = study.annotate(self.market,self.signal)
        r = study.simulate(self.market,[e],[],"base","joint")
        self.assertEqual((r["n"],r["touches"],r["touchDays"],r["activeDays"]),(0,1,1,0))
        self.assertEqual(study.simulate(self.market,[e],[],"nextOpen","joint")["n"],1)

    def test_overlap_includes_displaced_trade_until_both_wallets_are_free(self):
        def order(a,b,pct):
            return dict(entry=a*M,exit=b*M,accountPct=pct)
        ref = [order(0,20,1), order(80,160,5), order(220,225,2)]
        new = [order(0,120,15), order(220,225,3)]
        out = study.episodes(new,ref)
        self.assertEqual((out["groups"],out["start"],out["end"]),(2,0,160*M))
        self.assertAlmostEqual(out["relative"],100*(1.15*1.03/(1.01*1.05*1.02)-1))
        self.assertAlmostEqual(out["withoutBest"],100*(1.03/1.02-1))
        self.assertIsNone(out["withoutThree"])
        self.assertIsNone(study.episodes([],ref)["start"])
        self.assertIsNone(study.episodes([],[])["withoutBest"])

    def test_eth_only_with_side_specific_time_limit(self):
        plan = study.policy("signal")
        self.assertRaises(ValueError,plan,"BTC",self.signal)
        self.assertEqual(plan("ETH",self.signal)[0],1440)
        duration,management,cap = plan("ETH",dict(self.signal,direction="short",source="recovery"))
        self.assertEqual((duration,management.stop_mode,cap),(4320,"signal",D(".015")))

    def test_missing_marks_cannot_be_ignored(self):
        self.market.coins["ETH"].marks[2,92]=np.nan
        r = study.simulate(self.market,[study.annotate(self.market,self.signal)],[],"base","base")
        self.assertIn("unavailable",r)

    def test_monthly_choice_never_reads_current_month_or_partial_month(self):
        calendar = [dict(month=f"2024-{i:02d}",pct=0,dd=1,complete=True) for i in range(1,13)]
        more = [dict(month="2025-01",pct=5,dd=1,complete=False),dict(month="2025-02",pct=5,dd=1,complete=True)]
        runs = {name:{case:dict(months=[dict(m) for m in calendar+more]) for case in study.CASES}
                for name in ("base","entry","target","joint")}
        history = {"dev":dict(results=runs)}
        for series in runs["entry"].values():
            series["months"][0]["pct"] = 10
        for series in runs["target"].values():
            series["months"][-1]["pct"] = 9000
            series["months"][-2]["pct"] = 9000
        self.assertEqual(study.choose(history,"2024-12"),"base")
        self.assertEqual(study.choose(history,"2025-02"),"entry")
        self.assertEqual(study.choose(history,"2025-03"),"target")
        runs["entry"]["allShock"]["months"][0]["dd"]=65
        self.assertEqual(study.choose(history,"2025-02"),"base")

    def test_increased_profit_cannot_override_loss_or_frequency_failures(self):
        base = dict(net=10,dd=2,w5=3,n=10,activeDays=8,liquidations=0)
        def runs(row):
            return {"base":row,"allShock":row}
        results = {"base":runs(base),"joint":runs(dict(base,net=45,dd=3)),
                   "recovery":runs(dict(base,n=11,net=50,extraW3=5))}
        self.assertEqual(study.assess(results)["base"],dict(primary=False,frequency=False))
