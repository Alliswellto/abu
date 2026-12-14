import json
import unittest

from abupy_ui.crypto.strategy import analyze, execute_pending


M = 60000
BASE = 1740000000000


def bar(i, price, *, opening=None, volume=10, closed=True):
    opening = price if opening is None else opening
    return dict(
        t=BASE + i * M,
        end=BASE + (i + 1) * M,
        o=opening,
        h=max(price, opening) + 0.2,
        l=min(price, opening) - 0.2,
        c=price,
        v=volume,
        closed=closed,
    )


def rally():
    return [bar(i, 100 + i * 0.1) for i in range(20)] + [bar(20, 104, volume=20)]


def selloff():
    return [bar(i, 100 - i * 0.1) for i in range(20)] + [bar(20, 96, volume=20)]


class StrategyTests(unittest.TestCase):
    def test_replay_executes_only_after_confirmed_signal_and_charges_roundtrip(self):
        bars = rally() + [bar(21, 107, opening=106), bar(22, 99, opening=107), bar(23, 98, opening=97)]
        first = analyze(bars[:21], "1m")
        self.assertEqual(first["fills"], [])
        self.assertEqual(first["signals"][-1]["time"], BASE + 21 * M)
        result = analyze(bars, "1m")
        trade = result["trades"][0]
        self.assertEqual((trade["entryTime"], trade["exitTime"]), (BASE + 21 * M, BASE + 23 * M))
        self.assertAlmostEqual(trade["entryPrice"], 106 * 1.0005)
        self.assertAlmostEqual(trade["exitPrice"], 97 * 0.9995)
        qty = 700 / (106 * 1.0005 * 1.001)
        net_cash = qty * 97 * 0.9995 * 0.999
        metrics = result["metrics"]
        self.assertAlmostEqual(metrics["equity"], net_cash)
        self.assertAlmostEqual(metrics["pnl"], net_cash - 700)
        self.assertAlmostEqual(metrics["fees"], (qty * 106 * 1.0005 + qty * 97 * 0.9995) * 0.001)
        self.assertEqual(metrics["wins"], 0)
        self.assertEqual(metrics["byDirection"]["long"]["tradeCount"], 1)
        self.assertIsNone(metrics["byDirection"]["short"]["winRate"])
        self.assertGreater(metrics["maxDrawdownPct"], 0)
        continued = analyze(bars, "1m", state=json.loads(json.dumps(first["state"])))
        self.assertEqual(continued["trades"], result["trades"])
        self.assertEqual(continued["metrics"], metrics)

    def test_short_open_trade_is_not_a_win_and_stock_only_signals(self):
        bars = selloff() + [bar(21, 94, opening=95)]
        r = analyze(bars, "1m", market="perp")
        self.assertEqual(r["metrics"]["position"]["direction"], "short")
        self.assertIsNone(r["metrics"]["winRate"])
        self.assertGreater(r["metrics"]["unrealizedPnl"], 0)
        self.assertEqual(analyze(bars, "1m")["fills"], [])
        stocks = analyze(bars, "1m", market="spot", currency="USD")
        self.assertIsNone(stocks["metrics"])
        self.assertEqual(stocks["fills"], [])
        self.assertEqual(stocks["signals"][-1]["direction"], "short")

    def test_missing_bar_volume_and_partial_bars_cannot_create_fills(self):
        unconfirmed = rally()
        unconfirmed[-1]["closed"] = False
        self.assertFalse(analyze(unconfirmed, "1m")["signals"])
        quiet = rally()
        quiet[-1]["v"] = 2
        self.assertFalse(analyze(quiet, "1m")["signals"])
        self.assertFalse(analyze(rally() + [bar(22, 105)], "1m")["fills"])

    def test_forward_bootstrap_stale_or_duplicate_prices_never_create_backdated_fills(self):
        now = BASE + 21 * M + 1000
        state = analyze([], "1m", market="perp", mode="forward", now=now - 2 * M, trade_after=now - 2 * M)["state"]
        r = analyze(rally(), "1m", market="perp", mode="forward", state=state, now=now)
        self.assertFalse(r["fills"])
        self.assertEqual(r["state"]["pending"]["observedAt"], now)
        old = execute_pending(r["state"], 105, now - 1, now=now)
        self.assertFalse(old["fills"])
        future = execute_pending(old["state"], 105, now + 10, now=now)
        self.assertFalse(future["fills"])
        filled = execute_pending(future["state"], 105, now + 25, now=now + 40)
        self.assertAlmostEqual(filled["fills"][0]["price"], 105 * 1.0005)
        self.assertEqual(filled["metrics"]["tradeCount"], 0)
        repeat = execute_pending(filled["state"], 300, now, now=now + 45)
        self.assertFalse(repeat["fills"])
        self.assertEqual(repeat["metrics"]["equity"], filled["metrics"]["equity"])
        expired = execute_pending(r["state"], 105, now + 40000, now=now + 40000)
        self.assertFalse(expired["fills"])
        self.assertIsNone(expired["state"]["pending"])
        stale = analyze(rally(), "1m", market="perp", mode="forward", state=state, now=now + 5 * M)
        self.assertFalse(stale["fills"])
        self.assertIsNone(stale["state"]["pending"])

    def test_restart_boundary_invalidates_previous_pending_signal(self):
        close_time = rally()[-1]["end"]
        armed = analyze(
            rally(), "1m", market="perp", mode="forward", now=close_time + 5, trade_after=close_time - 1000
        )
        self.assertIsNotNone(armed["state"]["pending"])
        resumed = analyze(
            rally(),
            "1m",
            market="perp",
            mode="forward",
            state=armed["state"],
            trade_after=close_time + 10,
            now=close_time + 20,
        )
        self.assertIsNone(resumed["state"]["pending"])
        self.assertFalse(execute_pending(resumed["state"], 106, close_time + 21, now=close_time + 22)["fills"])

    def test_closed_short_net_win_and_insolvency(self):
        bars = selloff() + [bar(21, 90, opening=96), bar(22, 78), bar(23, 79)]
        r = analyze(bars, "1m", market="perp")
        self.assertFalse(r["trades"])
        self.assertGreater(r["metrics"]["unrealizedPnl"], 0)
        # Ten low prices, then a sharp channel exit while still below entry.
        bars += [bar(i, 80) for i in range(24, 35)] + [bar(35, 83), bar(36, 84)]
        r = analyze(bars, "1m", market="perp")
        self.assertEqual(r["metrics"]["byDirection"]["short"], dict(wins=1, tradeCount=1, winRate=100))
        self.assertGreater(r["trades"][0]["netPnl"], 0)
        bankrupt = analyze(selloff() + [bar(21, 200, opening=96)], "1m", market="perp")
        self.assertAlmostEqual(bankrupt["metrics"]["equity"], 0)
        self.assertAlmostEqual(bankrupt["trades"][0]["netPnl"], -700)
        self.assertEqual(bankrupt["metrics"]["byDirection"]["short"]["wins"], 0)

    def test_signal_reasons_expose_trigger_thresholds_and_measurements(self):
        r = analyze(rally(), "1m")
        signal = r["signals"][-1]
        self.assertEqual(signal["factors"]["volumeMedian20"], 10)
        self.assertAlmostEqual(signal["factors"]["upper20"], 102.1)
        message = " ".join(signal["reasons"])
        for value in ("104", "102.1", "MA5", "MA20", "20", "10"):
            self.assertIn(value, message)

    def test_control_has_same_exit_costs_and_is_distinct_from_composite(self):
        bars = rally()
        bars[-1]["v"] = 1
        self.assertFalse(analyze(bars, "1m")["signals"])
        r = analyze(bars, "1m", confirm_factors=False)
        self.assertEqual(len(r["signals"][-1]["reasons"]), 1)
        self.assertIsNotNone(r["state"]["pending"])
        with self.assertRaises(ValueError):
            analyze(bars, "1m", state=r["state"])
