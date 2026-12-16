import unittest
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import execution as ex, portfolio_replay as portfolio, stop_study
from abupy_ui.crypto.timing import MINUTE as M


def event(t=5, score=1, side="long"):
    return dict(time=t*M, direction=side, score=score, level=100., atr=1., source="breakout")


def plan(symbol, signal):
    return (10 if symbol == "BTC" else 30), ex.Management(reinvest=True), D(".012")


class PortfolioTests(unittest.TestCase):
    def setUp(self):
        coins = {}
        for s in ("BTC", "ETH"):
            bars = np.repeat(np.array([[100.], [100.1], [99.9], [100.], [1.]]), 1440, axis=1)
            spec = dict(unit=D(1), tickSz=D(".01"), lotSz=D(".001"), minSz=D(".001"))
            coins[s] = ex.Coin(bars, bars[:4].copy(), {i: D(0) for i in range(0,1440,480)}, spec)
        self.m = ex.Market(0, 0, 1440*M, coins)

    def test_unsupported_order_rejected_even_when_market_has_candles(self):
        self.m.coins["SOL"] = self.m.coins["ETH"]
        for book in ({"SOL": [event()]}, {"BTC": [event()], "ETH": [event()], "SOL": [event()]}):
            with self.assertRaisesRegex(ValueError, "BTC.*ETH"):
                portfolio.simulate(self.m, book, "base", plan)

    def test_no_stacking_or_reversing_while_held_and_cooldown_after_exit(self):
        book = {"BTC": [event(score=3), event(10, side="short"), event(50), event(75)],
                "ETH": [event(score=2)]}
        r = portfolio.simulate(self.m, book, "base", plan)
        self.assertEqual([(t["symbol"], t["entry"]//M) for t in r["trades"]],
                         [("BTC",5), ("ETH",5), ("BTC",75)])
        self.assertEqual((r["maxConcurrent"], r["dualMinutes"]), (2,10))
        self.assertEqual((r["blockedSame"], r["blockedCooldown"]), (1,1))
        self.assertAlmostEqual(r["months"][0]["close"],700+sum(t["net"] for t in r["trades"]))
        self.assertRaises(ValueError, portfolio.simulate, self.m, book, "base", plan, max_symbols=3)

    def test_shared_budget_including_an_earlier_partial_close(self):
        def full(s, e):
            return 30, ex.Management(reinvest=True), D(".03")
        self.m.coins["BTC"].bars[1,12] = 104.
        self.m.coins["BTC"].bars[2:,13:35] = np.array([[100.1],[100.1],[1.]])
        r = portfolio.simulate(self.m, {"BTC":[event()], "ETH":[event(10),event(15)]}, "base", full)
        self.assertEqual((r["n"],r["blockedBudget"],r["maxConcurrent"]), (2,1,2))
        self.assertEqual(r["trades"][1]["entry"],15*M)
        self.assertLessEqual(r["peakMarginPct"],25)
        self.assertLessEqual(r["peakRiskPct"],3)

    def test_late_outcome_does_not_fund_prior_entry(self):
        book = {"BTC":[event()],"ETH":[event(10)]}
        c = self.m.coins["BTC"]
        c.marks[3,9] = 99.
        base = portfolio.simulate(self.m,book,"base",plan)
        c.bars[2,12] = 95.
        loss = portfolio.simulate(self.m,book,"base",plan)
        self.assertNotEqual(base["net"],loss["net"])
        self.assertEqual(base["trades"][1]["q"],loss["trades"][1]["q"])
        self.assertLess(base["trades"][1]["equity"],699.)

    def test_two_coin_funding_and_joint_drawdown(self):
        self.m.coins["ETH"].funding[480] = D(".1")
        self.m.coins["BTC"].funding[480] = D(".1")
        book = {"BTC":[event(475)], "ETH":[event(475)]}
        r = portfolio.simulate(self.m,book,"base",plan)
        self.assertEqual(r["maxConcurrent"],2)
        self.assertAlmostEqual(r["dd"],-100*r["net"]/700)
        for t in r["trades"]:
            self.assertAlmostEqual(t["funded"],-.1*t["q"])

    def test_optional_single_position_matches_reference(self):
        book = {"BTC":[event(),event(80)],"ETH":[event(5),event(20),event(140)]}
        for case in ("base","fee","late","nextOpen","allShock"):
            r = portfolio.simulate(self.m,book,case,plan,max_symbols=1)
            old = stop_study.simulate(self.m,book,case,"original",order_policy=plan)
            for field in ("n","net","dd","w5"):
                self.assertAlmostEqual(r[field],old[field])

    def test_delay_reserves_both_slots_and_cannot_revive_old_signal(self):
        book = {s:[event()] for s in ("BTC","ETH")}
        r = portfolio.simulate(self.m,book,"allShock",plan)
        self.assertEqual([t["entry"] for t in r["trades"]], [6*M,6*M])
        self.assertEqual(r["maxConcurrent"],2)
        single = portfolio.simulate(self.m,book,"allShock",plan,max_symbols=1)
        self.assertEqual((single["n"],single["blockedFull"]), (1,1))
        self.assertEqual((r["trades"][0]["otherSymbol"],r["trades"][1]["otherSymbol"]), (None,"BTC"))

    def test_cross_month_carry_and_both_positions_on_month_end(self):
        self.m.origin = self.m.start = 30 * 1440*M
        self.m.end = self.m.start + 2880*M
        for s in ("BTC", "ETH"):
            coin = self.m.coins[s]
            coin.bars = np.tile(coin.bars,2)
            coin.marks = np.tile(coin.marks,2)
            coin.marks[3,1439] = 101.
            coin.funding[1440] = D(".1")
        order = event(31 * 1440 - 5)
        r = portfolio.simulate(self.m,{"BTC":[order],"ETH":[order]},"base",plan)
        jan, feb = r["months"]
        self.assertEqual((jan["entries"],feb["entries"]), (2,0))
        self.assertGreater(jan["net"],0)
        self.assertEqual(jan["close"],feb["open"])
        self.assertAlmostEqual(jan["net"]+feb["net"],r["net"])
        self.assertEqual(r["dualMinutes"],10)

    def test_tighter_notional_cap_is_respected_after_rounding(self):
        pos = ex._position(self.m.coins["BTC"],"BTC",event(),5*M,100.,D(700),D(".001"),
                           D(".03"),ex.Management(reinvest=True),notional_cap=D(120))
        self.assertLessEqual(pos["quantity"]*pos["entryPrice"],120)
        self.assertIsNone(ex._position(self.m.coins["BTC"],"BTC",event(),5*M,100.,D(700),D(".001"),
                                      D(".03"),notional_cap=D(0)))
