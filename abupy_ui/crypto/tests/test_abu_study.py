import hashlib
import json
import unittest
from datetime import date
from unittest.mock import patch

from abupy_ui.crypto import abu_study as study
from abupy_ui.crypto.native_factors import frozen_training


class OriginalStudyTest(unittest.TestCase):
    def test_aggregation_and_partial_period(self):
        rows = [dict(t=i*300000, end=(i+1)*300000, o=10+i, c=11+i, v=2, h=15+i, l=2+i) for i in range(6)]
        self.assertEqual(study.half_hours(rows), [dict(t=0, end=1800000, h=20, l=2, v=12, o=10, c=16, closed=True)])
        with self.assertRaises(ValueError):
            study.half_hours(rows[:-1])

    def test_report_is_reconciled_to_identical_input_and_earlier_labels(self):
        saved = study.REPORTS
        report = json.loads((saved/"abu-study.json").read_text())
        snapshot = json.loads(frozen_training())
        prior = json.loads((saved/"swing-study.json").read_text())
        self.assertEqual(report["planHash"], hashlib.sha256((saved/"abu-plan.md").read_bytes()).hexdigest())
        self.assertEqual(study.render(report), (saved/"abu-study.md").read_text())
        self.assertEqual(snapshot["planHash"], report["planHash"])
        self.assertEqual(snapshot["asOf"], report["windows"][0]["start"])
        self.assertEqual(len(snapshot["history"]), report["windows"][0]["ump"]["trained"])
        self.assertLessEqual(max(t["exitTime"] for t in snapshot["history"]), snapshot["asOf"])
        trained = report["training"]["newLabels"]
        for w in reversed(report["windows"]):
            previous = next(x for x in prior["windows"] if x["start"]==w["start"] and x["symbols"]==w["symbols"])
            self.assertEqual(previous["fingerprints"], w["fingerprints"])
            v = w["variants"]
            self.assertEqual(previous["variants"]["sized"]["closedCurve"], v["previous"]["closedCurve"])
            self.assertEqual(w["ump"]["trained"], trained)
            self.assertLessEqual(w["ump"]["lastLabel"], w["start"])
            self.assertEqual(w["ump"]["candidates"] - w["ump"]["blocked"], v["ump"]["signals"])
            self.assertEqual(v["confirmed"]["signals"], w["ump"]["candidates"])
            self.assertEqual(sum(g["count"] for g in w["ump"]["training"]), trained)
            trained += w["newLabels"]
            m = v["ump"]
            self.assertAlmostEqual(sum(t["netPnl"] for t in m["fills"]), m["netPnl"])
            self.assertEqual(len(m["fills"]), m["trades"])
            for t in m["fills"]:
                self.assertEqual(t["entryTime"] % study.PERIOD, 0)
                self.assertIn("ABU 原版触发", t["reasons"][0])
                self.assertIn("主裁未否决", t["reasons"][-1])
            for control in (w["random"], w["randomFilter"]):
                self.assertEqual(len(control["pnls"]), 100)
                self.assertEqual(control["strictlyBeaten"], sum(m["netPnl"] > n for n in control["pnls"]))
            for metric in list(v.values()) + [w["hold"]]:
                self.assertAlmostEqual(metric["equity"], 700 + metric["netPnl"])

    def test_extra_windows_cannot_reuse_old_data_or_unfinished_days(self):
        with patch.object(study, "load_samples") as loader:
            for extra in (study.REVIEW, (date(2026,12,14), date(2026,12,15)),
                          (date(2026,12,15), date.max), (date(2026,12,16), date(2026,12,15))):
                with self.assertRaises(ValueError):
                    study.run(None, "dummy", extra)
            loader.assert_not_called()

    def test_later_sample_uses_frozen_chart_training_only(self):
        extra = (date(2026, 12, 15), date(2026, 12, 17))
        samples = {"BTC": {}, "ETH": {}}
        with patch.object(study, "datetime") as dt, \
             patch.object(study, "load_samples", return_value=(samples, 1, 2)) as loader, \
             patch.object(study, "validate_sample", return_value=[]), \
             patch.object(study, "half_hours", return_value=[]), \
             patch.object(study, "original", return_value={"runtime": {}, "series": {"0BTC": [], "0ETH": []}}), \
             patch.object(study, "evaluate", return_value=({"start": 1, "end": 2}, [])) as evaluate:
            dt.now.return_value.date.return_value = extra[1]
            report, snapshot = study.run(None, "dummy", extra)
            loader.assert_called_once_with(None, extra, cache_prefix="factor")
            self.assertEqual(evaluate.call_args.args[5], json.loads(frozen_training())["history"])
            self.assertEqual(report["training"]["trained"], 158)
            self.assertIsNone(snapshot)
