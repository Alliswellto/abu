"""The calendar describes completed round trips and never schedules them."""
import unittest
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import execution as ex
from abupy_ui.crypto.timing import MINUTE as M


class TradingTests(unittest.TestCase):
    def setUp(self):
        self.raw = np.repeat(np.array([[100.], [100.2], [99.8], [100.], [1.]]), 4320, axis=1)
        self.mark = self.raw[:4].copy()
        self.coin = ex.Coin(self.raw, self.mark, {i: D(".01") for i in range(480, 4320, 480)},
                            dict(unit=D(1), tickSz=D(".01"), minSz=D(".001"), lotSz=D(".001")))
        self.event = dict(direction="short", level=100., price=100., time=470*M, atr=1., score=1)
        self.market = ex.Market(0, 0, 4320*M, {"ETH": self.coin})
        self.orders = {"ETH": [self.event]}

    def simulate(self, case="base", **kwargs):
        return ex.replay(self.market, self.orders, "floor", case, allow_shorts=True, **kwargs)

    def test_default_remains_long_only(self):
        self.assertEqual(ex.replay(self.market, self.orders, "floor", "base")["n"], 0)

    def test_short_funding_and_partial_at_settlement(self):
        self.raw[2, 480] = 96
        t = self.simulate()["trades"][0]
        self.assertEqual(t["partAt"], 481*M)
        self.assertAlmostEqual(t["funded"], t["q"]*.01)
        self.assertEqual(t["reason"], "floor_gap")
        self.assertGreater(t["partPrice"], 97)
        self.assertAlmostEqual(t["net"], t["price"]*t["q"] - t["partPrice"]*t["partQ"]
                               - t["exitPrice"]*(t["q"]-t["partQ"]) - t["fees"] + t["funded"])

    def test_short_stop_before_target_and_liquidation_before_stop(self):
        self.raw[1, 472] = 104
        self.raw[2, 472] = 96
        t = self.simulate()["trades"][0]
        self.assertEqual((t["reason"], t["partQ"]), ("stop", 0))
        self.mark[1, 472] = 111
        t = self.simulate()["trades"][0]
        self.assertEqual(t["reason"], "liquidation")
        self.assertAlmostEqual(t["net"], -.101*t["q"]*t["price"])

    def test_risk_budget_includes_costs_and_rounding_both_directions(self):
        for side in ["long", "short"]:
            self.raw[1, 472], self.raw[2, 472] = 104, 96
            self.event["direction"] = side
            t = self.simulate(risk=D(".01"))["trades"][0]
            self.assertGreaterEqual(t["net"], -7.)
            self.assertLess(t["net"], -6.9)

    def test_signal_time_and_cooldown_not_calendar_control_trades(self):
        self.orders["ETH"] = [dict(self.event, time=i*M) for i in (10, 20, 90, 1400, 1440)]
        r = self.simulate(hold=10, cooldown=60*M)
        self.assertEqual([t["entry"]//M for t in r["trades"]], [10, 90, 1400])
        self.assertEqual([t["exit"]//M for t in r["trades"]], [20, 100, 1410])

    def test_delayed_trigger_does_not_consume_price_from_next_bar(self):
        self.event["level"] = 99
        self.raw[:4, 470] = [98, 99, 98, 98]
        t = self.simulate(hold=10)["trades"][0]
        lag = self.simulate("nextOpen", hold=10)["trades"][0]
        self.assertAlmostEqual(t["price"], 97.95)
        self.assertAlmostEqual(lag["price"], 99.95)


class FrequencyTests(unittest.TestCase):
    def test_paired_exits_and_inactive_days(self):
        from abupy_ui.crypto import opportunity_study as study
        trades = [dict(entry=i*60*M, exit=(i+2)*60*M, partAt=(i+1)*60*M) for i in (25, 29, 72)]
        stats = study.calendar(trades, 0, 5*1440*M)
        self.assertEqual(stats["daily"], [0, 2, 0, 1, 0])
        self.assertAlmostEqual(stats["average"], .6)
        self.assertEqual((stats["zero"], stats["one"], stats["multiple"]), (3, 1, 1))
        self.assertEqual(study.calendar([], 0, 2*1440*M)["zero"], 2)

    def test_signal_only_reads_completed_prices_and_indicators(self):
        from abupy_ui.crypto import opportunity_study as study
        n = 600
        values = np.full((6, n), 100.)
        high, low, close, volume, ma, other = values
        high[:], low[:], volume[:] = 101., 99., 10.
        close[587:599], volume[587:599] = 103., 20.
        close[599], high[599], other[598] = 105., 106., 105.
        trend = np.full((2, n // 3), 100.)
        trend[1] = .3
        before = study.signals(0, values, trend, 5)
        self.assertEqual(before['mirror'][-1]['time'], n*5*M)
        volume[599] = 100000
        self.assertEqual(before['mirror'], study.signals(0, values, trend, 5)['mirror'])
        volume[598] -= 1
        self.assertFalse(study.signals(0, values, trend, 5)['mirror'])

    def test_four_hour_signal_requires_pre_window_volume_and_does_not_duplicate(self):
        from abupy_ui.crypto import opportunity_study as study
        n = 600
        values = np.full((6, n), 100.)
        high, low, close, volume, ma, other = values
        high[:], low[:], volume[:] = 101., 99., 10.
        close[551:599], volume[551:599] = 105., 20.
        close[599], high[599], other[598] = 106., 107., 102.
        trend = np.full((2, n // 3), 100.)
        trend[1] = .3
        event = study.signals(0, values, trend, 5)
        self.assertEqual(event["multi"][-1]["time"], n*5*M)
        self.assertFalse(any(t["time"] == n*5*M for t in event["mirror"]))
        volume[598] -= 1
        self.assertFalse(any(t["time"] == n*5*M for t in study.signals(0, values, trend, 5)["multi"]))
        volume[598] = 50
        close[598] = 110
        event = study.signals(0, values, trend, 5)
        self.assertEqual(sum(t["time"] == n*5*M for t in event["multi"]), 1)
