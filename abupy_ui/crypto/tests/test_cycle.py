"""Causal entries, risk and time stops for the historical cycle study."""
import unittest

from abupy_ui.crypto import contract_replay as engine
from abupy_ui.crypto import cycle
from abupy_ui.crypto.tests.test_contract_replay import T, bars, signal, spec
from abupy_ui.crypto.tests.test_timing_study import five_bars, BASE
from abupy_ui.crypto.timing import FIVE, FIFTEEN, MINUTE


def sample(sign=1, reversal=False):
    rows = five_bars(300)
    stamp = rows[-1]["end"]
    fast = [dict(time=b["end"], maFast=100) for b in rows]
    close = 100 + 6*sign
    rows[-2].update(c=close, h=110, l=90)
    rows[-1].update(c=close, h=111, l=89)
    slow = [dict(time=b["end"], maSlow=100, atr=1) for b in rows[2::3]]
    oi = {stamp-FIVE: 110 if not reversal else 90,
          stamp-13*FIVE: 100, stamp-145*FIVE: 100, stamp-289*FIVE: 100}
    if reversal:
        fast[-1]["maFast"] = close+sign
    return rows, fast, slow, oi


def last(args, key="cycle", delay=FIVE):
    return cycle.events(*args, delay=delay)[key][-1:]


class SetupTests(unittest.TestCase):
    def test_directions_and_reasons_come_from_closed_candles(self):
        for sign in (1, -1):
            for reversal in (True, False):
                with self.subTest(sign=sign, reversal=reversal):
                    args = sample(sign, reversal)
                    up = (sign == 1) != reversal
                    event, = last(args)
                    self.assertEqual(event["direction"], "long" if up else "short")
                    self.assertEqual(event["level"], 111 if up else 89)
                    self.assertEqual(event["time"], BASE+300*FIVE)
                    self.assertEqual(event["atr"], 1)
                    self.assertIn("未平仓量", "".join(event["reasons"]))
                    self.assertEqual(last(args, "unwind" if reversal else "build"), [event])
                    self.assertFalse(last(args, "build" if reversal else "unwind"))

    def test_lag_no_future_and_real_control(self):
        data = sample()
        issued, = last(data)
        rows, fast, slow, oi = data
        t = issued["time"]
        oi[t] = 1
        slow.append(dict(time=t+FIFTEEN, maSlow=200, atr=200))
        self.assertEqual(last(data), [issued])
        self.assertFalse(last(data, delay=FIFTEEN))
        del oi[t-FIVE]
        self.assertFalse(last(data))
        self.assertTrue(last(data, "control"))
        with self.assertRaises(ValueError):
            last(data, delay=0)

    def test_both_endpoints_must_exist_and_no_unfinished_bars(self):
        rows, fast, slow, oi = sample(-1, True)
        del oi[rows[-1]["end"]-289*FIVE]
        self.assertFalse(last((rows, fast, slow, oi)))
        rows[-1]["closed"] = False
        with self.assertRaises(ValueError):
            cycle.events(rows, fast, slow, oi)
        rows[-1]["closed"] = True
        fast[-1]["time"] += FIVE
        with self.assertRaises(ValueError):
            cycle.events(rows, fast, slow, oi)


class CycleTradeTests(unittest.TestCase):
    def run_case(self, data, side="long", atr=0.1):
        market = engine._prepare({"BTC": dict(instrument=spec(), bars=data, funding=[])},
                                 T, data[-1]["end"])
        events = {"BTC": [dict(signal(side=side), price=100, level=100, atr=atr)]}
        return cycle.replay(market, events)["trades"][0]

    def test_stop_floor_timeout_and_last_minute_priority(self):
        data = bars(1441)
        t = self.run_case(data)
        self.assertEqual((t["exitReason"], t["exitTime"], t["stopPrice"]), ("timeout", T+1440*MINUTE, 98.8))
        self.assertLessEqual(t["plannedRisk"], 700*.0075)
        data[1439]["h"] = 120
        t = self.run_case(data, "short", 1)
        self.assertEqual((t["exitReason"], t["exitReference"]), ("stop", 104))

    def test_gap_after_entry_and_truncated_horizon(self):
        data = bars(15)
        self.assertEqual(self.run_case(data)["exitReason"], "window_end")
        data[1].update(o=96, l=95)
        t = self.run_case(data)
        self.assertEqual((t["exitReason"], t["exitReference"]), ("stop_gap", 96))


