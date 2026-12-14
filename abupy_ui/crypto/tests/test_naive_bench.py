import random
import statistics
import unittest
from copy import deepcopy
from unittest.mock import patch

from abupy_ui.crypto import contract_replay as contracts
from abupy_ui.crypto.dual_strategy import MINUTE, FIVE
from abupy_ui.crypto.naive_bench import buy_hold, random_directions, random_filter
from abupy_ui.crypto.tests.test_contract_replay import T, bars, funding, signal, spec


def sample(coin="BTC", n=3, **overrides):
    return dict(bars=bars(n), instrument=spec(coin, **overrides), funding=[])


class BuyHoldTests(unittest.TestCase):
    def test_equal_cash_and_no_reallocation_if_below_minimum(self):
        data = {"ETH": sample("ETH", minSz="20"), "BTC": sample()}
        data["BTC"]["bars"][-1].update(h=110, c=110)
        result = buy_hold(data, T, T+3*MINUTE)
        btc = result["bySymbol"]["BTC"]
        eth = result["bySymbol"]["ETH"]
        self.assertEqual((btc["initial"], eth["initial"]), (350, 350))
        self.assertEqual((btc["contracts"], btc["quantity"]), (17, 3.4))
        self.assertEqual((btc["entryPrice"], btc["exitPrice"]), (100.1, 109.9))
        self.assertEqual((eth["contracts"], eth["equity"], eth["netPnl"]), (0, 350, 0))
        self.assertEqual((result["skippedMinSize"], result["trades"]), (1, 1))
        self.assertEqual((btc["trades"], eth["trades"]), (1, 0))
        self.assertAlmostEqual(result["fees"], .001*3.4*(100.1+109.9))
        self.assertAlmostEqual(result["slippage"], .2*3.4)
        self.assertAlmostEqual(result["netPnl"], (109.9-100.1)*3.4-result["fees"])
        self.assertAlmostEqual(result["equity"], btc["equity"] + eth["equity"])

    def test_single_coin_uses_full_capital_holds_through_swings_and_funding(self):
        data = sample(n=800)
        data["bars"][40].update(h=200, l=1)
        data["bars"][760].update(h=105, c=105)
        data["bars"][-1].update(c=120, h=120)
        end = T + 800*MINUTE
        data["funding"] = [funding(T, 1), funding(T+MINUTE, .01, 98),
                           funding(T+720*MINUTE, -.001, 124), funding(end, 1)]
        result = buy_hold({"BTC": data}, T, end)
        btc = result["bySymbol"]["BTC"]
        self.assertEqual((btc["initial"], btc["quantity"], btc["exitPrice"]), (700, 6.9, 119.9))
        self.assertAlmostEqual(result["fundingCash"], -6.9*(.01*98-.001*124))
        self.assertAlmostEqual(result["netPnl"], (119.9-100.1)*6.9-result["fees"]+result["fundingCash"])

    def test_drawdown_marks_the_combined_account_including_entry_and_final_costs(self):
        data = {s: sample(s) for s in ("BTC","ETH")}
        data["BTC"]["bars"][0].update(h=115, c=115)
        data["ETH"]["bars"][0].update(l=95, c=95)
        data["BTC"]["bars"][1].update(l=70, c=70)
        data["ETH"]["bars"][1].update(h=130, c=130)
        result = buy_hold(data, T, T+3*MINUTE)
        peak = 700 + 3.4*(115+95-2*100.1) - 2*.001*3.4*100.1
        self.assertAlmostEqual(result["maxDrawdownPct"], 100*(peak-result["equity"])/peak)
        self.assertEqual(result, buy_hold(dict(reversed(list(data.items()))), T, T+3*MINUTE))

    def test_settlements_are_marked_once_together_and_opening_is_after_funding(self):
        data = {s: sample(s) for s in ("BTC","ETH")}
        for s in data:
            data[s]["funding"] = [funding(T, .05), funding(T+MINUTE, .01, 90)]
        result = buy_hold(data, T, T+3*MINUTE)
        trough = 700 + 2*3.4*(90-100.1-.001*100.1-.01*90)
        self.assertAlmostEqual(result["maxDrawdownPct"], 100*(700-trough)/700)

    def test_hold_rejects_bad_windows_specs_and_coverage(self):
        for data, start, end in [({},T,T+MINUTE), ({"LTC":sample()},T,T+MINUTE),
                                 ({"BTC":sample("ETH")},T,T+MINUTE), ({"BTC":sample()},T+2,T+MINUTE),
                                 ({"BTC":sample()},T,T), ({"BTC":sample()},T,T+4*MINUTE)]:
            with self.assertRaises(ValueError):
                buy_hold(data, start, end)
        data = sample()
        data["bars"][0]["closed"] = False
        with self.assertRaises(ValueError):
            buy_hold({"BTC":data}, T, T+3*MINUTE)


