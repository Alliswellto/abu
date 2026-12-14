"""Offline exit observations and ATR sizing, tested against the repository's ABU."""
import hashlib
import os
from pathlib import Path
import unittest

from abupy_ui.crypto._factor_legacy import HALF_HOUR
from abupy_ui.crypto.native_factors import legacy_job

LEGACY = os.getenv("ABU_LEGACY_PYTHON")
ROOT = Path(__file__).resolve().parents[3]


def bars(prices, width=1):
    return [dict(t=i*HALF_HOUR, end=(i+1)*HALF_HOUR, closed=True,
                 o=c, h=c+width, l=c-width, c=c, v=1) for i, c in enumerate(prices)]


class ExitWorkerTest(unittest.TestCase):
    def test_incomplete_bar_rejected(self):
        from abupy_ui.crypto._exit_legacy import run
        sample = bars([10, 11, 12])
        sample[-1]["closed"] = False
        with self.assertRaises(ValueError):
            run({"series": {"BTC": sample}})

    @unittest.skipUnless(LEGACY, "Set ABU_LEGACY_PYTHON for original ABU integration")
    def test_rolling_extremes_mirrored_short_exposure_and_prefix(self):
        rising = bars(range(100, 135))
        inputs = {"BTC": rising, "prefix": rising[:10], "ETH": bars(range(150, 115, -1)),
                  "quiet": bars([100]*30), "wide": bars([100]*30, 5),
                  "empty": [], "one": rising[:1], "ties": bars([100,110] + [105]*8 + [101])}
        response = legacy_job("_exit_legacy", dict(series=inputs), LEGACY)
        meta = response["runtime"]
        self.assertEqual(meta["xd"], 10)
        for key in ("FactorSellBu/ABuFactorSellBreak.py", "IndicatorBu/ABuNDAtr.py", "BetaBu/ABuAtrPosition.py"):
            path = "abupy/" + key
            self.assertEqual(meta["sources"][path], hashlib.sha256((ROOT/path).read_bytes()).hexdigest())
        data = response["series"]
        expected = [bar["end"] for bar in rising[9:]]
        self.assertEqual(data["BTC"]["short"], expected)
        self.assertEqual(data["ETH"]["long"], expected)
        self.assertEqual(data["BTC"]["long"], [])
        self.assertEqual(data["ETH"]["short"], [])
        self.assertEqual(data["prefix"]["short"], expected[:1])
        self.assertEqual(data["prefix"]["exposure"], data["BTC"]["exposure"][:10])
        self.assertEqual(data["ties"]["long"], [11*HALF_HOUR])  # The oldest low just rolled off.
        self.assertEqual(data["quiet"]["long"], data["quiet"]["short"])
        self.assertEqual(len(data["quiet"]["short"]), 21)
        self.assertEqual(data["one"]["exposure"], [None])
        self.assertEqual(data["empty"], dict(long=[], short=[], exposure=[]))
        self.assertAlmostEqual(data["quiet"]["exposure"][-1], 0.2)
        self.assertAlmostEqual(data["wide"]["exposure"][-1], 0.1/1.5)

    @unittest.skipUnless(LEGACY, "Set ABU_LEGACY_PYTHON for original ABU integration")
    def test_exit_times_and_exposure_at_other_periods(self):
        for minutes in (5, 15, 240):
            period = minutes * 60000
            rows = [dict(bar, t=i * period, end=(i + 1) * period) for i, bar in enumerate(bars(range(100, 125)))]
            data = legacy_job("_exit_legacy", dict(periodMs=period, series={"ETH": rows}), LEGACY)["series"]["ETH"]
            self.assertEqual(data["long"], [])
            self.assertEqual(data["short"], [bar["end"] for bar in rows[9:]])
            self.assertEqual(len(data["exposure"]), len(rows))
            self.assertAlmostEqual(data["exposure"][-1], 0.2)
