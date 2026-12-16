import json
import unittest
from unittest.mock import patch

import numpy as np

from abupy_ui.crypto import eth_signal_screen as screen, execution as ex
from abupy_ui.crypto.monthly import DAY


class SignalScreenTests(unittest.TestCase):
    def test_anchor_requires_trigger_followthrough_and_one_later_close(self):
        m = ex.Market(0, DAY, 2*DAY, {})
        close = np.full(310, 100.)
        high = close.copy()
        high[290] = 104.
        anchor = dict(time=DAY, level=100., atr=1., direction="long")
        j = np.arange(288, 295)
        zone = screen._return_zone(m, [anchor], "long", 1, high, close, j)
        self.assertEqual(zone.tolist(), [False, False, False, True, True, True, True])
        high[288] = 99.
        self.assertFalse(screen._return_zone(m, [anchor], "long", 1, high, close, j).any())

    def test_only_dev_candles_and_both_cases_must_pass(self):
        bars = np.zeros((5, 6*1440))
        m = ex.Market(0, 0, 6*DAY, {"ETH": ex.Coin(bars, bars[:4], {0: 0, 5*1440: 1}, {})})
        inputs = {"ETH": (np.zeros((6, 6*288)), np.zeros((2, 6*96)))}

        def books(window, values, trend, case):
            self.assertEqual((window.start, window.end), (4*DAY, 5*DAY))
            self.assertEqual(window.coins["ETH"].bars.shape[1], 5*1440)
            self.assertEqual(set(window.coins["ETH"].funding), {0})
            self.assertEqual((values.shape[1], trend.shape[1]), (5*288, 5*96))
            return {key: [dict(source=key)] for key in screen.LABELS}

        def simulated(window, orders, case, policy, **kwargs):
            self.assertEqual(list(orders), ["ETH"])
            key = orders["ETH"][0]["source"]
            if key == "fade" and case == "allShock":
                return {"unavailable": "缺标记价"}
            trades = [dict(net=1., fees=.25, slip=.5, funded=-.25, entry=4*DAY)]*(
                3 if key == "box" and case == "allShock" else 4)
            return dict(trades=trades, net=float(len(trades)), n=len(trades), wins=len(trades),
                        dd=1., liquidations=int(key == "range" and case == "base"))

        with patch.object(screen, "START", 4*DAY), patch.object(screen, "END", 5*DAY), \
                patch.object(screen, "_books", books), patch.object(screen.stop_study, "simulate", simulated):
            rows = screen.screen(m, inputs)
        self.assertEqual(len(rows), 8)
        self.assertEqual(json.loads(json.dumps(rows, allow_nan=False)), rows)
        for row in rows:
            self.assertEqual(row["passed"], row["key"] == "pull")
            if row["passed"]:
                self.assertEqual((row["w3"], row["gross"], row["activeDays"]), (1, 8, 1))

    def test_missing_history_is_an_error(self):
        with self.assertRaises(ValueError):
            screen.screen(ex.Market(0, 0, DAY, {}), {})

    def test_range_stop_requires_enough_space_at_actual_fill(self):
        e = dict(direction="long", stop=98., target=104.)
        self.assertTrue(screen._levels("ETH", e, 0, 100., 0)[0])
        self.assertFalse(screen._levels("ETH", e, 0, 102., 0)[0])

    def test_box_uses_closed_breakout_and_ten_minute_stress_lag(self):
        w = ex.Market(0, 4*DAY, 5*DAY, {})
        i = 4*288-1
        values = np.repeat(np.array([[100.5], [99.5], [100.], [1.], [100.], [100.]]), 5*288, axis=1)
        trend = np.repeat(np.array([[100.], [.5]]), 5*96, axis=1)
        values[3, i-47:i+1] = 3
        values[[0, 2, 5], i:i+3] = 104
        normal = screen._books(w, values, trend, "base")["box"]
        delayed = screen._books(w, values, trend, "allShock")["box"]
        self.assertEqual((normal[0]["direction"], normal[0]["time"]), ("long", w.start))
        self.assertEqual(delayed[0]["time"], w.start+10*ex.MINUTE)

    def test_failed_upward_sweep_triggers_a_short(self):
        w = ex.Market(0, 4*DAY, 5*DAY, {})
        i = 4*288-1
        values = np.repeat(np.array([[101.], [99.], [100.], [1.], [100.], [100.]]), 5*288, axis=1)
        trend = np.repeat(np.array([[100.], [.5]]), 5*96, axis=1)
        values[0, i-1] = 103
        values[3, i-1] = 12
        values[2, i:i+2] = 99.5
        event, = screen._books(w, values, trend, "base")["fade"]
        self.assertEqual((event["direction"], event["time"], event["level"]), ("short", w.start, 99.))
