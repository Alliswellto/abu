import json
import unittest

from abupy_ui.crypto import contract_replay as engine
from abupy_ui.crypto.entry_study import (COST_PLAN, PLAN, REPORTS, audit, check_plan,
                                         cost_gate, markdown, replay, screened)
from abupy_ui.crypto.tests.test_contract_replay import T, MINUTE, bars, spec, signal


def simulate(fee="0.001", timing="touch", close=100.1):
    data = bars(80)
    for bar in data[1:]:
        bar.update(h=max(close,100.01), c=close)
    market = engine._prepare({"BTC": dict(bars=data, funding=[], instrument=spec())}, T, T+80*MINUTE)
    events = {"BTC": [dict(signal(), level=100)]}
    exits = {"BTC": {"long": {T+70*MINUTE}}}
    rule = dict(events=events, timing=timing, early_exits=exits, fee_rate=fee)
    return replay(market, rule)


class EntryCostTest(unittest.TestCase):
    def test_fees_change_risk_sizing_and_both_fills_not_slip(self):
        regular, reduced, free = (simulate(fee)["trades"][0] for fee in (.001, .0005, 0))
        self.assertLess(regular["quantity"], free["quantity"])
        for row, rate in ((regular,.001), (reduced,.0005), (free,0)):
            self.assertAlmostEqual(row["fees"], (row["entryPrice"]+row["exitPrice"])*rate*row["quantity"])
            self.assertLessEqual(row["plannedRisk"], 5.25)
            self.assertGreater(row["slippage"], 0)
        self.assertEqual(simulate()["trades"][0], regular)
        for value in (-1, 1, "NaN", None):
            with self.assertRaises(ValueError):
                simulate(value)

    def test_extension_keeps_stop_and_fill_and_uses_native_exit_after_one_hour(self):
        tr = simulate(timing="trail")["trades"][0]
        original = simulate()["trades"][0]
        for k in ("stopPrice", "entryTime", "quantity", "entryFee", "plannedRisk", "entryPrice"):
            self.assertEqual(tr[k], original[k])
        self.assertIsNone(tr["targetPrice"])
        self.assertEqual((tr["exitReason"],tr["exitTime"]), ("abu_exit",T+70*MINUTE))
        self.assertEqual((original["exitReason"],original["exitTime"]), ("timeout",T+60*MINUTE))

    def test_gross_and_net_are_distinct_and_cannot_double_count_costs(self):
        result = simulate()
        a = audit(result)
        self.assertEqual((a["grossWins"],a["erased"]), (1,1))
        self.assertAlmostEqual(a["grossPnl"], result["trades"][0]["quantity"]*.1)
        result["trades"][0]["netPnl"] -= result["trades"][0]["slippage"]
        with self.assertRaises(ValueError):
            audit(result)

    def test_gate_rejects_dependence_on_one_win_and_lookahead(self):
        result = simulate(close=102)
        self.assertGreater(result["metrics"]["netPnl"],0)
        gate = cost_gate(result, T, T+80*MINUTE)
        self.assertFalse(gate["passed"])
        raw = dict(events={"BTC": [1]}, timing="touch")
        self.assertEqual(screened(raw,gate,gate["end"])["events"], {"BTC":[]})
        self.assertEqual(raw["events"]["BTC"], [1])
        with self.assertRaises(ValueError):
            screened(raw,gate,gate["end"]-MINUTE)
        self.assertEqual(screened(raw,dict(gate,passed=True),gate["end"]), raw)

    def test_published_ledger_reconciles_and_preserves_original_control(self):
        check_plan()
        data = json.loads((REPORTS/"entry-study.json").read_text())
        self.assertEqual((data["planHash"], data["costPlanHash"]), (PLAN, COST_PLAN))
        self.assertEqual(markdown(data), (REPORTS/"entry-study.md").read_text())
        okx = data["windows"][0]["variants"]
        self.assertEqual(okx["baseline"]["trades"],255)
        self.assertAlmostEqual(okx["baseline"]["netPnl"],-293.50, places=2)
        p = okx["pullback"]
        self.assertEqual((p["trades"],p["grossWins"],p["erased"],p["wins"]), (277,118,21,97))
        self.assertEqual([round(x["netPnl"],2) for x in p["feeScenarios"]], [-179.69,-38.71])
        for w in data["windows"]:
            for m in w["variants"].values():
                self.assertLessEqual(m["gate"]["end"], w["start"])
                self.assertEqual(m["screened"]["trades"], m["trades"] if m["gate"]["passed"] else 0)
                self.assertEqual(m["trades"], len(m["fills"]))
                self.assertAlmostEqual(m["netPnl"], sum(t["netPnl"] for t in m["fills"]))
                self.assertAlmostEqual(m["grossPnl"]-m["fees"]-m["slippage"]+m["fundingCash"],m["netPnl"])
                self.assertAlmostEqual(m["equity"], 700 + m["netPnl"])
