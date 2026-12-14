import unittest

from abupy_ui.crypto.contract_replay import contract_portfolio, contract_replay
from abupy_ui.crypto.dual_strategy import FIVE, MINUTE


T = 400 * FIVE


def bars(n):
    return [dict(t=T+i*MINUTE, end=T+(i+1)*MINUTE, closed=True, o=100, c=100, h=100.01, l=99.99, v=10)
            for i in range(n)]


def signal(t=T, side="long", score=2):
    return dict(t=t-FIVE, time=t, direction=side, score=score, price=102, atr=1, reasons=[])


def spec(symbol="BTC", **changes):
    fields = dict(instId=f"{symbol}-USDT-SWAP", instType="SWAP", ctType="linear", settleCcy="USDT",
                  ctValCcy=symbol, ctVal="0.1", ctMult="2", tickSz="0.1", lotSz="0.5", minSz="1")
    return dict(fields, **changes)


def funding(t, rate, mark=101):
    return dict(fundingTime=t, realizedRate=str(rate), markPrice=str(mark))


def run(data, events=None, fees=None, definition=None, **kwargs):
    return contract_replay(data, [signal()] if events is None else events, definition or spec(), fees or [],
                           start=T, end=data[-1]["end"], **kwargs)


class ContractReplayTests(unittest.TestCase):
    def test_contract_size_lot_step_fill_tick_and_actual_debit(self):
        r = run(bars(2))
        tr, = r["trades"]
        self.assertEqual((tr["symbol"],tr["contracts"],tr["quantity"]),("BTC",34.5,6.9))
        self.assertEqual((tr["entryPrice"],tr["exitPrice"]), (100.1,99.9))
        self.assertAlmostEqual(tr["fees"], 6.9*(100.1+99.9)*0.001)
        self.assertAlmostEqual(tr["netPnl"], 6.9*(99.9-100.1)-tr["fees"])
        self.assertAlmostEqual(r["metrics"]["equity"],700+tr["netPnl"])
        self.assertTrue(0<=tr["unusedCash"]<0.5*0.2*100.1*1.001)
        self.assertEqual(r["metrics"],r["summary"])
        short, = run(bars(2),[signal(side="short")])["trades"]
        self.assertEqual((short["entryPrice"],short["exitPrice"]),(99.9,100.1))
        self.assertEqual(short["netPnl"],short["pnl"])

    def test_exact_affordability_and_minimum_size_abstention(self):
        data = bars(2)
        exact = run(data, definition=spec(ctVal="1",ctMult="1",minSz="2",lotSz="1"), initial="200.4002")
        self.assertEqual(exact["trades"][0]["contracts"],2)
        tiny = run(data, definition=spec(ctVal="1",ctMult="1",minSz="2",lotSz="1"), initial="200.40019")
        self.assertEqual((tiny["trades"],tiny["metrics"]["skippedMinSize"]),([],1))
        self.assertEqual(tiny["metrics"]["equity"],200.40019)

    def test_unaffordable_entry_during_cooldown_counts_only_as_below_minimum(self):
        rows = bars(6)
        rows[1].update(o=90, l=90)
        samples = {"BTC": dict(bars=rows, instrument=spec(minSz="34.5"), funding=[])}
        events = {"BTC": [signal(), signal(T+FIVE)]}
        result = contract_portfolio(samples, events, start=T, end=rows[-1]["end"], cooldown_ms=30*MINUTE)
        self.assertEqual(len(result["trades"]), 1)
        self.assertEqual(result["metrics"]["skippedMinSize"], 1)
        self.assertEqual(result["metrics"]["skippedCooldown"], 0)

    def test_signed_funding_goes_to_carried_position_and_uses_actual_mark(self):
        events = [funding(T, "100"), funding(T+MINUTE, ".01", 154), funding(T+2*MINUTE,-.004,158)]
        for direction, d in (("long",1),("short",-1)):
            with self.subTest(direction=direction):
                r = run(bars(3),[signal(side=direction)],events)
                tr, = r["trades"]
                self.assertEqual(len(tr["fundingEvents"]),2)
                self.assertAlmostEqual(tr["fundingCash"], -d*tr["quantity"]*(154*.01-158*.004))
                self.assertAlmostEqual(tr["netPnl"], tr["pricePnl"]-tr["fees"]+tr["fundingCash"])
                self.assertEqual(r["metrics"]["fundingCash"],tr["fundingCash"])
                self.assertEqual(r["metrics"]["wins"], int(tr["netPnl"]>0))

    def test_gap_exit_includes_boundary_funding_but_previous_minute_exit_does_not(self):
        data = bars(6)
        data[-1].update(o=90,c=90,l=89,h=91)
        stamp = T+FIVE
        payments = [funding(stamp,.01),funding(stamp+MINUTE,.01)]
        r = run(data, [signal(), signal(stamp,"short")], payments)
        carried, = r["trades"]
        self.assertEqual((carried["exitReason"],carried["exitReference"],carried["exitTime"]),("stop_gap",90,stamp))
        self.assertEqual(len(carried["fundingEvents"]),1)
        data[-2]["l"] = 98
        first, second = run(data, [signal(),signal(stamp,"short")],payments)["trades"]
        self.assertEqual((first["exitTime"],second["entryTime"]), (stamp,stamp))
        self.assertEqual((first["fundingCash"],second["fundingCash"]), (0,0))

    def test_double_touch_stop_first_timeout_and_boundary(self):
        data = bars(130)
        timed, = run(data)["trades"]
        self.assertEqual(timed["exitTime"], T+120*MINUTE)
        self.assertEqual(timed["exitReason"],"timeout")
        data[0].update(h=105,l=95)
        tr, = run(data)["trades"]
        self.assertEqual(tr["exitReason"],"stop")
        self.assertEqual(tr["stopPrice"],99)
        self.assertEqual(tr["exitPrice"],98.9)

    def test_shared_balance_tie_priority_busy_signals_and_reinvestment(self):
        data = bars(11)
        data[5]["h"] = 104
        assets = {s:dict(bars=data, instrument=spec(s),funding=[]) for s in ("ETH","BTC")}
        candidates = {"BTC":[signal(),signal(T+FIVE)],
                      "ETH":[signal(),signal(T+2*FIVE,"short",3)]}
        r = contract_portfolio(assets,candidates,start=T,end=data[-1]["end"])
        first, last = r["trades"]
        self.assertEqual((first["symbol"],last["symbol"]),("BTC","ETH"))
        self.assertAlmostEqual(last["unusedCash"]+last["entryFee"]+last["entryPrice"]*last["quantity"],
                               700+first["netPnl"])
        self.assertAlmostEqual(r["metrics"]["netPnl"],first["netPnl"]+last["netPnl"])
        candidates["ETH"][0] = signal(score=3)
        self.assertEqual(contract_portfolio(assets,candidates,start=T,end=data[-1]["end"])["trades"][0]["symbol"],
                         "ETH")
        self.assertEqual(contract_portfolio(assets,candidates,start=T,end=data[-1]["end"],
                                            direction="short")["metrics"]["trades"],1)

    def test_unaffordable_top_event_leaves_money_for_next_valid_candidate(self):
        data = bars(2)
        assets = {s:dict(bars=data, instrument=spec(s),funding=[]) for s in ("BTC","ETH")}
        assets["BTC"]["instrument"]["minSz"] = "100"
        out = contract_portfolio(assets,{"BTC":[signal(score=3)],"ETH":[signal(score=2)]},
                                 start=T,end=data[-1]["end"])
        self.assertEqual(out["metrics"]["skippedMinSize"],1)
        self.assertEqual(out["metrics"]["bySymbol"]["BTC"]["trades"],0)
        self.assertEqual(out["trades"][0]["symbol"],"ETH")
        self.assertAlmostEqual(out["metrics"]["slippage"],sum(t["slippage"] for t in out["trades"]))

    def test_invalid_settlements_specs_and_bars_do_not_produce_results(self):
        data = bars(3)
        for definition in [spec(ctType="inverse"),spec(ctMult="0"),spec(lotSz="NaN"),spec(settleCcy="USD")]:
            with self.subTest(definition=definition), self.assertRaises(ValueError):
                run(data,definition=definition)
        for payments in [[funding(T, .01)]*2, [funding(T+5,.01)], [funding(T,.01,0)],
                         [dict(fundingTime=T,fundingRate="0.01",markPrice="101")]]:
            with self.subTest(payments=payments), self.assertRaises(ValueError):
                run(data,fees=payments)
        with self.assertRaises(ValueError):
            run([data[0],data[2]])


