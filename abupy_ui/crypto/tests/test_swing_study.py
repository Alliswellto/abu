import json
import unittest
from datetime import date
from pathlib import Path

from abupy_ui.crypto.dual_strategy import FIVE
from abupy_ui.crypto.swing_study import HOUR, hourly_signals, attach_hourly_atr, validate_sample, run, risk_audit


def fixture():
    rows = []
    for i in range(22*12):
        t = (i+12)*FIVE
        price = 100 + i//12 * .1
        rows.append(dict(t=t, end=t+FIVE, o=price, h=price+1, l=price-1, c=price, v=10, closed=True))
    rows[-13].update(c=104, h=105)
    return rows


class SwingTests(unittest.TestCase):
    def test_strict_breakout_volume_and_previous_hour_range(self):
        rows = fixture()
        end = rows[-13]["end"]
        signals = hourly_signals(rows)
        point, = signals
        self.assertEqual((point["direction"], point["t"], point["time"]), ("long", end-FIVE, end))
        self.assertEqual(point["time"] % HOUR, 0)
        self.assertAlmostEqual(point["hourAtr"], 2)
        self.assertGreater(point["atr"], 2)
        self.assertTrue(point["reasons"])
        self.assertEqual(signals, hourly_signals(rows[:-12]))
        rows[-13]["v"] = 9.99
        self.assertFalse(hourly_signals(rows))
        rows[-13].update(c=rows[-25]["h"], v=11)
        self.assertFalse(hourly_signals(rows))

    def test_short_mirror_and_no_incomplete_or_missing_input(self):
        rows = [dict(b, o=250-b["o"], h=250-b["l"], l=250-b["h"], c=250-b["c"]) for b in fixture()]
        self.assertEqual(hourly_signals(rows)[0]["direction"], "short")
        self.assertFalse(hourly_signals(rows[:-13]))
        for bad in (rows[:3]+rows[4:], rows[:1]+rows, rows[:-13]+[dict(rows[-13], closed=False)]):
            with self.assertRaises(ValueError):
                hourly_signals(bad)

    def test_previous_completed_hour_used_for_five_minute_events(self):
        rows = fixture()
        timestamps = [rows[-13]["end"], rows[-12]["end"]]
        inputs = [dict(time=t, atr=.2) for t in timestamps]
        carried = attach_hourly_atr(rows, inputs)
        self.assertEqual(carried[0]["hourAtr"], 2)
        self.assertGreater(carried[1]["hourAtr"], 2)
        self.assertNotIn("hourAtr", inputs[0])

    def test_wrong_symbol_and_missing_funding_not_accepted(self):
        raw = dict(symbol="BTC", instId="BTC-USDT-SWAP", source="OKX", start=0, end=48*HOUR, bars=[], funding=[])
        with self.assertRaisesRegex(ValueError, "资金费"):
            validate_sample(raw, "BTC", 24*HOUR, 48*HOUR)
        with self.assertRaisesRegex(ValueError, "标的"):
            validate_sample(raw, "ETH", 24*HOUR, 48*HOUR)

    def test_risk_is_relative_to_pre_trade_balance_and_never_censors_losses(self):
        fills = [dict(netPnl=n) for n in (10, -5.325, -6)]
        summary = risk_audit(fills, .75)
        self.assertEqual(summary["breaches"], 1)
        self.assertAlmostEqual(fills[1]["budget"], 5.325)
        self.assertAlmostEqual(fills[2]["budget"], 704.675*.0075)
        self.assertAlmostEqual(summary["maxLossPct"], 600/704.675)
        self.assertEqual(fills[-1]["netPnl"], -6)
        self.assertEqual(risk_audit([], .75)["breaches"], 0)

    def test_review_excludes_previously_available_days_and_incomplete_windows(self):
        for period in ((date(2026,12,14), date(2026,12,15)), (date(2026,12,17), date(2026,12,16)),
                       (date(2110,1,1), date(2110,1,2))):
            with self.assertRaisesRegex(ValueError, "完整"):
                run(extra=period)

    def test_report_reconciles_fills_and_reproduces_both_existing_baselines(self):
        folder = Path(__file__).resolve().parents[1] / "reports"
        report = json.loads((folder / "swing-study.json").read_text())
        previous = json.loads((folder / "cost-study.json").read_text())
        self.assertEqual(len(report["windows"]), 4)
        for i, w in enumerate(report["windows"]):
            self.assertEqual(list(w["variants"]), ["base", "entry", "exit", "both", "sized"])
            if i < 2:
                for k in ("trades","wins","fees","fundingCash","netPnl","maxDrawdownPct"):
                    self.assertEqual(w["variants"]["base"][k], previous["windows"][i]["filtered"][k])
            m = w["variants"]["sized"]
            self.assertAlmostEqual(m["netPnl"], sum(t["netPnl"] for t in m["fills"]))
            self.assertEqual(m["trades"], len(m["fills"]))
            self.assertEqual(m["risk"]["breaches"], sum(t["overBudget"] for t in m["fills"]))
            for t in m["fills"]:
                self.assertLessEqual(t["plannedRisk"], t["budget"] + 1e-8)
                self.assertLessEqual(w["start"], t["entryTime"])
                self.assertLessEqual(t["exitTime"], w["end"])
                self.assertTrue(t["reasons"])
