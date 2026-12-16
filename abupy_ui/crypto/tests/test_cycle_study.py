"""The archived study must reconcile, use identical baselines and retain failed years."""
import hashlib
import json
import unittest

from abupy_ui.crypto import cycle_study as study
from abupy_ui.crypto.cycle import COOLDOWN
from abupy_ui.crypto.contract_replay import CYCLE_HOLD
from abupy_ui.crypto.timing import FIVE


class StudyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = json.loads((study.REPORTS/"cycle-study.json").read_bytes())

    def test_plan_coverage_and_summary(self):
        plan = hashlib.sha256((study.REPORTS/"cycle-plan.md").read_bytes()).hexdigest()
        self.assertEqual((self.report["planHash"], plan), (study.PLAN, study.PLAN))
        self.assertEqual(study.markdown(self.report), (study.REPORTS/"cycle-study.md").read_text())
        windows = self.report["windows"]
        self.assertEqual([w["year"] for w in windows], list(study.YEARS))
        self.assertEqual([w["year"] for w in windows if w["passed"] is not None], [2026, 2022])
        self.assertEqual(self.report["passed"], all(w["passed"] for w in windows if w["passed"] is not None))
        self.assertEqual([w["year"] for w in windows if "previousFlow" in w], [2026, 2025])
        for w in windows:
            self.assertEqual(set(w["variants"]), set(study.LABELS) | {"exit"})
            if w["passed"] is not None:
                self.assertEqual(w["passed"], study.qualifies(w["variants"], w["stress"]))
            if w["firstPassed"] is not None:
                self.assertEqual(w["firstPassed"], study.qualifies(w["variants"], w["firstStress"], aligned=False))
        with self.assertRaises(ValueError):
            study.report(windows[:-1])

    def test_no_baseline_if_market_archive_differs(self):
        w = self.report["windows"][0]
        old = json.loads((study.REPORTS/"flow-study.json").read_bytes())
        candidate = dict(w, coverage={})
        candidate.pop("previousFlow")
        self.assertNotIn("previousFlow", study.with_reference(candidate, old))

    def test_trade_accounting_and_entry_clock(self):
        for w in self.report["windows"]:
            for key, row in w["variants"].items():
                with self.subTest(year=w["year"], variant=key):
                    equity = 700
                    last = w["start"]
                    ready = dict.fromkeys(w["symbols"], last)
                    fills = row["fills"]
                    self.assertEqual(row["trades"], len(fills))
                    for trade in fills:
                        side = 1 if trade["direction"] == "long" else -1
                        entry, exit_time, symbol = trade["entryTime"], trade["exitTime"], trade["symbol"]
                        self.assertTrue(last <= entry < exit_time <= w["end"])
                        self.assertLessEqual(exit_time - entry, CYCLE_HOLD)
                        self.assertTrue(0 <= entry - trade["signalTime"] < FIVE)
                        self.assertGreaterEqual(entry, ready[symbol])
                        self.assertLessEqual(trade["plannedRisk"], equity*.0075+1e-8)
                        self.assertTrue(trade["reasons"])
                        # Linear Binance contracts have unit 1. Prices already include adverse slippage.
                        price_pnl = side * trade["contracts"] * (trade["exitPrice"] - trade["entryPrice"])
                        net = price_pnl - trade["fees"] + trade["fundingCash"]
                        self.assertAlmostEqual(net, trade["netPnl"])
                        equity += net
                        last = exit_time
                        ready[symbol] = last + COOLDOWN
                    self.assertAlmostEqual(equity, row["equity"])
                    self.assertAlmostEqual(row["grossPnl"] - row["fees"] - row["slippage"]
                                           + row["fundingCash"], row["netPnl"])
                    best = max([0] + [f["netPnl"] for f in fills])
                    self.assertAlmostEqual(row["withoutBest"], equity - 700 - best)
