import json
import unittest

from abupy_ui.crypto.strategy import analyze, execute_pending


M = 60000
BASE = 1740000000000


def bars(prices, spread=0.25):
    return [
        dict(t=BASE + i * M, end=BASE + (i + 1) * M, closed=True, o=p, c=p, h=p + spread, l=p - spread, v=100)
        for i, p in enumerate(prices)
    ]


def profile_result(data, profile):
    return analyze(data, "1m", market="perp", strategy_profile=profile, trade_after=data[-1]["end"] - M)


class FrozenProfileTests(unittest.TestCase):
    def test_cost_breakout_keeps_baseline_filters_and_adds_slope_and_width(self):
        trend = [100 + i * 0.1 for i in range(60)]
        wide = bars(trend + [107])
        r = profile_result(wide, "cost_breakout")
        self.assertEqual([s["direction"] for s in r["signals"]], ["long"])
        f = r["signals"][0]["factors"]
        self.assertGreater(f["ma60"], f["previousMa60"])
        self.assertAlmostEqual(f["channelWidthPct"], 100 * (106.15 - 103.75) / 105.9)
        wide[-1]["v"] = 20
        self.assertFalse(profile_result(wide, "cost_breakout")["signals"])
        narrow = bars([100 + i * 0.002 for i in range(60)] + [101], spread=0.01)
        self.assertEqual(profile_result(narrow, "baseline")["signals"][0]["direction"], "long")
        self.assertFalse(profile_result(narrow, "cost_breakout")["signals"])

    def test_long_horizon_gate_uses_all_sixty_prior_candles(self):
        # A recent rebound triggers a 20-bar breakout inside a still-falling long trend.
        data = bars([140 - i for i in range(40)] + [85 + 0.4 * i for i in range(20)] + [96])
        self.assertTrue(profile_result(data, "baseline")["signals"])
        self.assertFalse(profile_result(data, "cost_breakout")["signals"])
        for profile in ("cost_breakout", "pullback"):
            self.assertFalse(profile_result(data[1:], profile)["signals"])

    def test_pullback_crosses_in_trend_without_requiring_channel_break(self):
        up = [100 + i * 0.1 for i in range(59)] + [104.85, 106.0]
        for direction, closes in (("long", up), ("short", [220 - p for p in up])):
            with self.subTest(direction=direction):
                data = bars(closes)
                self.assertFalse(profile_result(data, "cost_breakout")["signals"])
                r = profile_result(data, "pullback")
                signal = r["signals"][0]
                self.assertEqual(signal["direction"], direction)
                self.assertIn("previousMa5", signal["factors"])
                self.assertTrue(any("MA5" in reason for reason in signal["reasons"]))
                self.assertFalse(r["fills"])
                data[-1]["v"] = 0
                self.assertFalse(profile_result(data, "pullback")["signals"])

    def test_profiles_are_persistent_and_restart_matches_one_pass(self):
        data = bars([100 + i * 0.1 for i in range(59)] + [104.85, 106.0, 107.0])
        initial = analyze(data[:50], "1m", market="perp", strategy_profile="pullback")
        state = json.loads(json.dumps(initial["state"]))
        r = analyze(data, "1m", market="perp", strategy_profile="pullback", state=state)
        whole = analyze(data, "1m", market="perp", strategy_profile="pullback")
        self.assertEqual(r["metrics"], whole["metrics"])
        self.assertEqual(r["fills"], whole["fills"])
        self.assertEqual(r["fills"][0]["time"], data[-1]["t"])
        with self.assertRaises(ValueError):
            analyze([], "1m", market="perp", state=state, strategy_profile="baseline")
        with self.assertRaises(ValueError):
            analyze([], "1m", strategy_profile="unknown")
        with self.assertRaises(ValueError):
            analyze([], "1m", strategy_profile="pullback", confirm_factors=False)
        legacy = analyze([], "1m")["state"]
        legacy.pop("strategyProfile", None)
        self.assertEqual(analyze(data, "1m", state=legacy)["fills"], analyze(data, "1m")["fills"])

    def test_forward_uses_identical_candidate_conditions_and_fresh_post_signal_quote(self):
        data = bars([100 + i * 0.1 for i in range(59)] + [104.85, 106.0])
        now = data[-1]["end"] + 200
        r = analyze(
            data,
            "1m",
            market="perp",
            strategy_profile="pullback",
            mode="forward",
            now=now,
            trade_after=data[-1]["t"],
        )
        self.assertEqual(r["state"]["pending"]["direction"], "long")
        self.assertFalse(execute_pending(r["state"], 106.3, now - 10, now=now)["fills"])
        self.assertEqual(execute_pending(r["state"], 106.4, now + 30, now=now + 31)["fills"][0]["time"], now + 30)

    def test_equal_width_and_previous_touch_pass_but_new_cross_must_be_strict(self):
        prior = [99.0] * 40 + [100.0] * 20
        on_threshold = bars(prior + [101.0], spread=0.45)
        for profile in ("cost_breakout", "pullback"):
            sig = profile_result(on_threshold, profile)["signals"][0]
            self.assertEqual(sig["direction"], "long")
            self.assertAlmostEqual(sig["factors"]["channelWidthPct"], 0.90)
            self.assertFalse(profile_result(bars(prior + [101.0], spread=0.449), profile)["signals"])
        self.assertFalse(profile_result(bars(prior + [100.0], spread=0.45), "pullback")["signals"])
