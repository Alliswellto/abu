import json
import unittest

from abupy_ui.crypto import contract_replay as c
from abupy_ui.crypto.dual_strategy import MINUTE
from abupy_ui.crypto.tests.test_contract_replay import T, spec, signal, bars, funding


class ResearchReplayTest(unittest.TestCase):
    def simulate(self, data, payments=None, **kwargs):
        sample = dict(instrument=spec(), bars=data, funding=payments or [])
        market = c._prepare({"BTC": sample}, T, data[-1]["end"])
        return c._replay_prepared(market, {"BTC": [signal()]}, swing=True, risk_pct=.75, **kwargs)["trades"][0]

    def test_earlier_exit_follows_funding_and_precedes_intrabar_stop(self):
        t = T + MINUTE
        data = bars(3)
        data[1].update(o=101, h=102, l=95)
        early = {"BTC": {"long": {T, t}, "short": set()}}
        trade = self.simulate(data, [funding(t, .001)], early_exits=early)
        self.assertLess(trade["fundingCash"], 0)
        self.assertEqual((trade["exitReason"], trade["exitTime"], trade["exitReference"]), ("abu_exit", t, 101))
        self.assertEqual(self.simulate(data)["exitReason"], "stop")
        data[1]["o"] = 95
        self.assertEqual(self.simulate(data, early_exits=early)["exitReason"], "stop_gap")

    def test_exposure_cap_cannot_increase_risk_and_must_be_explicit(self):
        data = bars(3)
        base = self.simulate(data)
        def capped(k):
            return self.simulate(data, exposure_caps={("BTC",T):k})
        small = capped(.2)
        self.assertLess(small["contracts"], base["contracts"])
        self.assertLessEqual(small["quantity"] * small["entryPrice"] + small["entryFee"], 140)
        self.assertEqual(capped(.95)["contracts"], base["contracts"])
        for value in [1.1, 0, None, -1, float("nan")]:
            with self.assertRaises(ValueError):
                capped(value)
        with self.assertRaises(ValueError):
            self.simulate(data, exposure_caps={})


