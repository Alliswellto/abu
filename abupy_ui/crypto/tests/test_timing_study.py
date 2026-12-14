"""Offline causality, selection and accounting checks for the execution studies."""
import hashlib
import json
import unittest
from unittest.mock import patch

from abupy_ui.crypto import regime_study as regime
from abupy_ui.crypto import timing
from abupy_ui.crypto import timing_study as study
from abupy_ui.crypto import trend_study as trend
from abupy_ui.crypto.tests.test_contract_replay import T, bars, signal, spec
from abupy_ui.crypto.timing import FIVE, FIFTEEN, FOUR_HOURS, MINUTE


BASE = 1000 * FOUR_HOURS


def five_bars(count):
    return [dict(t=BASE+i*FIVE, end=BASE+(i+1)*FIVE, o=100, c=100, l=99, h=101, v=i+1, closed=True)
            for i in range(count)]


def ma(i, fast, slow, atr=2):
    return dict(time=BASE+i*FIVE, maFast=fast, maSlow=slow, atr=atr)


class TriggerTests(unittest.TestCase):
    def test_only_complete_aligned_groups_no_gaps_or_unclosed_candles(self):
        data = five_bars(8)
        data[3].update(o=100.5, h=103)
        data[4]["l"] = 97
        data[5]["c"] = 99.5
        self.assertEqual(timing.aggregate(data[1:], FIFTEEN), [
            dict(t=BASE+FIFTEEN, end=BASE+2*FIFTEEN, h=103, l=97, o=100.5, c=99.5, v=15, closed=True)])
        self.assertEqual(timing.aggregate(data, FOUR_HOURS), [])
        for invalid in (data[:2]+data[3:], data+[data[-1]], data[:-1]+[dict(data[-1], closed=False)]):
            with self.assertRaises(ValueError):
                timing.aggregate(invalid, FIFTEEN)

    def test_levels_and_confirmation_use_distinct_windows_in_both_directions(self):
        for sign, direction, field, level in ((1, "long", "h", 110), (-1, "short", "l", 90)):
            data = five_bars(23)
            data[0][field] = level
            data[20][field] = 100 + 20*sign
            short = [dict(time=b["end"], atr=.3) for b in data]
            slow = [ma(9, 100, 100-sign), ma(18, 100+sign, 100)]
            point, = timing.setups(data[:20], short[:20], slow)
            self.assertEqual((point["level"], point["direction"]), (level, direction))
            self.assertEqual(point["trendEnd"], data[17]["end"])
            # The next 15-minute close reverses direction and the next 5-minute
            # high/low is outside the range. Neither may alter an issued level.
            future = slow + [ma(12, 100, 100+sign), ma(21, 100-sign, 100, atr=20)]
            full = list(timing.setups(data, short, future))
            self.assertEqual(full[0], point)
            self.assertNotEqual(full[1]["direction"], direction)
            self.assertTrue(timing.touched(point, data[20]))
            self.assertFalse(timing.touched(point, data[21]))
            self.assertIsNone(timing.confirmation(point, data[20]))
            hit = dict(data[20], c=level)
            self.assertIsNone(timing.confirmation(point, dict(hit, closed=False)))
            confirmed = timing.confirmation(point, hit)
            self.assertEqual((confirmed["time"], confirmed["price"]), (hit["end"], level))
            self.assertEqual((confirmed["atr"], confirmed["trendAtr"]), (.3, 2))

    def test_atr_cost_gate_flat_averages_and_missing_history(self):
        data = five_bars(20)
        for atr, slow in ((.299, [ma(9, 100, 99), ma(18, 101, 100)]),
                          (1, [ma(9, 100, 99), ma(18, 100, 100)]),
                          (1, [ma(9, 100, 100), ma(18, 101, 100)]),
                          (1, [ma(9, 100, 98), ma(21, 101, 100)])):
            self.assertEqual(list(timing.setups(data, [dict(atr=atr)]*20, slow)), [])

    def test_displaced_original_output_is_rejected(self):
        data = five_bars(3)
        bad = {"series": {"BTC": [{"time": b["t"]} for b in data]}}
        with patch.object(timing, "legacy_job", return_value=bad), self.assertRaises(ValueError):
            timing.indicators({"BTC": data}, FIVE, "unused")