class RandomDirectionsTests(unittest.TestCase):
    def test_same_all_signals_replay_including_ones_blocked_in_original_portfolio(self):
        # Entry at T+5m is executable only for paths that closed the first trade.
        data = {s: sample(s, n=45) for s in ("ETH","BTC")}
        data["BTC"]["bars"][1]["l"] = 98
        data["ETH"]["bars"][6]["h"] = 105
        end = T+45*MINUTE
        data["BTC"]["funding"] = [funding(T+2*MINUTE, .005)]
        events = {"ETH": [signal(T+FIVE), signal(T, "short", 1)],
                  "BTC": [signal(T), signal(T+FIVE), signal(T+7*FIVE)]}
        before = deepcopy(events)
        with patch.object(contracts, "_minutes", wraps=contracts._minutes) as prepare:
            actual = random_directions(data, events, T, end, seed=42)
            self.assertEqual(prepare.call_count, 2)
        self.assertEqual(events, before)
        self.assertEqual((actual["runs"], actual["seed"]), (100,42))
        pnl, counts = [], []
        ordered = sorted((event["time"], coin, event) for coin in events for event in events[coin])
        for trial in range(100):
            rng = random.Random(42+trial)
            synthetic = {"BTC": [], "ETH": []}
            for _, coin, event in ordered:
                synthetic[coin].append(dict(event, direction=rng.choice(("long", "short"))))
            metrics = contracts.contract_portfolio(data, synthetic, start=T, end=end, initial=700,
                                                   cooldown_ms=30*MINUTE, swing=True, risk_pct=.75)["metrics"]
            pnl.append(metrics["netPnl"])
            counts.append(metrics["trades"])
        self.assertGreater(len(set(counts)), 1)
        self.assertEqual(actual["pnls"], pnl)
        self.assertEqual(actual["medianPnl"], statistics.median(pnl))
        self.assertEqual(actual["medianTrades"], statistics.median(counts))
        self.assertEqual(actual["positiveCount"], sum(n > 0 for n in pnl))
        self.assertLessEqual(actual["p10Pnl"], actual["medianPnl"])
        self.assertLessEqual(actual["medianPnl"], actual["p90Pnl"])
        # Out-of-window events should not advance the random number generator.
        events["BTC"] += [signal(T-FIVE), signal(end)]
        self.assertEqual(random_directions(data, dict(reversed(list(events.items()))), T, end, seed=42), actual)

    def test_seed_is_local_and_signal_free_is_flat(self):
        data = {"BTC":sample()}
        original = random.getstate()
        with patch.object(contracts, "_replay_prepared", side_effect=AssertionError):
            result = random_directions(data, {}, T, T+3*MINUTE, runs=121)
        self.assertEqual(result["pnls"], [0]*121)
        self.assertEqual((result["medianTrades"], result["positiveCount"]), (0,0))
        self.assertEqual(random.getstate(), original)

    def test_invalid_paths_report_errors_before_randomization(self):
        data = {"BTC": sample()}
        for event in [dict(signal(), direction="unknown"), dict(signal(), atr=0), dict(signal(), score=9)]:
            with self.assertRaises(ValueError):
                random_directions(data, {"BTC": [event]}, T, T+3*MINUTE)
        for events in [{"BTC": [signal(), signal()]}, {"ETH": [signal()]}]:
            with self.assertRaises(ValueError):
                random_directions(data, events, T, T+3*MINUTE)
        for params in [dict(runs=99), dict(runs=100.5), dict(seed=True), dict(seed=-5)]:
            with self.assertRaises(ValueError):
                random_directions(data, {}, T, T+3*MINUTE, **params)


