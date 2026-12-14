import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from abupy_ui.crypto import dual_gate as gate
from abupy_ui.crypto.evaluate_dual import select


def metrics(wins=98, n=100):
    return gate.summarize(dict(trades=n, wins=wins, netPnl=30, grossProfit=40,
                               grossLoss=10, maxDrawdownPct=4))


def side(ok):
    return dict(passed=True, selection=metrics(), calibration=metrics(), validation=metrics() if ok else metrics(89),
                portfolioSide=metrics(), policy={"kind":"score","threshold":2}, reason="通过" if ok else "观望")


class DualGateTests(unittest.TestCase):
    def test_target_requires_support_and_lower_bound_after_costs(self):
        self.assertIsNone(metrics(0,0)["winRate"])
        self.assertFalse(gate.passed(metrics(20,20)))
        self.assertFalse(gate.passed(metrics(90,100)))
        self.assertTrue(gate.passed(metrics(98,100)))
        self.assertFalse(gate.passed(dict(metrics(), netPnl=0)))
        self.assertFalse(gate.passed(dict(metrics(), maxDrawdownPct=17)))

    def test_unsupported_selection_never_reuses_btc_evidence(self):
        with patch.object(gate, "evidence", side_effect=AssertionError("out-of-scope evidence read")):
            result = gate.decision_chart([], ("ETH","okx","perp","5m"))
        self.assertFalse(result["qualification"]["inScope"])
        self.assertIsNone(result["qualification"]["long"]["validation"])
        self.assertEqual(result["signals"], [])

    def test_each_side_gated_separately_after_study_end(self):
        boundary = 1791676800000  # UTC 2026-10-11
        record = dict(asOf="2026-10-11", directions={"long":side(True),"short":side(False)},
                      shared={"netPnl": 1})
        event = dict(time=boundary, direction="long", score=2)
        events = [dict(event,time=boundary-300000), dict(event, direction="short"), event]
        with patch.object(gate, "evidence",return_value=record), patch.object(gate,"signal_candidates",return_value=events):
            result = gate.decision_chart([],gate.SCOPE)
        self.assertTrue(result["qualification"]["long"]["passed"])
        self.assertFalse(result["qualification"]["short"]["passed"])
        self.assertEqual(result["signals"], [dict(event,type="watch")])

    def test_missing_or_wrong_rule_version_abstains(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "proof.json"
            with patch.object(gate, "EVIDENCE", path):
                gate.evidence.cache_clear()
                self.assertIsNone(gate.evidence())
                path.write_text(json.dumps(dict(study=gate.STUDY,scope=gate.SCOPE,asOf="2026-10-11",ruleHash="old")))
                gate.evidence.cache_clear()
                self.assertIsNone(gate.evidence())
        gate.evidence.cache_clear()

    def test_selection_does_not_prefer_a_lucky_tiny_sample(self):
        p = {"kind":"score","threshold":0}
        self.assertEqual(select([(p,metrics(70)),({"kind":"score","threshold":3},metrics(4,4))])[0],p)
