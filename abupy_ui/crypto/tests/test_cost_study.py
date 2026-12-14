import json
import unittest
from pathlib import Path
from unittest.mock import patch

from abupy_ui.crypto.contract_replay import contract_portfolio
from abupy_ui.crypto.cost_study import COOLDOWN, HOUR, MIN_ATR, compare, filter_context
from abupy_ui.crypto.dual_strategy import FIVE, MINUTE
from abupy_ui.crypto.tests.test_contract_replay import T, bars, signal, spec


def candles(hours=24):
    rows = []
    for i in range(hours * 12):
        t = HOUR + i * FIVE
        price = 100 + i / 100
        rows.append(dict(t=t, end=t+FIVE, closed=True, o=price, c=price, h=price+0.3, l=price-0.3, v=12))
    return rows


class CostStudyTests(unittest.TestCase):
    def test_lab_report_levels_reconcile_per_window(self):
        path = Path(__file__).resolve().parents[1] / "reports" / "cost-study.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(report["initial"], 700)
        self.assertEqual(report["symbols"], ["BTC", "ETH"])
        self.assertGreaterEqual(len(report["windows"]), 2)
        for window in report["windows"]:
            counts = window["counts"]
            self.assertGreaterEqual(counts["candidates"], counts["atrPassed"])
            self.assertGreaterEqual(counts["atrPassed"], counts["trendPassed"])
            self.assertGreaterEqual(counts["qualifiedSignals"], window["qualified"]["trades"])
            for name in ("baseline", "filtered", "qualified"):
                m = window[name]
                self.assertAlmostEqual(m["equity"], report["initial"] + m["netPnl"])
                for field in ("trades", "wins", "netPnl"):
                    self.assertAlmostEqual(m[field], sum(side[field] for side in m["byDirection"].values()))

    def test_first_complete_hour_and_previous_atr(self):
        data = candles(22)
        ctx = filter_context(data)
        first = HOUR + 21 * HOUR
        self.assertEqual(min(ctx), first)
        self.assertEqual(ctx[first]["hourlyTrend"], "long")
        self.assertAlmostEqual(ctx[first]["atrRatio"], 0.6 / data[250]["c"])
        self.assertTrue(ctx[first]["atrPassed"])
        self.assertEqual(ctx[first+FIVE]["hourlyEnd"], first)
        self.assertEqual(ctx[first+FIVE]["ma5"], ctx[first]["ma5"])
        # The trigger bar's own range and the following incomplete hour are unknown to prior ATR.
        data[252].update(h=4000, l=1, c=50)
        data[-1].update(h=20000, c=20000, closed=False)
        changed = filter_context(data)
        self.assertEqual(changed[first+FIVE], ctx[first+FIVE])
        self.assertNotIn(data[-1]["end"], changed)

    def test_missing_five_minute_bar_resets_confirmation(self):
        data = candles(22)
        data.pop(17)
        self.assertEqual(filter_context(data), {})

    def test_volatility_threshold_inclusive_and_bearish_trend(self):
        data = candles(21)
        for i, bar in enumerate(data):
            price = 100 + (250 - i) / 100
            bar.update(o=price, c=price, h=price+0.225, l=price-0.225)
        last = data[-1]["end"]
        ctx = filter_context(data)[last]
        self.assertEqual(ctx["hourlyTrend"], "short")
        self.assertAlmostEqual(ctx["atrRatio"], MIN_ATR)
        self.assertTrue(ctx["atrPassed"])
        data[-2]["h"] -= 0.001
        self.assertFalse(filter_context(data)[last]["atrPassed"])

    def test_cooldown_applies_after_exit_and_only_to_the_same_symbol(self):
        rows = bars(36)
        rows[4]["l"] = 98
        rows[9]["l"] = 98
        samples = {s: dict(bars=rows, instrument=spec(s), funding=[]) for s in ("BTC","ETH")}
        events = {"BTC": [signal(),signal(T+FIVE),signal(T+FIVE+COOLDOWN)],
                  "ETH": [signal(T+FIVE)]}
        result = contract_portfolio(samples, events, start=T, end=rows[-1]["end"], cooldown_ms=COOLDOWN)
        self.assertEqual([t["symbol"] for t in result["trades"]], ["BTC","ETH","BTC"])
        self.assertEqual(result["metrics"]["skippedCooldown"], 1)

    def test_sampling_rejects_incomplete_settlement_data(self):
        with patch("abupy_ui.crypto.cost_study.evidence", return_value={"asOf":"1970-01-01","directions":{}}):
            with self.assertRaisesRegex(ValueError, "结算"):
                compare({"BTC": dict(symbol="BTC", instId="BTC-USDT-SWAP", start=0, end=48*HOUR,
                                     funding=[], bars=[])},
                        24*HOUR, 48*HOUR)
