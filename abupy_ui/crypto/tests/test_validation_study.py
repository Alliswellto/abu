import json
import unittest

from abupy_ui.crypto import validation_study as report
from abupy_ui.crypto.abu_study import REPORTS


def read(name):
    return json.loads((REPORTS / (name+"-study.json")).read_text())


class CrossMarketTests(unittest.TestCase):
    def test_generated_summary_matches_the_per_trade_archive(self):
        data = read("validation")
        self.assertEqual(len(data["windows"]),12)
        self.assertEqual(data["venue"],"multi")
        self.assertEqual(report.render(data,read("timing"),read("trend")),
                         (REPORTS/"timing-study.md").read_text())
        for w in data["windows"]:
            self.assertEqual(set(w["variants"]),{"regime","channel"})
            for m in w["variants"].values():
                self.assertAlmostEqual(sum(t["netPnl"] for t in m["fills"]),m["netPnl"])
                self.assertEqual(len(m["fills"]),m["trades"])
                self.assertAlmostEqual(m["equity"],700 + m["netPnl"])
                self.assertAlmostEqual(m["withoutBest"],m["netPnl"]-max([0]+[t["netPnl"] for t in m["fills"]]))
                self.assertEqual(m["closedCurve"][0],[w["start"],700])
                self.assertAlmostEqual(m["closedCurve"][-1][1],m["equity"],places=5)
                previous = w["start"]
                for fill in m["fills"]:
                    self.assertTrue(w["start"] <= fill["signalTime"] <= fill["entryTime"] < fill["signalTime"]+300000)
                    self.assertTrue(previous <= fill["entryTime"] <= fill["exitTime"] <= w["end"])
                    self.assertIsNone(fill["targetPrice"])
                    previous = fill["exitTime"]

    def test_entry_cost_and_size_are_not_waived_for_small_binance_accounts(self):
        from abupy_ui.crypto.tests.test_contract_replay import bars, run, spec
        self.assertEqual(run(bars(3), definition=spec(minNotional="701"))["metrics"]["trades"],0)
        self.assertEqual(run(bars(3), definition=spec(minNotional="20"))["metrics"]["trades"],1)

    def test_disjoint_windows_are_rejected(self):
        with self.assertRaises(ValueError):
            report.comparison(dict(start=1,end=3),dict(start=2,end=3),"OKX","test","")