class IntrabarChartTests(unittest.TestCase):
    def setUp(self):
        self.key = ("BTC", "okx", "perp", "5m")
        self.data = five_bars(76)
        self.data[-1].update(closed=False, h=999)
        self.now = self.data[-1]["t"]
        env = patch.dict(timing.os.environ, {"ABU_LEGACY_PYTHON": "stub"})
        env.start()
        self.addCleanup(env.stop)
        timing._observations.cache_clear()
        self.addCleanup(timing._observations.cache_clear)

    def test_forming_bar_never_enters_calculations_or_historical_marks(self):
        def worker(_name, payload, _exe, timeout):
            data = payload["series"]["view"]
            self.assertTrue(all(b["closed"] and b["end"] <= self.now for b in data))
            self.assertEqual(len(data), {FIVE: 75, FIFTEEN: 25}[payload["periodMs"]])
            return {"series": {"view": [dict(time=b["end"], atr=1, maFast=101+i, maSlow=100+i)
                                          for i, b in enumerate(data)]}}

        with patch.object(timing, "legacy_job", side_effect=worker) as job:
            result = timing.chart(self.data, self.key, self.now)
            self.data[-1].update(c=500, l=1)
            self.assertEqual(timing.chart(self.data, self.key, self.now+MINUTE), result)
            self.assertEqual(job.call_count, 2)
        self.assertTrue(result["timing"]["available"])
        plan = result["timing"]["plan"]
        self.assertEqual((plan["time"], plan["validUntil"], plan["level"]), (self.now, self.now+FIVE, 101))
        self.assertTrue(result["signals"])
        self.assertTrue(all(p["t"] < self.now for p in result["signals"]))
        self.assertIsNone(result["evaluation"])

    def test_flat_trend_has_no_bearish_bias_or_planned_entry(self):
        def flat(_name, payload, _exe, timeout):
            data = payload["series"]["view"]
            return {"series": {"view": [dict(time=b["end"], atr=1, maFast=100, maSlow=100)
                                          for b in data]}}

        with patch.object(timing, "legacy_job", side_effect=flat):
            result = timing.chart(self.data, self.key, self.now)
        self.assertIn("持平", result["timing"]["note"])
        self.assertIsNone(result["timing"]["plan"])
        self.assertEqual(result["signals"], [])

    def test_stale_missing_or_interrupted_feed_cannot_emit_observations(self):
        def disabled(rows, now):
            result = timing.chart(rows, self.key, now)
            self.assertFalse(result["timing"]["available"])
            self.assertIsNone(result["timing"]["plan"])
            self.assertEqual(result["signals"], [])

        with patch.object(timing, "legacy_job") as worker:
            disabled(self.data, self.now-1)
            disabled(self.data, self.now+FIVE)
            disabled(self.data[:-1], self.now)
            disabled(self.data[:-2]+[self.data[-1]], self.now)
            self.data[30]["closed"] = False
            with self.assertLogs(timing.__name__, "WARNING"):
                disabled(self.data, self.now)
            worker.assert_not_called()


