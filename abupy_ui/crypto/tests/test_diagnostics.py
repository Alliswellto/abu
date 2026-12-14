import unittest
from unittest.mock import patch

from abupy_ui.crypto.analysis import AnalysisService
from abupy_ui.crypto.dual_gate import SCOPE
from abupy_ui.crypto.tests.test_dual_strategy import trend, mirror


def review(bars, key=SCOPE):
    with patch("abupy_ui.crypto.analysis.fetch_candles", return_value={"bars": bars, "currency": "USDT"}):
        return AnalysisService().chart(*key, "dual90")


class DiagnosticTests(unittest.TestCase):
    def test_filtered_points_never_become_recommendations(self):
        bars = trend()
        for side, data in (("long", bars), ("short", [mirror(b) for b in bars])):
            result = review(data)
            point, = result["diagnostics"]
            self.assertEqual((point["type"], point["direction"], point["score"]), ("blocked", side, 3))
            self.assertEqual(point["time"], data[-1]["end"])
            self.assertTrue(point["policyPassed"])
            self.assertTrue(point["blockedReasons"])
            self.assertTrue(any("MA60" in r for r in point["reasons"]))
            self.assertFalse(result["signals"])
            self.assertEqual(result["latest"]["direction"], "neutral")

    def test_no_leak_across_scopes_or_open_bars_or_missing_evidence(self):
        bars = trend()
        self.assertFalse(review(bars, ("ETH", *SCOPE[1:]))["diagnostics"])
        self.assertFalse(review(bars[:-1]+[dict(bars[-1], closed=False)])["diagnostics"])
        with patch("abupy_ui.crypto.dual_gate.evidence", return_value=None):
            self.assertFalse(review(bars)["diagnostics"])

    def test_score_rejection_is_distinct_from_direction_rejection(self):
        bars = [mirror(b) for b in trend()]
        bars[-1].update(v=1, l=109)
        point, = review(bars)["diagnostics"]
        self.assertFalse(point["policyPassed"])
        self.assertEqual(len(point["blockedReasons"]), 2)
        self.assertIn("评分", point["blockedReasons"][0])
