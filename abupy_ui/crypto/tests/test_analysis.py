import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from abupy_ui.crypto.analysis import AnalysisService, selection
from abupy_ui.crypto.forward import ForwardTrial

MINUTE = 60000
BASE = 1764000000000


def candles(count=45):
    sample = []
    for i in range(count):
        t = BASE + MINUTE * i
        price = 100 + i / 20
        sample.append(dict(t=t, end=t+MINUTE, o=price, h=price+0.8, l=price-0.2,
                           c=price+0.1, v=10, closed=True))
    sample[-1].update(h=128, c=127, v=25)
    return sample


class AnalysisTests(unittest.TestCase):
    def test_requests_validate_the_pair_and_its_available_intervals(self):
        self.assertEqual(selection({}), ("BTC", "okx", "spot", "1m", "baseline"))
        for invalid in ({"symbol":["INVALID"]}, {"interval":["0m"]}, {"profile":["typo"]}, {"symbol":["BTC","ETH"]},
                        {"venue":["elsewhere"]}, {"symbol":["MU"], "interval":["4h"]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                selection(invalid)
        self.assertEqual(selection({"symbol":["BTW"], "market":["perp"]})[2], "spot")

    def test_history_replay_is_isolated_per_market_and_never_uses_an_open_bar(self):
        bars = candles()
        bars[-1]["closed"] = False
        with patch("abupy_ui.crypto.analysis.fetch_candles",
                   return_value=dict(currency="USDT", source="OKX", bars=bars)) as public:
            svc = AnalysisService()
            for market in ("spot","perp","spot"):
                result = svc.chart("BTC", "okx", market, "1m")
                self.assertFalse(result["signals"])
                self.assertEqual(result["evaluation"]["initial"], 700)
                self.assertEqual(result["evaluation"]["to"], bars[-2]["end"])
            self.assertEqual(public.call_count, 2)
            self.assertEqual(result["latest"]["time"], bars[-2]["end"])

    def test_profiles_have_distinct_replays(self):
        bars = candles(75)
        service = AnalysisService()
        with patch("abupy_ui.crypto.analysis.fetch_candles", return_value=dict(currency="USDT", bars=bars)) as public:
            key = ("BTC", "okx", "perp", "1m")
            for profile in ("baseline", "cost_breakout", "pullback", "baseline"):
                self.assertEqual(service.chart(*key, profile)["profile"], profile)
            public.assert_called_once_with(*key)

    def test_observed_quote_after_signal_fills_once_across_restarts(self):
        bars = candles()
        finish = bars[-1]["end"]
        with tempfile.TemporaryDirectory() as tmp, patch("abupy_ui.crypto.forward._now", return_value=finish-1000):
            path = Path(tmp) / "trial.db"
            trial = ForwardTrial(path)
            self.assertEqual(trial.snapshot()["summary"]["equity"], 700)
            trial.observe(bars, {"price":130, "ts":finish-100}, finish+500)
            self.assertEqual(trial.snapshot()["fills"], [])
            quote = {"price":131, "ts":finish+1000}
            trial.observe(bars, quote, finish+2000)
            second = ForwardTrial(path)
            second.observe(bars, quote, finish+3000)
            state = second.snapshot()
            self.assertEqual(len(state["fills"]), 1)
            self.assertEqual(state["summary"]["tradeCount"], 0)
            self.assertEqual(state["summary"]["position"]["direction"], "long")

    def test_startup_does_not_open_from_preexisting_history(self):
        bars = candles()
        finish = bars[-1]["end"]
        with tempfile.TemporaryDirectory() as tmp, patch("abupy_ui.crypto.forward._now", return_value=finish+1000):
            path = Path(tmp) / "trial.db"
            trial = ForwardTrial(path)
            for offset in (2000, 5000):
                trial.observe(bars, {"price":129, "ts":finish+offset}, finish+offset)
            self.assertEqual(trial.snapshot()["fills"], [])
            self.assertEqual(trial.snapshot()["summary"]["equity"], 700)
