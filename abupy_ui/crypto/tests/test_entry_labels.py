"""A training target must match a single independent engine run."""
from copy import deepcopy
import random
import unittest

from abupy_ui.crypto.contract_replay import _prepare, _replay_prepared
from abupy_ui.crypto.dual_strategy import FIVE, MINUTE
from abupy_ui.crypto.entry_labels import trade_outcome

T = 300 * FIVE


def sample(count=70):
    return [dict(t=T+i*MINUTE, end=T+(i+1)*MINUTE, o=100, h=100.01, l=99.99, c=100, v=2, closed=True)
            for i in range(count)]


def prepare(bars, symbol="BTC", funding=(), **spec):
    fields = dict(ctType="linear", settleCcy="USDT", ctValCcy=symbol, ctVal="1", ctMult="1",
                  lotSz="0.001", minSz="0.001", tickSz="0.1")
    data = dict(bars=bars, instrument={**fields, **spec}, funding=funding)
    return _prepare({symbol: data}, T, bars[-1]["end"])


def setup(side="long", t=T):
    return dict(t=t-FIVE, time=t, validUntil=t+FIVE, trendEnd=t-t % (3*FIVE), direction=side,
                price=100, level=100.05 if side == "long" else 99.95, atr=.5, score=1)


def fee(i):
    return dict(fundingTime=T+i*MINUTE, realizedRate="0.0003", markPrice="101")


class EntryLabelTest(unittest.TestCase):
    def check_engine(self, market, event, symbol="BTC"):
        report = _replay_prepared(market, {symbol: [event]}, timing="touch", initial=700, risk_pct=.75)
        trade = report["trades"][0] if report["trades"] else None
        expected = trade["netPnl"] if trade and trade["entryTime"] + 60*MINUTE <= market.end else None
        value = trade_outcome(market, symbol, event)
        self.assertEqual(value, expected)
        if expected is not None:
            self.assertIs(type(value), float)
        return trade

    def test_final_valid_minute_fills_and_expires_after_sixty_minutes(self):
        for side in ("long", "short"):
            bars = sample(64)
            bars[4].update(h=100.06, l=99.94)
            event = setup(side)
            market = prepare(bars, "ETH", [fee(4), fee(5), fee(63), fee(64)])
            trade = self.check_engine(market, event, "ETH")
            self.assertEqual(trade["entryTime"], T + 4*MINUTE)
            self.assertEqual(trade["entryReference"], event["level"])
            self.assertEqual((trade["exitReason"], trade["exitTime"]), ("timeout", market.end))
            self.assertEqual([f["fundingTime"] for f in trade["fundingEvents"]], [T+5*MINUTE, T+63*MINUTE])
            self.assertLessEqual(trade["plannedRisk"], 5.25)

    def test_entry_gap_and_funding_at_carried_exit(self):
        for side, opening, gap in (("long", 102, 98), ("short", 98, 102)):
            bars = sample()
            bars[0].update(o=opening, h=opening+.01, l=opening-.01, c=opening)
            bars[1].update(o=gap, h=gap+.01, l=gap-.01, c=gap)
            trade = self.check_engine(prepare(bars, funding=[fee(0), fee(1), fee(2)]), setup(side))
            self.assertEqual(trade["entryReference"], opening)
            self.assertEqual((trade["exitReason"], trade["exitReference"]), ("stop_gap", gap))
            self.assertEqual([f["fundingTime"] for f in trade["fundingEvents"]], [T+MINUTE])

    def test_early_outcomes_excluded_for_incomplete_horizon(self):
        for high, low, reason in ((104, 95, "stop"), (104, 99.9, "target")):
            bars = sample(64)
            bars[4].update(h=high, l=low)
            self.assertEqual(self.check_engine(prepare(bars), setup())["exitReason"], reason)
            cutoff = prepare(bars[:-1])
            self.assertIsNone(trade_outcome(cutoff, "BTC", setup()))
            self.assertEqual(self.check_engine(cutoff, setup())["exitReason"], reason)

    def test_absent_expired_and_below_minimum(self):
        bars = sample()
        bars[5].update(h=101)
        market = prepare(bars)
        self.assertIsNone(self.check_engine(market, setup()))
        for stamp in (T-FIVE, market.end):
            self.assertIsNone(trade_outcome(market, "BTC", setup(t=stamp)))
        bars[0].update(h=101)
        for sizes in ({"minSz": "10"}, {"minNotional": "900"}):
            self.assertIsNone(self.check_engine(prepare(bars, **sizes), setup()))

    def test_rejects_future_trend_and_invalid_setup(self):
        market = prepare(sample())
        for changes in ({"trendEnd": T+FIVE}, {"validUntil": T+2*FIVE}, {"level": 0},
                        {"level": float("nan")}, {"t": T}, {"time": T+1}):
            with self.assertRaises(ValueError):
                trade_outcome(market, "BTC", dict(setup(), **changes))

    def test_only_reads_from_setup_to_actual_exit(self):
        bars = sample(80)
        bars[11].update(h=104)
        market = prepare(bars)
        event = setup(t=T+2*FIVE)
        expected = trade_outcome(market, "BTC", event)
        self.assertIsNotNone(expected)

        class VisibleBars:
            def __getitem__(self, index):
                if not 10 <= index <= 11:
                    raise AssertionError("Unexpected access outside the active trade")
                return bars[index]

        market.markets["BTC"] = VisibleBars()
        self.assertEqual(trade_outcome(market, "BTC", event), expected)

    def test_multiple_setups_are_independent_and_repeatable(self):
        rng = random.Random(314159)
        bars = sample(180)
        for row in bars:
            row.update(h=100+rng.random()**8, l=100-rng.random()**8)
        market = prepare(bars, funding=[fee(15), fee(90)])
        original = deepcopy(market)
        for i in range(24):
            for side in ("long", "short"):
                self.check_engine(market, setup(side, T+i*FIVE))
        self.assertEqual(market, original)