class SelectionTests(unittest.TestCase):
    def test_profit_must_strictly_cover_drawdown_and_have_three_fills(self):
        def row(net, n=3, dd=0):
            return dict(trades=n, netPnl=net, maxDrawdownPct=dd)
        rejected = [row(-.5), row(0), row(100, n=2), row(7, dd=1)]
        self.assertIsNone(study.choose(rejected))
        good = row(8, dd=.8)
        self.assertEqual(study.choose(rejected+[row(7.5), row(8, dd=1), good]), good)

    def test_training_excludes_future_trades_and_does_not_reselect_on_validation(self):
        data = bars(51)
        # Long entries win in training. Only the short wins in validation.
        for index in (0, 10, 20, 30):
            data[index]["h"] = 104
        data[40]["l"] = 96
        data[50]["l"] = 96
        events = [signal(T+i*MINUTE, side="short" if i in (10, 50) else "long") for i in range(0, 51, 10)]
        samples = {"BTC": dict(instrument=spec(), bars=data, funding=[])}
        rules = {"close": dict(events={"BTC": events}, timing="close")}
        cut, end = T+40*MINUTE, data[-1]["end"]
        market = study.engine._prepare(samples, T, cut)
        training = study.select_rule(market, rules)
        prefix = {"close": dict(events={"BTC": events[:4]}, timing="close")}
        self.assertEqual(study.select_rule(market, prefix), training)
        self.assertEqual(training["selected"]["direction"], "long")
        rows = study.evaluate(samples, rules, cut, end, training)["variants"]
        self.assertGreater(rows["close"]["byDirection"]["short"]["netPnl"], 0)
        self.assertEqual(rows["adaptive"]["trades"], 1)
        self.assertLess(rows["adaptive"]["netPnl"], 0)
        self.assertEqual(rows["adaptive"]["byDirection"]["short"]["trades"], 0)
        with self.assertRaises(ValueError):
            study.evaluate(samples, rules, cut-MINUTE, end, training)
        idle = study.evaluate(samples, rules, cut, end, dict(training, selected=None))["variants"]["adaptive"]
        self.assertEqual((idle["equity"], idle["trades"], idle["avgHoldMinutes"]), (700, 0, None))


class TrendTests(unittest.TestCase):
    def test_72_hour_window_expires_old_extreme_and_ignores_future_indicators(self):
        n = 72*60//5
        for sign, field in ((1, "h"), (-1, "l")):
            data = five_bars(n+2)
            data[0][field] = 100+sign*10
            data[n+1][field] = 100+sign*20
            averages = [ma(n-9, 100, 100-sign), ma(n, 100+sign, 100)]
            risk = [dict(time=data[n-1]["end"], atr=3)]
            self.assertEqual(list(trend.levels(data[:n-1], averages, risk)), [])
            first, = trend.levels(data[:n], averages, risk)
            later = list(trend.levels(data, averages+[ma(n+3, 100-sign, 100)],
                                      risk+[dict(time=data[n-1]["end"]+FOUR_HOURS, atr=30)]))
            self.assertEqual(later[0], first)
            self.assertEqual([(p["level"], p["atr"]) for p in later],
                             [(100+sign*d, 3) for d in (10, 1, 20)])

    def test_regime_retries_untouched_levels_then_waits_for_reversal(self):
        data = five_bars(23)
        data[0]["h"] = 105
        start = data[11]["end"]
        ma_rows = [ma(12, 101, 100), ma(15, 102, 100), ma(18, 99, 100), ma(21, 101, 100)]
        risk = [dict(time=BASE, atr=2)]
        prefix, _ = regime.regime_events(data[:13], ma_rows[:1], risk, start)
        self.assertEqual([p["level"] for p in prefix], [105, 101])
        self.assertFalse(timing.touched(prefix[0], data[12]))
        self.assertTrue(timing.touched(prefix[1], data[13]))
        # A touch consumes the chance without requiring a portfolio fill.
        entries, exits = regime.regime_events(data, ma_rows, risk+[dict(time=BASE+FOUR_HOURS, atr=25)], start)
        self.assertEqual(entries[:2], prefix)
        self.assertEqual([(p["time"], p["direction"], p["level"], p["atr"]) for p in entries],
                         [(BASE+i*FIVE, side, level, 2) for i, side, level in (
                             (12, "long", 105), (13, "long", 101), (18, "short", 99), (21, "long", 101))])
        self.assertEqual(exits, {"long": {BASE+18*FIVE}, "short": {BASE+21*FIVE}})

    def test_warmup_touches_never_consume_first_evaluation_opportunity(self):
        data = five_bars(21)
        start = data[17]["end"]
        trends = [ma(i, 99, 100) for i in (12, 15, 18, 21)]
        risk = [dict(time=BASE, atr=2)]
        entries, _ = regime.regime_events(data, trends, risk, start)
        self.assertEqual([p["time"] for p in entries], [start])
        for avgs, atr in (([ma(18, 100, 100)], risk), ([ma(18, 100, None)], risk), (trends, [])):
            self.assertFalse(regime.regime_events(data, avgs, atr, start)[0])

    def test_market_gap_stops_study_before_indicators(self):
        sample = {"BTC": dict(start=T, end=T+10*MINUTE, bars=bars(10)[1:])}
        with patch.object(trend, "indicators") as worker:
            with self.assertRaises(ValueError):
                trend.build(sample, "unused")
            with self.assertRaises(ValueError):
                regime.regime_rule(sample, T, "unused")
            worker.assert_not_called()


