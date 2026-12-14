"""Validate conditional entry controls against the full minute replay and deterministic draws."""
import json
import random
import statistics
import unittest
from copy import deepcopy
from unittest.mock import patch

from abupy_ui.crypto import contract_replay as engine
from abupy_ui.crypto.dual_strategy import FIVE, MINUTE
from abupy_ui.crypto.entry_control import matched_random
from abupy_ui.crypto.tests.test_contract_replay import T, bars, funding, signal, spec


def prepare(n):
    samples = {s: dict(bars=bars(n), instrument=spec(s), funding=[]) for s in ("BTC", "ETH")}
    return samples


def replay(samples, signals, timing="close"):
    market = engine._prepare(samples, T, samples["BTC"]["bars"][-1]["end"])
    result = engine._replay_prepared(market, signals, swing=True, timing=timing, risk_pct=.75, cooldown_ms=FIVE)
    return market, result


class EntryControlTest(unittest.TestCase):
    def test_random_minute_starts_and_joint_attributes_are_exactly_matched(self):
        samples = prepare(350)
        for i in (0, 65, 130):
            coin = "BTC" if i != 65 else "ETH"
            samples[coin]["bars"][i+1]["h"] = 101
        events = {"BTC": [dict(signal(), level=100.5), dict(signal(T+130*MINUTE), atr=2, level=100.5)],
                  "ETH": [dict(signal(T+65*MINUTE, "short"), level=100.1, atr=.5)]}
        market, result = replay(samples, events, timing="touch")
        original = deepcopy(result)
        state = random.getstate()
        with patch.object(engine, "_enter", wraps=engine._enter) as entries, \
             patch.object(engine, "_replay_prepared", side_effect=AssertionError("Avoid full-market scans")):
            stats = matched_random(market, result)
        self.assertEqual(result, original)
        self.assertEqual(random.getstate(), state)
        self.assertEqual((stats["runs"], stats["seed"], stats["trades"]), (100, 20261214, 3))
        self.assertEqual(len(entries.call_args_list), 300)
        expected = sorted((t["symbol"], t["direction"], t["atr"]/t["entryReference"]) for t in result["trades"])
        for k in range(0, 300, 3):
            group = entries.call_args_list[k:k+3]
            drawn = sorted((c.args[0], c.args[2]["direction"], float(c.args[2]["atr"])/c.args[3]) for c in group)
            for actual, target in zip(drawn, expected):
                self.assertEqual(actual[:2], target[:2])
                self.assertAlmostEqual(actual[2], target[2])
            indices = [(c.args[2]["time"]-market.start)//MINUTE for c in group]
            self.assertGreaterEqual(indices[0], 0)
            self.assertLessEqual(indices[-1]+60, 350)
            self.assertTrue(all(y-x >= 65 for x, y in zip(indices, indices[1:])))
            for c, i in zip(group, indices):
                self.assertEqual(c.args[3], market.markets[c.args[0]][i]["o"])
        self.assertTrue(any(c.args[2]["time"] % FIVE for c in entries.call_args_list))
        self.assertEqual(stats, matched_random(market, result))
        self.assertNotEqual(stats["pnls"], matched_random(market, result, seed=9)["pnls"])

    def test_packed_window_equals_independent_full_replays_including_gaps_funding_and_fees(self):
        # Exactly three valid starts fit, all aligned to the original five-minute API.
        samples = prepare(190)
        for s, series in samples.items():
            series["funding"] = [funding(T+i*MINUTE, .001) for i in (0, 1, 65, 67, 130, 189)]
            series["bars"][1].update(h=110, l=90)
            series["bars"][67].update(o=85, l=84)
            if s == "BTC":
                for b in series["bars"][130:]:
                    b.update(o=200, h=200.01, l=199.99, c=200)
        orders = {"BTC": [signal(), dict(signal(T+130*MINUTE, "short"), atr=3)],
                  "ETH": [dict(signal(T+65*MINUTE), atr=.1)]}
        market, result = replay(samples, orders)
        control = matched_random(market, result, seed=82)
        pnls = []
        for trial in range(100):
            rng = random.Random(82 + trial)
            rng.sample(range(3), 3)
            templates = list(result["trades"])
            rng.shuffle(templates)
            assigned = {"BTC": [], "ETH": []}
            for offset, template in zip((0, 65, 130), templates):
                symbol = template["symbol"]
                price = samples[symbol]["bars"][offset]["o"]
                atr = price*template["atr"]/template["entryReference"]
                assigned[symbol].append(dict(signal(T+offset*MINUTE, template["direction"]), atr=atr, price=price))
            actual = engine._replay_prepared(market, assigned, swing=True, timing="close",
                                             risk_pct=.75, cooldown_ms=FIVE)["metrics"]
            self.assertEqual(actual["trades"], 3)
            pnls.append(actual["netPnl"])
        self.assertEqual(control["pnls"], pnls)
        self.assertEqual(control["positiveCount"], sum(n > 0 for n in pnls))
        self.assertEqual(control["strictlyBeaten"], sum(n < result["metrics"]["netPnl"] for n in pnls))
        self.assertEqual(control["medianPnl"], statistics.median(pnls))
        cuts = statistics.quantiles(pnls, n=10, method="inclusive")
        self.assertEqual((control["p10Pnl"], control["p90Pnl"]), (cuts[0], cuts[-1]))
        json.dumps(control, allow_nan=False)

    def test_no_trades_or_exact_ties_do_not_beat_the_control(self):
        empty = matched_random(*replay(prepare(3), {}))
        self.assertEqual((empty["trades"], empty["positiveCount"], empty["strictlyBeaten"]), (0, 0, 0))
        self.assertEqual(empty["pnls"], [0]*100)
        market, result = replay(prepare(60), {"BTC": [signal()]})
        tied = matched_random(market, result, runs=1)
        self.assertEqual(tied["strictlyBeaten"], 0)
        self.assertEqual(tied["p10Pnl"], result["metrics"]["netPnl"])
        self.assertEqual(tied["p90Pnl"], tied["p10Pnl"])

    def test_impossible_count_or_failed_lot_is_reported_not_resampled(self):
        samples = prepare(124)
        market, result = replay(samples, {"BTC": [signal(), signal(T+65*MINUTE)]})
        self.assertEqual(result["metrics"]["trades"], 2)
        with self.assertRaises(ValueError):
            matched_random(market, result)
        samples = prepare(61)
        samples["BTC"]["bars"][1].update(o=50000, h=50001, l=49999, c=50000)
        market, result = replay(samples, {"BTC": [signal()]})
        with self.assertRaises(ValueError):
            matched_random(market, result, seed=0)
        for kwargs in (dict(runs=0), dict(runs=True), dict(seed=-1), dict(seed=.25)):
            with self.assertRaises(ValueError):
                matched_random(market, result, **kwargs)
        result["metrics"]["trades"] = 0
        with self.assertRaises(ValueError):
            matched_random(market, result)