class AlignmentTests(unittest.TestCase):
    def test_align_time_both_coins_and_leave_unfiltered_orders_intact(self):
        for sign, side in ((1, "long"), (-1, "short")):
            bars_by_symbol = {s: five_bars(580) for s in ("BTC", "ETH")}
            t = bars_by_symbol["BTC"][-1]["end"]
            point = signal(t, side)
            orders = dict(BTC=[point], ETH=[])
            for rows in bars_by_symbol.values():
                rows[-1]["c"] = 100-sign
                rows[-2]["c"] = 100+sign
            passed, = cycle.aligned(orders, bars_by_symbol)["BTC"]
            self.assertEqual(passed["time"], t)
            self.assertIn("48 小时", passed["reasons"][0])
            self.assertFalse(point["reasons"])
            self.assertFalse(cycle.aligned(orders, bars_by_symbol, delay=FIFTEEN)["BTC"])
            for bad in (100, 100-sign):
                bars_by_symbol["ETH"][-2]["c"] = bad
                self.assertFalse(cycle.aligned(orders, bars_by_symbol)["BTC"])
            bars_by_symbol["ETH"][-2].update(c=100+sign, closed=False)
            self.assertFalse(cycle.aligned(orders, bars_by_symbol)["BTC"])
            with self.assertRaises(ValueError):
                cycle.aligned(orders, bars_by_symbol, delay=0)


class CyclePolicyTests(unittest.TestCase):
    def test_cooldown_and_touch_expiry_apply_to_actual_fills(self):
        data = bars(730)
        data[0].update(l=95)
        series = {"BTC": dict(instrument=spec(), bars=data, funding=[])}
        market = engine._prepare(series, T, data[-1]["end"])
        points = [dict(signal(T+i*MINUTE), price=100, atr=.1, level=100) for i in (0, 5, 720, 725)]
        run = cycle.replay(market, {"BTC": points})
        self.assertEqual([t["entryTime"] for t in run["trades"]], [T, T+725*MINUTE])
        self.assertEqual(run["metrics"]["skippedCooldown"], 2)
        data[5].update(h=110)
        market = engine._prepare(series, T, data[-1]["end"])
        stale = cycle.replay(market, {"BTC": [dict(points[0], level=105)]})
        self.assertEqual(stale["trades"], [])

    def test_abu_exit_is_optional_and_does_not_close_at_entry(self):
        data = bars(10)
        series = {"BTC": dict(instrument=spec(), bars=data, funding=[])}
        market = engine._prepare(series, T, data[-1]["end"])
        points = {"BTC": [dict(signal(), price=100, atr=1, level=100)]}
        exits = {"BTC": {"long": {T, T+FIVE}}}
        trade, = cycle.replay(market, points, early_exits=exits)["trades"]
        self.assertEqual((trade["exitReason"], trade["exitTime"]), ("abu_exit", T+FIVE))
        self.assertEqual(cycle.replay(market, points)["trades"][0]["exitReason"], "window_end")

    def test_control_and_stress_checks_do_not_accept_gross_profit_alone(self):
        from abupy_ui.crypto.cycle_study import qualifies
        variants = dict(aligned={"withoutBest": 3, "netPnl": 5}, cycle={"netPnl": 1},
                        alignedPrice={"netPnl": 2})
        cases = dict(fee={"netPnl": 1}, delay={"netPnl": 1})
        self.assertTrue(qualifies(variants, cases))
        for key in cases:
            self.assertFalse(qualifies(variants, {**cases, key: {"netPnl": 0}}))
        for key in ("cycle", "alignedPrice"):
            self.assertFalse(qualifies({**variants, key: {"netPnl": 5}}, cases))
        variants["aligned"]["withoutBest"] = 0
        self.assertFalse(qualifies(variants, cases))