class TimingTest(unittest.TestCase):
    def replay(self, data, events, timing, payments=None, **kwargs):
        sample = dict(instrument=spec(), bars=data, funding=payments or [])
        market = c._prepare({"BTC": sample}, T, data[-1]["end"])
        result = c._replay_prepared(market, {"BTC": events}, timing=timing, **kwargs)
        json.dumps(result, allow_nan=False)
        return result

    def test_touch_half_open_window_and_timeout_from_actual_entry(self):
        for side, key, level in (("long", "h", 100.2), ("short", "l", 99.8)):
            with self.subTest(direction=side):
                data = bars(67)
                event = dict(signal(side=side), level=level)
                data[5][key] = level
                self.assertEqual(self.replay(data, [event], "touch")["trades"], [])
                data[4][key] = level
                entry = T + 4*MINUTE
                payments = [funding(entry, .003), funding(entry+MINUTE, .003)]
                tr, = self.replay(data, [event], "touch", payments, exposure_caps={("BTC", T): .2})["trades"]
                self.assertEqual((tr["signalTime"], tr["entryTime"], tr["entryReference"]), (T, entry, level))
                self.assertEqual((tr["exitTime"], tr["exitReason"]), (entry + 60*MINUTE, "timeout"))
                self.assertEqual([row["fundingTime"] for row in tr["fundingEvents"]], [entry+MINUTE])
                self.assertLessEqual(tr["entryPrice"]*tr["quantity"]+tr["entryFee"], 140)
                self.assertAlmostEqual(abs(tr["targetPrice"]-level), 3)
                self.assertLessEqual(tr["plannedRisk"], 5.25)

    def test_gap_entry_uses_open_both_ways_and_never_backfills_the_trigger(self):
        for side, level, opening in (("long", 101, 102), ("short", 99, 98)):
            data = bars(2)
            data[1].update(o=opening, c=opening, l=opening-.01, h=opening+.01)
            event = dict(signal(side=side), level=level)
            tr, = self.replay(data, [event], "touch")["trades"]
            self.assertEqual((tr["entryReference"], tr["entryTime"]), (opening, T + MINUTE))
            self.assertEqual(tr["exitReason"], "window_end")

    def test_ambiguous_touch_rechecks_both_barriers_stop_first_without_preentry_gap(self):
        data = bars(8)
        data[1].update(h=110, l=90)
        for side, level in (("long", 103), ("short", 97)):
            for mode in ("touch", "runner"):
                event = dict(signal(side=side), level=level)
                tr, = self.replay(data, [event], mode)["trades"]
                self.assertEqual((tr["entryReference"], tr["exitReason"]), (level, "stop"))
                self.assertEqual((tr["exitReference"], tr["exitTime"]), (tr["stopPrice"], T + 2*MINUTE))

    def test_consumes_first_touch_while_busy_or_cooling_down(self):
        events = [dict(signal(), level=100), dict(signal(T+5*MINUTE), level=100.5)]
        data = bars(10)
        data[5]["h"] = data[8]["h"] = 100.5
        data[6]["l"] = 98
        self.assertEqual(len(self.replay(data, events, "touch")["trades"]), 1)
        data[0]["l"] = 98
        result = self.replay(data, events, "touch", cooldown_ms=6*MINUTE)
        self.assertEqual((len(result["trades"]), result["metrics"]["skippedCooldown"]), (1, 1))
        data[5]["h"] = 100.01
        tr = self.replay(data, events, "touch", cooldown_ms=6*MINUTE)["trades"]
        self.assertEqual([f["entryTime"] for f in tr], [T, T+8*MINUTE])

    def test_close_uses_next_open_percentage_floor_and_60_minute_cap(self):
        data = bars(60)
        event = dict(signal(), atr=.02, level=110)
        tr, = self.replay(data, [event], "close")["trades"]
        self.assertEqual((tr["entryReference"], tr["stopPrice"], tr["targetPrice"]), (100, 99.6, 100.8))
        self.assertEqual((tr["exitReason"], tr["exitTime"]), ("timeout", T+60*MINUTE))
        self.assertLessEqual(tr["plannedRisk"], 5.25)
        data[-1]["h"] = 100.8
        hit, = self.replay(data, [event], "close")["trades"]
        self.assertEqual(hit["exitReason"], "target")

    def test_runner_and_position_have_no_target_or_duration_cap(self):
        data = bars(800)
        data[2]["l"] = 99.8
        data[10]["l"] = 80
        event = dict(signal(side="short"), level=99.8)
        for mode, delay in (("runner", 2), ("position", 0)):
            tr, = self.replay(data, [event], mode)["trades"]
            self.assertEqual(tr["entryTime"], T + delay*MINUTE)
            self.assertIsNone(tr["targetPrice"])
            self.assertEqual(tr["stopPrice"], tr["entryReference"] + 2)
            self.assertEqual((tr["exitTime"], tr["exitReason"]), (data[-1]["end"], "window_end"))

    def test_early_exit_priorities_across_timings(self):
        for mode in ("touch", "close", "position", "runner"):
            data = bars(20)
            data[2]["h"] = 100.2
            data[15].update(o=101, h=101, l=95)
            t = T + 15*MINUTE
            early = {"BTC": {"long": {T, T+2*MINUTE, t}, "short": {T + 4*MINUTE}}}
            events = [dict(signal(), level=100.2)]
            # On the open-entry paths, a valid early exit can act from minute one.
            if mode in ("close", "position"):
                early["BTC"]["long"].remove(T+2*MINUTE)
            tr, = self.replay(data, events, mode, [funding(t, .001)], early_exits=early)["trades"]
            self.assertLess(tr["fundingCash"], 0)
            self.assertEqual((tr["exitTime"], tr["exitReason"], tr["exitReference"]), (t, "abu_exit", 101))
            data[15]["o"] = 95
            gap, = self.replay(data, events, mode, early_exits=early)["trades"]
            self.assertEqual(gap["exitReason"], "stop_gap")

    def test_open_gap_has_priority_over_other_intraminute_touch(self):
        data = bars(3)
        data[0]["h"] = 101
        samples = {s: dict(instrument=spec(s), bars=data, funding=[]) for s in ("BTC", "ETH")}
        events = {"BTC": [dict(signal(score=3), level=101)], "ETH": [dict(signal(score=1), level=100)]}
        market = c._prepare(samples, T, data[-1]["end"])
        tr, = c._replay_prepared(market, events, timing="touch")["trades"]
        self.assertEqual(tr["symbol"], "ETH")

    def test_invalid_controls_do_not_default_to_entry(self):
        with self.assertRaises(ValueError):
            self.replay(bars(1), [signal()], "unknown")
        for level in (None, -1, 0, float("nan"), float("inf")):
            with self.subTest(level=level), self.assertRaises(ValueError):
                self.replay(bars(1), [dict(signal(), level=level)], "touch")