class SwingReplayTests(unittest.TestCase):
    def test_horizon_and_equity_cap_can_be_enabled_independently(self):
        data = bars(721)
        base, = run(data)["trades"]
        capped, = run(data, risk_pct=0.75)["trades"]
        wide, = run(data, swing=True)["trades"]
        self.assertEqual((base["exitTime"], base["stopPrice"]), (T+120*MINUTE, 99))
        self.assertNotIn("plannedRisk", base)
        self.assertEqual(capped["targetPrice"], base["targetPrice"])
        self.assertEqual(capped["exitTime"], base["exitTime"])
        self.assertEqual(capped["quantity"], 3.7)
        self.assertAlmostEqual(capped["plannedRisk"], 3.7 * (100.1-98.9 + .001*(100.1+98.9)))
        self.assertEqual((wide["exitReason"], wide["exitTime"]), ("timeout", T+720*MINUTE))
        self.assertEqual(wide["quantity"], base["quantity"])
        self.assertAlmostEqual(wide["plannedRisk"], 6.9 * 1.8985)
        truncated, = run(data[:719], swing=True)["trades"]
        self.assertEqual((truncated["exitReason"], truncated["exitTime"]), ("window_end", T+719*MINUTE))

    def test_both_directions_size_to_exit_cost_and_round_down_before_a_double_touch(self):
        data = bars(2)
        data[0].update(h=104, l=96)
        for direction, stop, target, entry, exit_fill in [
                ("long", 98.5, 103, 100.1, 98.4), ("short", 101.5, 97, 99.9, 101.6)]:
            with self.subTest(direction=direction):
                tr, = run(data, [signal(side=direction)], swing=True, risk_pct=.75)["trades"]
                self.assertEqual((tr["stopPrice"], tr["targetPrice"]), (stop, target))
                self.assertEqual((tr["exitReason"], tr["exitPrice"]), ("stop", exit_fill))
                self.assertEqual((tr["contracts"], tr["quantity"]), (13.5, 2.7))
                unit_risk = abs(entry - exit_fill) + .001*(entry + exit_fill)
                self.assertAlmostEqual(tr["plannedRisk"], unit_risk * 2.7)
                self.assertAlmostEqual(tr["plannedRisk"], -tr["netPnl"])
                self.assertLessEqual(tr["plannedRisk"], 700*.0075)
                self.assertGreater(unit_risk * 2.8, 700*.0075)

    def test_percent_stop_floor_target_and_payment_at_a_gap(self):
        data = bars(125)
        data[-1].update(o=94, l=93)
        stamp = data[-1]["t"]
        fees = [funding(stamp, .01, 95)]
        event = dict(signal(), atr=.2)
        tr, = run(data, [event], fees, swing=True, risk_pct=.75)["trades"]
        self.assertEqual((tr["exitReason"], tr["exitReference"], tr["exitTime"]), ("stop_gap", 94, stamp))
        self.assertEqual((tr["stopPrice"], tr["targetPrice"]), (99, 102))
        self.assertAlmostEqual(tr["fundingCash"], -.01 * 95 * tr["quantity"])
        self.assertGreater(-tr["netPnl"], tr["plannedRisk"])
        data[-1].update(o=100, l=99.8, h=102)
        hit, = run(data, [event], fees, swing=True, risk_pct=.75)["trades"]
        self.assertEqual((hit["exitReason"], hit["exitPrice"]), ("target", 101.9))

    def test_limit_is_relative_to_current_equity_and_cannot_increase_exposure(self):
        data = bars(6)
        data[0].update(o=100, l=98)
        security = spec(lotSz="0.001", minSz="0.001")
        tr1, tr2 = run(data, [signal(), signal(T+FIVE)], definition=security,
                       swing=True, risk_pct=.75)["trades"]
        self.assertLess(tr2["quantity"], tr1["quantity"])
        self.assertLessEqual(tr2["plannedRisk"], .0075 * (700+tr1["netPnl"]))
        full, = run(data, swing=True, risk_pct=100)["trades"]
        self.assertEqual(full["quantity"], 6.9)
        abstain = run(data, swing=True, risk_pct=.01)
        self.assertEqual((abstain["trades"], abstain["metrics"]["skippedMinSize"]), ([], 1))

    def test_exact_risk_budget_boundary_allows_full_lot(self):
        exact, = run(bars(2), initial="189.85", swing=True, risk_pct=1)["trades"]
        below, = run(bars(2), initial="189.84999", swing=True, risk_pct=1)["trades"]
        self.assertEqual((exact["contracts"], exact["plannedRisk"]), (5, 1.8985))
        self.assertEqual(below["contracts"], 4.5)

    def test_invalid_controls_rejected(self):
        for value in (0, -1, True, 101, "NaN", float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                run(bars(1), risk_pct=value)
        with self.assertRaises(ValueError):
            run(bars(1), swing="false")
