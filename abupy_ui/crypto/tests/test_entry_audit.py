import unittest

from abupy_ui.crypto.dual_strategy import FIVE, MINUTE
from abupy_ui.crypto.entry_audit import analyze_entries, analyze_exits
from abupy_ui.crypto.tests.test_contract_replay import T, bars, funding, signal, spec


HOUR = 60 * MINUTE


def audit(data, signals, payments=(), instrument=None, end=None):
    sample = dict(bars=data, funding=payments, instrument=instrument or spec())
    return analyze_entries({"BTC": sample}, {"BTC": signals}, T, end or data[-1]["end"])


class EntryAuditTests(unittest.TestCase):
    def test_same_cohort_includes_overlapping_signals_and_excludes_censored_entries(self):
        data = bars(730)
        events = [signal(T-FIVE), signal(T), signal(T+FIVE), signal(T+2*FIVE), signal(T+3*FIVE)]
        rows = audit(data, events)
        self.assertEqual([(r["hours"], r["samples"]) for r in rows], [(2, 3), (6, 3), (12, 3)])
        self.assertTrue(all(r["grossWins"] == r["netWins"] == 0 for r in rows))
        self.assertEqual(rows, audit(data, events[1:4]))

    def test_open_and_horizon_closes_with_tick_rounding_and_both_fees(self):
        data = bars(721)
        # Signal price differs from actual next open. Stops, intermediate highs
        # and the open immediately after a holding period must not set the exit.
        data[0].update(l=90, h=102)
        data[119].update(c=100.2, h=101)
        data[120].update(o=105, h=105)
        data[359].update(c=101, h=101)
        data[719].update(c=97, l=97)
        two, six, twelve = audit(data, [signal()])
        self.assertEqual([(r["grossWins"], r["netWins"]) for r in [two, six, twelve]],
                         [(1, 0), (1, 1), (0, 0)])
        self.assertAlmostEqual(two["grossBps"], 10000 * .2 / 100.1)
        self.assertAlmostEqual(two["netBps"], -20)
        self.assertAlmostEqual(six["netBps"], 10000 * (.8 - .001 * (100.1 + 100.9)) / 100.1)
        self.assertAlmostEqual(twelve["grossBps"], -30000 / 100.1)
        data[359].update(c=200, h=200)
        self.assertEqual(two, audit(data, [signal()])[0])

    def test_funding_excludes_opening_and_exit_instants_and_respects_direction(self):
        data = bars(720)
        payments = [funding(T+6*HOUR, -.002, 102), funding(T, .9), funding(T+2*HOUR, .01, 100),
                    funding(T+12*HOUR, .5), funding(T+MINUTE, .001, 99)]
        for side, sign in [("long", 1), ("short", -1)]:
            rows = audit(data, [signal(side=side)], payments)
            entry = 100 + sign * .1
            for row, accrued in zip(rows, [.099, 1.099, .895]):
                self.assertAlmostEqual(row["netBps"], 10000 * (-.4 - sign * accrued) / entry)
                self.assertEqual(row["grossBps"], 0)
            self.assertEqual(rows[-1]["netWins"], int(side == "short"))

    def test_simultaneous_contracts_each_have_independent_one_times_principal(self):
        data = bars(720)
        data[119].update(c=101, h=101)
        samples = {symbol: dict(bars=data, funding=[], instrument=spec(symbol)) for symbol in ("BTC", "ETH")}
        events = {"BTC": [signal()], "ETH": [signal(side="short")]}
        two = analyze_entries(samples, events, T, T+12*HOUR)[0]
        self.assertEqual((two["samples"], two["grossWins"], two["netWins"]), (2, 1, 1))
        self.assertAlmostEqual(two["grossBps"], 5000 * (1/100.1 - 1/99.9))
        samples["BTC"]["instrument"]["minSz"] = "35"
        result = analyze_entries(samples, events, T, T+12*HOUR)
        self.assertTrue(all(r["samples"] == 1 for r in result))
        self.assertEqual(result[0]["grossWins"], 0)

    def test_insufficient_history_does_not_use_later_bars_or_imply_zero_return(self):
        data = bars(800)
        for row in audit(data, [signal()], end=T+12*HOUR-MINUTE):
            self.assertEqual(row["samples"], 0)
            self.assertIsNone(row["grossBps"])
            self.assertIsNone(row["netBps"])

    def test_invalid_time_series_or_repeated_signal_blocks_diagnostics(self):
        data = bars(720)
        with self.assertRaises(ValueError):
            audit(data, [signal(), signal()])
        with self.assertRaises(ValueError):
            audit(data, [signal()], [funding(T, .1)] * 2)
        data[30]["closed"] = False
        with self.assertRaises(ValueError):
            audit(data, [signal()])

    def test_exit_counting_uses_net_wins_and_preserves_distinct_reasons(self):
        trades = [dict(exitReason=reason, netPnl=net) for reason, net in
                  [("timeout", 2.4), ("stop_gap", -8), ("timeout", -1), ("stop", -4), ("timeout", 0)]]
        rows = analyze_exits(trades)
        self.assertCountEqual(rows, [dict(reason="timeout", trades=3, wins=1, netPnl=1.4),
                                     dict(reason="stop_gap", trades=1, wins=0, netPnl=-8),
                                     dict(reason="stop", trades=1, wins=0, netPnl=-4)])
        self.assertEqual(analyze_exits([]), [])