class RandomFilterTests(unittest.TestCase):
    def test_matches_candidate_counts_without_replacement_and_replays_every_draw(self):
        data = {coin: sample(coin, n=52) for coin in ("ETH", "BTC")}
        data["BTC"]["bars"][1]["l"] = 98
        data["ETH"]["bars"][6]["h"] = 104
        data["ETH"]["funding"] = [funding(T+12*MINUTE, .005)]
        end = T+52*MINUTE
        events = {coin: [dict(signal(T+i*FIVE, "short" if i%2 else "long", i%3),
                              atr=1+i/10) for i in reversed(range(10))] for coin in data}
        kept = {"BTC": events["BTC"][1:4], "ETH": events["ETH"][0:1]}
        before = deepcopy((events, kept))
        state = random.getstate()
        with patch.object(contracts, "_replay_prepared", wraps=contracts._replay_prepared) as replay:
            result = random_filter(data, events, kept, T, end, seed=67)
        self.assertEqual(replay.call_count, 100)
        self.assertEqual((events, kept), before)
        self.assertEqual(random.getstate(), state)
        pnl, counts = [], []
        for trial, call in enumerate(replay.call_args_list):
            rng = random.Random(67 + trial)
            expected = {"BTC": [], "ETH": []}
            for coin, side, count in [("BTC", "long", 2), ("BTC", "short", 1), ("ETH", "short", 1)]:
                pool = sorted((e for e in events[coin] if e["direction"] == side), key=lambda e: e["time"])
                expected[coin].extend(rng.sample(pool, count))
            for coin in expected:
                expected[coin].sort(key=lambda e: e["time"])
            self.assertEqual(call.args[1], expected)
            stats = contracts.contract_portfolio(data, expected, start=T, end=end, initial=700,
                                                 cooldown_ms=30*MINUTE, swing=True, risk_pct=.75)["metrics"]
            pnl.append(stats["netPnl"])
            counts.append(stats["trades"])
        deciles = statistics.quantiles(pnl, n=10, method="inclusive")
        self.assertGreater(len(set(counts)), 1)
        self.assertEqual(result, dict(runs=100, seed=67, medianPnl=statistics.median(pnl),
                                      p10Pnl=deciles[0], p90Pnl=deciles[-1], positiveCount=sum(x>0 for x in pnl),
                                      pnls=pnl, medianTrades=statistics.median(counts)))
        # Only the counts within the window may affect these draws.
        other = {"ETH": events["ETH"][2:3], "BTC": events["BTC"][3:6] + [signal(end)]}
        flipped = {c: list(reversed(events[c])) + [signal(T-FIVE)] for c in ("BTC", "ETH")}
        self.assertEqual(random_filter(data, flipped, other, T, end, seed=67), result)

    def test_no_survivors_is_flat_all_survivors_recreate_original_portfolio(self):
        data = {"BTC": sample(n=20)}
        events = {"BTC": [signal(), signal(T+FIVE, "short")]}
        end = T+20*MINUTE
        with patch.object(contracts, "_replay_prepared", side_effect=AssertionError):
            empty = random_filter(data, events, {}, T, end, runs=107)
        self.assertEqual(empty["pnls"], [0]*107)
        self.assertEqual(empty["medianTrades"], 0)
        stats = contracts.contract_portfolio(data, events, start=T, end=end, initial=700,
                                             cooldown_ms=30*MINUTE, swing=True, risk_pct=.75)["metrics"]
        all_kept = random_filter(data, events, deepcopy(events), T, end)
        self.assertEqual(all_kept["pnls"], [stats["netPnl"]]*100)
        self.assertEqual(all_kept["medianTrades"], stats["trades"])

    def test_survivors_must_be_a_subset_of_candidates_on_the_same_market(self):
        data, events = {"BTC": sample(n=10)}, {"BTC": [signal()]}
        for kept in [{"ETH": []}, {"BTC": [signal(), signal()]}, {"BTC": [signal(T+FIVE)]},
                     {"BTC": [signal(side="short")]}, {"BTC": [dict(signal(), atr=2)]}]:
            with self.subTest(kept=kept), self.assertRaises(ValueError):
                random_filter(data, events, kept, T, T+10*MINUTE)
        for params in [dict(seed=True), dict(runs=99)]:
            with self.assertRaises(ValueError):
                random_filter(data, events, {}, T, T+10*MINUTE, **params)