class ReportTests(unittest.TestCase):
    def report(self, name):
        doc = json.loads((study.REPORTS/f"{name}-study.json").read_text(encoding="utf-8"))
        digest = hashlib.sha256((study.REPORTS/f"{name}-plan.md").read_bytes()).hexdigest()
        self.assertEqual(doc["planHash"], digest)
        return doc

    def reconcile(self, m, start, end):
        fills = m["fills"]
        self.assertEqual(len(fills), m["trades"])
        self.assertEqual(sum(f["netPnl"] > 0 for f in fills), m["wins"])
        for metric in ("netPnl", "fees", "slippage", "fundingCash"):
            self.assertAlmostEqual(sum(f[metric] for f in fills), m[metric])
        self.assertAlmostEqual(700 + m["netPnl"], m["equity"])
        self.assertEqual(m["closedCurve"][0], [start, 700])
        self.assertEqual(m["closedCurve"][-1][0], end)
        self.assertAlmostEqual(m["closedCurve"][-1][1], m["equity"], places=5)
        minutes = 0
        previous_exit = start
        for f in fills:
            self.assertLessEqual(previous_exit, f["entryTime"])
            self.assertLessEqual(start, f["signalTime"])
            self.assertLessEqual(f["signalTime"], f["entryTime"])
            self.assertLess(f["entryTime"], f["signalTime"] + FIVE)
            self.assertLess(f["entryTime"], f["exitTime"])
            self.assertLessEqual(f["exitTime"], end)
            minutes += (f["exitTime"]-f["entryTime"])//MINUTE
            previous_exit = f["exitTime"]
        self.assertEqual(m["totalHoldMinutes"], minutes)
        self.assertEqual(m["avgHoldMinutes"], minutes/len(fills) if fills else None)
        if "withoutBest" in m:
            self.assertAlmostEqual(m["withoutBest"], m["netPnl"]-max([0]+[f["netPnl"] for f in fills]))

    def test_timing_archive_follows_training_cutoffs_and_matches_fills(self):
        doc = self.report("timing")
        for w in doc["windows"]:
            train = w["training"]
            if train:
                self.assertEqual(train["end"], w["start"])
                self.assertEqual(len(train["candidates"]), 12)
                self.assertEqual(train["selected"], study.choose(train["candidates"]))
                if not train["selected"]:
                    self.assertEqual(w["variants"]["adaptive"]["equity"], 700)
            for name, m in w["variants"].items():
                with self.subTest(window=w["start"], name=name):
                    self.reconcile(m, w["start"], w["end"])

    def test_quarterly_resets_and_annual_account_are_separate(self):
        channel, low_turnover = self.report("trend"), self.report("regime")
        for doc in (channel, low_turnover):
            self.assertEqual(len(doc["validation"]), 4)
            for w in doc["development"] + doc["validation"]:
                self.reconcile(w["metrics"], w["start"], w["end"])
        for shorter, longer in zip(channel["validation"], low_turnover["validation"]):
            self.assertEqual(longer["start"]-shorter["start"], 3*study.DAY)
            self.assertEqual(shorter["end"], longer["end"])
            self.reconcile(longer["channel"], longer["start"], longer["end"])
            for w in (shorter, longer):
                self.assertAlmostEqual(w["hold"]["equity"], 700+w["hold"]["netPnl"])
        annual = low_turnover["annual"]
        self.assertEqual(annual["start"], low_turnover["validation"][0]["start"])
        self.assertEqual(annual["end"], low_turnover["validation"][-1]["end"])
        for key in ("metrics", "channel"):
            self.reconcile(annual[key], annual["start"], annual["end"])
