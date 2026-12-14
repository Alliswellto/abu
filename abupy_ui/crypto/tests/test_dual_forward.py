import json
import sqlite3
import tempfile
import threading
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from abupy_ui.crypto.contract_replay import contract_replay
from abupy_ui.crypto.dual_forward import DualForwardTrial
from abupy_ui.crypto.dual_gate import SCOPE
from abupy_ui.crypto.dual_strategy import FIVE, MAX_HOLD, MINUTE, _close, _open


T = FIVE * 5_000_000


SPEC = dict(instId="BTC-USDT-SWAP", instType="SWAP", ctType="linear", settleCcy="USDT", ctValCcy="BTC",
            ctVal="0.01", ctMult="1", minSz="0.01", lotSz="0.01", tickSz="0.1")


def terms(symbol, now, due=T+480*MINUTE):
    assert symbol == "BTC"
    return dict(instrument=SPEC.copy(), instrumentAsOf=now, termsAsOf=now,
                nextFundingTime=due, fundingInterval=480*MINUTE)


def payment(stamp, rate="0.0001"):
    return dict(fundingTime=stamp, realizedRate=rate, markPrice="100.73")


def bar(end=T):
    return dict(t=end-FIVE, end=end, o=100, h=101, l=99, c=100, v=1, closed=True)


def event(end=T, side='long'):
    return dict(t=end-FIVE, time=end, price=100, direction=side, atr=0.4, score=3,
                type='watch', reasons=['合成收盘条件'])


def tick(ts, price=100):
    return dict(ts=ts, price=price)


def gate(bars, key, side='long', passed=True):
    assert key == SCOPE
    latest = event(bars[-1]['end'], side) if bars else None
    return dict(qualification=dict(inScope=True, long={'passed': passed and side=='long'},
                                   short={'passed': passed and side=='short'}),
                latest=latest, signals=[latest] if latest else [])


class DualForwardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'account.sqlite'
        self.clock = patch('abupy_ui.crypto.dual_forward._now',return_value=T-1000).start()
        self.addCleanup(patch.stopall)
        self.gate = patch('abupy_ui.crypto.dual_forward.decision_chart',side_effect=gate).start()
        self.terms = patch("abupy_ui.crypto.dual_forward.forward_terms", side_effect=terms).start()
        self.settlement = patch("abupy_ui.crypto.dual_forward.forward_settlement",
                                side_effect=lambda _, stamp: payment(stamp)).start()
        self.trial = DualForwardTrial(self.path)

    def enter(self, side='long'):
        self.gate.side_effect = lambda b,k: gate(b,k,side)
        self.trial.observe([bar()],tick(T+50,130),T+100)
        self.trial.observe([bar()],tick(T+101),T+200)
        return self.trial.snapshot()['summary']['position']

    def test_only_future_observed_quote_fills_same_gate_once(self):
        self.trial.observe([bar()],tick(T+100,500),T+100)
        self.assertFalse(self.trial.snapshot()['fills'])
        self.trial.observe([bar()],tick(T+100,400),T+101)
        self.trial.observe([bar()],tick(T+99,300),T+102)
        self.trial.observe([bar()],tick(T+500,200),T+103)
        self.assertFalse(self.trial.snapshot()['fills'])
        self.trial.observe([bar()],tick(T+104),T+105)
        state = self.trial.snapshot()
        self.assertEqual((state['profile'],state['interval']),('dual90','5m'))
        self.assertEqual(state['summary']['position']['entryTime'],T+104)
        self.assertAlmostEqual(state['summary']['position']['entryPrice'],100.1)
        self.assertEqual(state["execution"]["state"], "ready")
        self.assertEqual(state["execution"]["instrument"], SPEC)
        self.assertEqual(state["fills"][0]["contracts"], state["summary"]["position"]["contracts"])
        self.assertEqual(state["summary"]["cash"], state["summary"]["position"]["unusedCash"])
        self.terms.assert_called_once()
        self.settlement.assert_not_called()
        self.assertEqual(state['fills'][0]['signalTime'],T)
        self.trial.observe([bar()],tick(T+106),T+107)
        self.assertEqual(len(self.trial.snapshot()['fills']),1)

    def test_denied_both_or_revoked_while_pending_never_fills(self):
        self.trial.observe([bar()],tick(T+100),T+100)
        self.gate.side_effect = lambda b,k: gate(b,k,passed=False)
        self.trial.observe([bar()],tick(T+200),T+205)
        s = self.trial.snapshot()
        self.assertIn('观望',s['status'])
        self.assertEqual(s['summary']['equity'],700)
        self.assertFalse(s['fills'])
        self.gate.side_effect = gate
        self.trial.observe([bar()],tick(T+300),T+305)
        self.assertFalse(self.trial.snapshot()['fills'])

    def test_history_session_restart_and_expired_signals_do_not_open(self):
        self.trial.observe([bar()],None,T+5)
        self.clock.return_value = T+10
        self.trial = DualForwardTrial(self.path)
        self.trial.observe([bar()],tick(T+11),T+12)
        self.assertFalse(self.trial.snapshot()['fills'])
        self.trial.observe([bar(T+FIVE)],None,T+FIVE+2)
        self.trial.observe([bar(T+FIVE)],tick(T+FIVE+31000),T+FIVE+31001)
        self.trial.observe([bar(T+2*FIVE)],tick(T+2*FIVE+31000),T+2*FIVE+31001)
        self.assertFalse(self.trial.snapshot()['fills'])
        self.assertIsNone(self.trial.snapshot()['summary']['position'])

    def test_restarted_position_uses_fresh_tick_even_without_bars_and_can_exit_once(self):
        position = self.enter('short')
        self.assertEqual(position['direction'],'short')
        self.clock.return_value = T+500
        second = DualForwardTrial(self.path)
        self.gate.side_effect = lambda b,k: gate(b,k,passed=False)
        second.observe([],tick(T+400,120),T+510)
        self.assertEqual(second.snapshot()['summary']['tradeCount'],0)
        second.observe([],tick(T+501,120),T+51001)
        self.assertEqual(second.snapshot()['summary']['tradeCount'],0)
        second.observe([],tick(T+51003,120),T+51005)
        self.trial.observe([bar()],tick(T+51003,120),T+51006)
        s = second.snapshot()
        self.assertEqual((len(s['trades']),len(s['fills'])),(1,2))
        tr = s['trades'][0]
        expected = position['quantity'] * (99.9 - 120.1) - tr['fees']
        self.assertEqual(tr['exitReason'],'stop')
        self.assertAlmostEqual(tr['netPnl'], expected)
        self.assertEqual(tr['exitPrice'], 120.1)
        self.assertAlmostEqual(s['summary']['fees'],tr['fees'])
        self.assertAlmostEqual(s['summary']['equity'],700+tr['netPnl'])
        self.assertEqual(s['summary']['byDirection']['short']['winRate'],0)

    def test_two_workers_cannot_fill_the_same_tick_twice(self):
        other = DualForwardTrial(self.path)
        self.trial.observe([bar()],tick(T+10),T+10)
        barrier = threading.Barrier(2)
        errors = []
        def consume(trial):
            try:
                barrier.wait(1)
                trial.observe([bar()],tick(T+12),T+13)
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=consume,args=(trial,)) for trial in (self.trial,other)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(2)
        self.assertFalse(errors)
        self.assertEqual(len(other.snapshot()['fills']),1)

    def test_cutoff_rejects_future_bars_and_stale_or_invalid_quotes(self):
        self.trial.observe([bar()],tick(T-10),T-9)
        self.trial.observe([bar()],tick(T+1,float('nan')),T+2)
        self.trial.observe([bar()],tick(T+4,-20),T+5)
        self.trial.observe([bar()],dict(ts="invalid",price=100),T+6)
        self.trial.observe([bar()],tick(T-5,100),T+7)
        self.assertFalse(self.trial.snapshot()['fills'])
        self.trial.observe([bar()],tick(T+30001),T+30002)
        self.assertFalse(self.trial.snapshot()['fills'])

    def test_timeout_uses_actual_entry_time_and_stale_quote_cannot_exit(self):
        pos = self.enter()
        t = pos['entryTime'] + MAX_HOLD
        self.trial.observe([],tick(t-1),t)
        self.assertTrue(self.trial.snapshot()['summary']['position'])
        self.trial.observe([],tick(t+1,105),t+40_000)
        self.assertTrue(self.trial.snapshot()['summary']['position'])
        self.trial.observe([],tick(t+41_000),t+41_001)
        self.assertEqual(self.trial.snapshot()['trades'][0]['exitReason'],'timeout')

    def test_headless_loop_reads_fixed_venue_and_quote(self):
        sampled = threading.Event()
        def chart(*scope):
            self.assertEqual(scope,(*SCOPE,'dual90'))
            return dict(bars=[])
        def quoted():
            sampled.set()
            return tick(T-1000)
        self.trial.start(chart,quoted)
        try:
            self.assertTrue(sampled.wait(1))
        finally:
            self.trial.stop()

    def test_ledger_isolated_and_close_reinvests_with_one_position(self):
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE forward_trial (id INTEGER PRIMARY KEY,data TEXT NOT NULL)')
            db.execute("INSERT INTO forward_trial VALUES (1,'old')")
        self.enter()
        self.trial.observe([bar()],tick(T+210,110),T+211)
        s = self.trial.snapshot()['summary']
        self.assertEqual(s['byDirection']['long']['wins'],1)
        self.assertGreater(s['equity'],700)
        self.trial.observe([bar(T+FIVE)],tick(T+FIVE),T+FIVE+1)
        self.trial.observe([bar(T+FIVE)],tick(T+FIVE+2),T+FIVE+3)
        pos = self.trial.snapshot()['summary']['position']
        lots = Decimal(str(s["equity"])) // Decimal("0.01002001")
        self.assertEqual(pos["quantity"], float(lots * Decimal("0.0001")))
        self.assertTrue(0 <= pos["unusedCash"] < 0.01002001)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT data FROM forward_trial WHERE id=1").fetchone()[0],'old')

    def test_unqualified_and_idle_do_no_contract_io(self):
        self.gate.side_effect = lambda b, k: gate(b, k, passed=False)
        self.trial.observe([bar()], tick(T+1), T+2)
        self.trial.observe([], tick(T+FIVE), T+FIVE+1)
        self.assertEqual(self.trial.snapshot()["execution"]["state"], "idle")
        self.terms.assert_not_called()
        self.settlement.assert_not_called()

    def test_missing_spec_retries_and_requires_fresh_quote_after_read(self):
        self.terms.side_effect = [OSError("offline"), terms("BTC", T+99)]
        with self.assertLogs("abupy_ui.crypto.dual_forward", level="WARNING"):
            self.trial.observe([bar()], tick(T+1), T+2)
        self.assertEqual(self.trial.snapshot()["execution"]["state"], "waiting_spec")
        self.trial.observe([bar()], tick(T+30), T+31)
        self.trial.observe([bar()], tick(T+98), T+100)
        self.assertFalse(self.trial.snapshot()["fills"])
        self.trial.observe([bar()], tick(T+101), T+102)
        self.assertEqual(self.trial.snapshot()["fills"][0]["time"], T+101)
        self.assertEqual(self.terms.call_count, 2)

    def test_no_entry_if_under_minimum_size(self):
        spec = terms("BTC", T+10)
        spec["instrument"]["minSz"] = "1000"
        self.terms.side_effect = [spec]
        self.assertIsNone(self.enter())
        self.trial.observe([bar()], tick(T+300, 10), T+301)
        snap = self.trial.snapshot()
        self.assertEqual(snap["summary"]["skippedMinSize"], 1)
        self.assertFalse(snap["fills"])
        self.assertEqual(snap["summary"]["cash"], 700)

    def test_carried_short_credits_funding_once_and_matches_replay(self):
        due = T+MINUTE
        self.terms.side_effect = [terms("BTC", T+10, due)]
        pos = self.enter("short")
        self.trial.observe([], tick(due), due)
        self.settlement.assert_not_called()
        self.trial.observe([], tick(due+MINUTE), due+MINUTE)
        self.trial.observe([], tick(due+MINUTE+1), due+MINUTE+1)
        snap = self.trial.snapshot()
        gain = pos["quantity"] * 100.73 * 0.0001
        self.assertAlmostEqual(snap["summary"]["fundingCash"], gain)
        self.assertAlmostEqual(snap["summary"]["equity"], 700 - 0.1*pos["quantity"] - pos["entryFee"] + gain)
        self.trial.observe([], tick(due+MINUTE+2, 97), due+MINUTE+3)
        self.settlement.assert_called_once_with("BTC", due)
        snap = self.trial.snapshot()
        trade, = snap["trades"]
        minutes = [dict(t=T+i*MINUTE, end=T+(i+1)*MINUTE, closed=True, o=p, c=p, h=p, l=p, v=1)
                   for i, p in enumerate((100, 100, 97))]
        replay = contract_replay(minutes, [event(side="short")], SPEC, [payment(due)], start=T, end=T+3*MINUTE)
        for k in ("entryPrice", "entryFee", "contracts", "quantity", "exitPrice", "exitFee", "fees", "fundingCash",
                  "slippage", "unusedCash", "fundingEvents", "netPnl", "netReturnPct"):
            self.assertEqual(trade[k], replay["trades"][0][k], k)
        self.assertAlmostEqual(snap["summary"]["equity"], replay["summary"]["equity"])

    def test_delayed_debit_locks_exit_blocks_reentry_and_retries_after_restart(self):
        due = T+MINUTE
        self.terms.side_effect = [terms("BTC", T+10, due)]
        self.settlement.side_effect = [ValueError("not ready"), payment(due, "0.02")]
        pos = self.enter()
        self.trial.observe([], tick(due, 102), due)
        snap = self.trial.snapshot()
        self.assertEqual(snap["execution"]["state"], "waiting_funding")
        self.assertTrue(snap["execution"]["pendingFunding"])
        self.assertIsNone(snap["summary"]["position"])
        self.assertEqual(len(snap["fills"]), 2)
        self.assertFalse(snap["trades"])
        self.settlement.assert_not_called()
        with self.assertLogs("abupy_ui.crypto.dual_forward", level="WARNING"):
            self.trial.observe([bar(T+FIVE)], tick(T+FIVE, 80), T+FIVE)
        self.assertEqual(self.trial.snapshot()["summary"]["tradeCount"], 0)
        self.clock.return_value = T+FIVE+1
        other = DualForwardTrial(self.path)
        other.observe([], None, T+FIVE+2)
        self.trial.observe([], tick(T+FIVE+3, 90), T+FIVE+4)
        snap = other.snapshot()
        trade, = snap["trades"]
        self.assertEqual((trade["exitTime"], trade["exitReference"]), (due, 102))
        self.assertEqual(len(snap["fills"]), 2)
        self.assertEqual(len(trade["fundingEvents"]), 1)
        self.assertEqual(snap["summary"]["wins"], 0)  # Fee flips provisional win to a loss.
        self.assertAlmostEqual(trade["fundingCash"], -pos["quantity"] * 100.73 * 0.02)
        self.assertAlmostEqual(snap["summary"]["equity"], 700 + trade["netPnl"])
        self.assertFalse(snap["execution"]["pendingFunding"])
        self.assertEqual(self.settlement.call_count, 2)
        self.terms.assert_called_once()

    def test_first_tick_on_settlement_is_not_charged_as_carried(self):
        self.terms.side_effect = [terms("BTC", T+10, T+101)]
        pos = self.enter()
        self.assertEqual(pos["nextFundingTime"], T+101+480*MINUTE)
        self.trial.observe([], tick(T+FIVE, 110), T+FIVE+1)
        self.assertEqual(self.trial.snapshot()["summary"]["fundingCash"], 0)
        self.settlement.assert_not_called()

    def test_old_fractional_position_closes_without_repricing_or_reset(self):
        pos = _open(event(), 100, 700)
        with sqlite3.connect(self.path) as db:
            old = json.loads(db.execute("SELECT data FROM dual90_trial WHERE id=1").fetchone()[0])
            old.update(position=pos, lastMark=100, lastObservedAt=T, updatedAt=T, fees=pos["entryFee"])
            db.execute("UPDATE dual90_trial SET data=? WHERE id=1", (json.dumps(old),))
        other = DualForwardTrial(self.path)
        self.assertEqual(other.snapshot()["execution"]["state"], "legacy")
        other.observe([], tick(T+2, 110), T+3)
        self.assertEqual(other.snapshot()["trades"][0]["netPnl"], _close(pos, "target", 110, T+2)["netPnl"])
        self.terms.assert_not_called()
        self.settlement.assert_not_called()

    def test_concurrent_funding_reads_do_not_lock_exits_or_double_post(self):
        due = T+MINUTE
        self.terms.side_effect = [terms("BTC", T+10, due)]
        pos = self.enter()
        other = DualForwardTrial(self.path)
        started, release = threading.Event(), threading.Event()
        errors = []

        def read(symbol, stamp):
            if not started.is_set():
                started.set()
                if not release.wait(2):
                    raise AssertionError("the first reader held the ledger lock")
            return payment(stamp)

        def poll():
            try:
                self.trial.observe([], tick(due+MINUTE), due+MINUTE)
            except Exception as exc:
                errors.append(exc)

        self.settlement.side_effect = read
        first = threading.Thread(target=poll)
        first.start()
        try:
            self.assertTrue(started.wait(1))
            other.observe([], tick(due+MINUTE+1, 110), due+MINUTE+2)
        finally:
            release.set()
            first.join(2)
        self.assertFalse(first.is_alive())
        self.assertFalse(errors)
        snap = other.snapshot()
        trade, = snap["trades"]
        self.assertEqual(trade["exitTime"], due+MINUTE+1)
        self.assertEqual(len(trade["fundingEvents"]), 1)
        self.assertEqual(len(snap["fills"]), 2)
        self.assertAlmostEqual(snap["summary"]["fundingCash"], -pos["quantity"] * 100.73 * 0.0001)
        self.assertAlmostEqual(snap["summary"]["equity"], 700 + trade["netPnl"])
