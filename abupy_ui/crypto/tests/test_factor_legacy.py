"""The worker stays on the original Python stack; run with ABU_LEGACY_PYTHON to test it."""
import os
from pathlib import Path
import unittest

from abupy_ui.crypto._factor_legacy import run, validate
from abupy_ui.crypto.native_factors import legacy_job

ROOT = Path(__file__).resolve().parents[3]
LEGACY = os.environ.get("ABU_LEGACY_PYTHON")
HALF_HOUR = 1_800_000


def bars(prices):
    return [dict(t=i * HALF_HOUR, end=(i+1) * HALF_HOUR, closed=True,
                 o=c, h=c+1, l=c-1, c=c, v=10) for i, c in enumerate(prices)]


class FactorWorkerTest(unittest.TestCase):
    def test_open_candles_gaps_and_invalid_prices_are_rejected(self):
        data = bars([10, 11, 12])
        validate(data)
        for invalid in ([data[0], data[2]], [data[0], data[0]], [dict(data[0], end=123)],
                        [dict(data[0], closed=False)], [dict(data[0], h=9)],
                        [dict(data[0], c=float("nan"))], [dict(data[0], v=-1)]):
            with self.subTest(rows=invalid), self.assertRaises(ValueError):
                validate(invalid)

    @unittest.skipUnless(LEGACY, "Set ABU_LEGACY_PYTHON for original ABU integration")
    def test_real_abu_triggers_warmup_and_prefix_equivalence(self):
        up = bars([100] * 20 + [102, 100, 97, 105] + [200] * 25)
        inputs = {"up": up, "prefix": up[:21], "down": bars([100]*20 + [98]),
                  "rising": bars(range(100, 150)), "falling": bars(range(150, 100, -1))}
        output = legacy_job("_factor_legacy", dict(series=inputs, xd=20, fast=5, slow=20), LEGACY)
        meta, series = output["runtime"], output["series"]
        self.assertEqual(meta["abupy"], "0.4.0")
        for path in meta["sources"]:
            self.assertTrue(path.startswith("abupy/"))
            self.assertTrue((ROOT / path).is_file())
        self.assertEqual(series["up"][:21], series["prefix"])
        self.assertTrue(series["prefix"][-1]["maCrossLong"])
        self.assertFalse(series["up"][23]["maCrossLong"])  # Native 21-step MA buy cooldown.
        self.assertTrue(series["down"][-1]["maCrossShort"])
        self.assertTrue(series["up"][22]["maCrossShort"])
        for name, trigger in (("rising", "breakLong"), ("falling", "breakShort")):
            rows = series[name]
            self.assertEqual([i for i,r in enumerate(rows) if r[trigger]], [19,40])
            self.assertEqual([r["time"] for r in rows], [b["end"] for b in inputs[name]])
            self.assertIsNone(rows[18]["maSlow"])
            self.assertAlmostEqual(rows[-1]["atr"], 2)
            self.assertAlmostEqual(rows[-1]["macdDif"] - rows[-1]["macdDea"], rows[-1]["macdHist"])
        self.assertEqual(series["rising"][-1]["rsi"], 100)
        self.assertEqual(series["falling"][-1]["rsi"], 0)

    def test_supported_periods_and_closed_bar_boundaries(self):
        for minutes in (5, 15, 30, 60, 240):
            period = minutes * 60000
            rows = [dict(bar, t=i * period, end=(i + 1) * period) for i, bar in enumerate(bars([100,101]))]
            validate(rows, period)
            with self.assertRaises(ValueError):
                validate([dict(rows[0], closed=False)], period)
            with self.assertRaises(ValueError):
                validate([dict(rows[0], t=1, end=period+1)], period)
            if minutes != 30:
                with self.assertRaises(ValueError):
                    validate(rows)
        for period in (60000, 0, True, "300000", None):
            with self.assertRaises(ValueError):
                validate([], period)
        with self.assertRaises(ValueError):
            run({"series": {}, "indicatorsOnly": "false"})

    @unittest.skipUnless(LEGACY, "Set ABU_LEGACY_PYTHON for original ABU integration")
    def test_indicators_only_match_default_original_and_use_requested_period(self):
        prices = [100 + ((i*7)%21)/10 for i in range(65)]
        original = legacy_job("_factor_legacy", {"series": {"BTC": bars(prices)}}, LEGACY)
        columns = ("maFast", "maSlow", "macdDif", "macdDea", "macdHist", "atr", "rsi")
        for minutes in (5, 15, 240):
            period = minutes * 60000
            rows = [dict(bar, t=i * period, end=(i + 1) * period) for i, bar in enumerate(bars(prices))]
            result = legacy_job("_factor_legacy", dict(series={"BTC": rows}, periodMs=period, indicatorsOnly=True), LEGACY)
            expected = [dict({k:row[k] for k in columns}, time=(i+1)*period)
                        for i, row in enumerate(original["series"]["BTC"])]
            self.assertEqual(result["series"]["BTC"], expected)
