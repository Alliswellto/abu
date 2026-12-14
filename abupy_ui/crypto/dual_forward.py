"""Persistent 700-USDT shared long/short paper account for the dual90 gate."""

import json
import logging
import math
import sqlite3
import threading
from contextlib import closing
from decimal import Decimal
from http.client import HTTPException

from . import contract_replay as contracts
from .contract_data import forward_settlement, forward_terms
from .dual_gate import SCOPE, decision_chart
from .dual_strategy import INITIAL, MAX_HOLD, MINUTE, SIGNS, _close, _net_mark
from .forward import _now

LOG = logging.getLogger(__name__)
MAX_AGE = 30_000
EXIT_LABEL = {"stop": "止损", "target": "止盈", "timeout": "持仓满 120 分钟"}


def _initial(now):
    return dict(startedAt=now, sessionAfter=now, updatedAt=None, lastObservedAt=None, lastBarEnd=None,
                lastMark=None, pending=None, position=None, settled=INITIAL, fees=0.0, slippage=0.0,
                counts=dict.fromkeys(SIGNS, 0), wins=dict.fromkeys(SIGNS, 0), peak=INITIAL,
                maxDrawdownPct=0.0, status="等待 5 分钟收盘线与公开报价")


def _due(s):
    pos = s["position"] or s.get("pendingTrade")
    if pos and "nextFundingTime" in pos and pos["nextFundingTime"] <= pos.get("exitTime", s["updatedAt"]):
        return pos["entryTime"], pos["nextFundingTime"]
    return None


def _execution(s):
    pending = s["pending"]
    pos = s["position"] or s.get("pendingTrade")
    terms = pos or s.get("terms") or {}
    due = _due(s)
    if due:
        state = "waiting_funding"
        detail = ("已锁定离场报价，待结算后计入胜负" if s.get("pendingTrade") else "持仓仍跟踪退出，资金费待结算")
        detail += " · 等待实际费率和结算分钟标记开盘价"
    elif pos and "contracts" not in pos:
        state, detail = "legacy", "旧版持仓按原规则退出，新仓将按合约规格模拟"
    elif pending and not terms:
        state, detail = "waiting_spec", "等待有效的 OKX 合约规格与资金费日程，暂不开仓"
    elif pending or pos:
        state, detail = "ready", "按 OKX 合约面值、张数步长及报价单位撮合，计入双边手续费、滑点和已结算资金费"
    else:
        state, detail = "idle", "等待合格信号，入场前核验 OKX 合约规格与资金费日程"
    return dict(state=state, detail=detail, pendingFunding=bool(due), instrument=terms.get("instrument"),
                instrumentAsOf=terms.get("instrumentAsOf"))


def _restore(pos):
    # SQLite JSON uses numbers. Restore the fields used by the Decimal execution engine.
    return dict(pos, **{k: Decimal(str(pos[k])) for k in
                        ("quantity", "entryPrice", "entryFee", "slippage", "fundingCash")})


def _exit(pos):
    if "contracts" not in pos:
        return _close(pos, pos["exitReason"], pos["exitReference"], pos["exitTime"])
    return contracts._out(contracts._settle_trade(_restore(pos), pos["exitReason"], pos["exitReference"],
                                                   pos["exitTime"], Decimal(pos["instrument"]["tickSz"])))


def _equity(s):
    pos = s["position"]
    if s.get("pendingTrade"):
        return s["settled"] + _exit(s["pendingTrade"])["netPnl"]
    if pos and "contracts" in pos:
        return s["settled"] + float(contracts._net_mark(_restore(pos), Decimal(str(s["lastMark"]))))
    return s["settled"] + (_net_mark(pos, s["lastMark"]) if pos else 0.0)


def _mark(s, equity):
    # Do not record provisional gains as a new peak while a settlement is missing.
    s["peak"] = max(s["peak"], equity)
    s["maxDrawdownPct"] = max(s["maxDrawdownPct"], 100 * (s["peak"] - equity) / s["peak"])


def _summary(s):
    counts, wins = s["counts"], s["wins"]
    n, w = sum(counts.values()), sum(wins.values())
    equity, pos = _equity(s), s["position"]
    cash = pos.get("unusedCash", 0.0) if pos else (0.0 if s.get("pendingTrade") else s["settled"])
    return dict(initial=INITIAL, equity=equity, cash=cash, pnl=equity - INITIAL,
                fundingCash=s.get("fundingCash", 0.0), skippedMinSize=s.get("skippedMinSize", 0),
                realizedPnl=s["settled"] - INITIAL, unrealizedPnl=equity - s["settled"], tradeCount=n,
                wins=w, winRate=100 * w / n if n else None,
                byDirection={side: dict(tradeCount=c, wins=wins[side], winRate=100 * wins[side] / c if c else None)
                             for side, c in counts.items()}, maxDrawdownPct=s["maxDrawdownPct"],
                fees=s["fees"], slippage=s["slippage"], exposure=pos["quantity"] * s["lastMark"] if pos else 0.0,
                position=pos)


def _quote(quote, now, s):
    if not isinstance(quote, dict):
        return None
    ts, price = quote.get("ts"), quote.get("price")
    if (type(ts) not in (int, float) or not math.isfinite(ts) or ts != int(ts)
            or ts < s["sessionAfter"] or ts <= (s["lastObservedAt"] or 0) or not 0 <= now - ts <= MAX_AGE
            or type(price) not in (int, float) or not math.isfinite(price) or price <= 0):
        return None
    return int(ts), price


def _decision(bars, now):
    completed = [b for b in bars if b.get("closed") is True and b["end"] <= now]
    chart = decision_chart(completed, SCOPE)
    q = chart["qualification"]
    active = {side for side in SIGNS if q["inScope"] is True and q[side]["passed"] is True}
    boundary = completed[-1]["end"] if completed else None
    signal = chart["signals"][-1] if chart["signals"] else None
    if signal and signal.get("direction") in active and signal["time"] == boundary and 0 <= now - boundary <= MAX_AGE:
        return active, boundary, signal
    return active, boundary, None


def _record(db, kind, data):
    db.execute("INSERT INTO dual90_events (kind,data) VALUES (?,?)", (kind, json.dumps(data, ensure_ascii=False)))


def _fill(s, db, pos, ts, reference, kind, price, fee, reasons):
    slip = float(abs(Decimal(str(price)) - Decimal(str(reference))) * Decimal(str(pos["quantity"])))
    s["fees"] += fee
    s["slippage"] += slip
    _record(db, "fills", dict(type=kind, direction=pos["direction"], time=ts, signalTime=pos["signalTime"],
                              price=price, quantity=pos["quantity"], contracts=pos.get("contracts"),
                              fee=fee, slippage=slip, reasons=reasons))


def _manage(s, db, ts, price):
    pos = s["position"]
    d = SIGNS[pos["direction"]]
    if d * (price - pos["stopPrice"]) <= 0:
        why = "stop"
    elif d * (price - pos["targetPrice"]) >= 0:
        why = "target"
    elif ts >= pos["entryTime"] + MAX_HOLD:
        why = "timeout"
    else:
        return
    reasons = [f"{EXIT_LABEL[why]}，触发报价 {price:.8g}，止损 {pos['stopPrice']:.8g}，止盈 {pos['targetPrice']:.8g}"]
    # Exit immediately at the first valid trigger, even if the mark minute is not closed.
    pos.update(exitTime=ts, exitReference=price, exitReason=why, reasons=reasons)
    trade = _exit(pos)
    _fill(s, db, pos, ts, price, "exit", trade["exitPrice"], trade["exitFee"], reasons)
    s["position"] = None
    s["pendingTrade"] = pos
    if not _due(s):
        _finalize(s, db, trade)


def _finalize(s, db, trade):
    _record(db, "trades", trade)
    s["settled"] += trade["netPnl"]
    s["counts"][trade["direction"]] += 1
    s["wins"][trade["direction"]] += int(trade["netPnl"] > 0)
    s["pendingTrade"] = None


def _apply(s, db, tick):
    ts, price = tick
    s.update(lastObservedAt=ts, lastMark=price)
    signal, terms = s["pending"], s.get("terms")
    if s["position"]:
        _manage(s, db, ts, price)
    elif signal and terms and ts > max(signal["observedAt"], terms.get("termsAsOf", terms["instrumentAsOf"])):
        spec = contracts._spec(SCOPE[0], terms["instrument"])
        pos, below_min = contracts._enter(SCOPE[0], spec, signal, price, Decimal(str(s["settled"])))
        if pos:
            pos = contracts._out(pos)
            pos.update(terms, entryTime=ts, entryReasons=signal["reasons"])
            if ts >= pos["nextFundingTime"]:
                pos["nextFundingTime"] += pos["fundingInterval"]
            s["position"] = pos
            _fill(s, db, pos, ts, price, "entry", pos["entryPrice"], pos["entryFee"], pos["entryReasons"])
        elif below_min:
            s["skippedMinSize"] = s.get("skippedMinSize", 0) + 1
        s["pending"] = None
    if not _due(s):
        _mark(s, _equity(s))


def _fund(s, db, stamp, payment):
    key = "position" if s["position"] else "pendingTrade"
    pos = _restore(s[key])
    contracts._fund(pos, stamp, payment)
    pos["nextFundingTime"] += pos["fundingInterval"]
    s[key] = contracts._out(pos)
    s["fundingCash"] = s.get("fundingCash", 0.0) + float(pos["fundingEvents"][-1]["cash"])
    _mark(s, s["settled"] + float(contracts._net_mark(pos, payment[1])))
    if not _due(s):
        if key == "pendingTrade":
            _finalize(s, db, _exit(s[key]))
        _mark(s, _equity(s))


class DualForwardTrial:
    def __init__(self, path):
        self.path = path
        self._stop = threading.Event()
        self._worker = None
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS dual90_trial (id INTEGER PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS dual90_events (kind TEXT NOT NULL, data TEXT NOT NULL)")
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO dual90_trial VALUES (1,?)", (json.dumps(_initial(_now())),))
            self._new_session(db)

    @staticmethod
    def _load(db):
        return json.loads(db.execute("SELECT data FROM dual90_trial WHERE id=1").fetchone()[0])

    @staticmethod
    def _save(db, state):
        db.execute("UPDATE dual90_trial SET data=? WHERE id=1", (json.dumps(state, ensure_ascii=False),))

    def _new_session(self, db):
        s = self._load(db)
        s.update(sessionAfter=max(s["sessionAfter"], _now()), pending=None, status="等待本次启动后的新报价")
        self._save(db, s)

    def snapshot(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN")
            s = self._load(db)
            data = dict(zip(("symbol", "venue", "market", "interval"), SCOPE))
            data.update(profile="dual90", status=s["status"], execution=_execution(s), startedAt=s["startedAt"],
                        lastObservedAt=s["lastObservedAt"], updatedAt=s["updatedAt"], summary=_summary(s))
            for kind in ("trades", "fills"):
                rows = db.execute("SELECT data FROM dual90_events WHERE kind=? ORDER BY rowid DESC LIMIT 20", (kind,))
                data[kind] = list(reversed([json.loads(row[0]) for row in rows]))
        if data["execution"]["state"] == "waiting_spec":
            data["status"] = "已观察合格信号，等待核验合约规格"
        if data["updatedAt"] and _now() - data["updatedAt"] > 60_000:
            data["status"] = "等待恢复行情采样"
        return data

    def observe(self, bars, quote, now):
        try:
            active, boundary, signal = _decision(bars, now)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            # Entry requires current evidence. An existing position still has its frozen exits.
            LOG.warning("Cannot read dual90 entry eligibility", exc_info=True)
            active, boundary, signal = set(), None, None
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            s = self._load(db)
            if now < s["sessionAfter"] or now <= (s["updatedAt"] or 0):
                return
            pending = s["pending"]
            if pending and (not signal or pending["time"] != signal["time"]
                            or pending["direction"] != signal["direction"]):
                s["pending"] = None
            if boundary is not None and boundary > (s["lastBarEnd"] or 0):
                s["lastBarEnd"] = boundary
                if (signal and boundary > s["sessionAfter"] and not s["position"]
                        and not s.get("pendingTrade") and s["settled"] > 0):
                    s["terms"] = None
                    s["pending"] = dict(signal, observedAt=now)
            s["updatedAt"] = now
            if s["pending"] and s.get("terms") and now - s["terms"]["instrumentAsOf"] > MAX_AGE:
                s["terms"] = None
            tick = _quote(quote, now, s)
            if tick:
                _apply(s, db, tick)
            stale = not s["lastObservedAt"] or now - s["lastObservedAt"] > MAX_AGE
            if s["position"]:
                s["status"] = "持仓中，等待恢复新鲜报价" if stale else "持仓中，跟踪止损、止盈与时间退出"
            elif s.get("pendingTrade"):
                s["status"] = "已离场 · 资金费尚未结算，净收益暂估"
            elif not active:
                s["status"] = "观望 · 多空均无通过 90% 验证的方向"
            elif s["pending"]:
                s["status"] = "已观察合格信号，等待下一笔新报价"
            elif stale:
                s["status"] = "等待新鲜报价"
            else:
                s["status"] = "观望 · 等待已验证方向的新收盘信号"
            self._save(db, s)
        self._refresh(s, now)

    def _refresh(self, previous, now):
        # Public reads never hold a ledger lock. Retry on the next observation.
        # Re-check the signal or settlement identity under lock before posting it.
        due = _due(previous)
        pending = previous["pending"]
        try:
            if due and now >= due[1] + MINUTE:
                row = forward_settlement(SCOPE[0], due[1])
                payment = contracts._settlements([row], due[1], due[1] + MINUTE)[due[1]]
            elif pending and not previous.get("terms"):
                terms = forward_terms(SCOPE[0], now)
            else:
                return
        except (OSError, HTTPException, KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
            LOG.warning("Waiting for OKX contract data before posting dual90 ledger event", exc_info=True)
            return
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            s = self._load(db)
            if due:
                if _due(s) != due:
                    return
                _fund(s, db, due[1], payment)
                if not s["position"] and not s.get("pendingTrade"):
                    s["status"] = "资金费已结算 · 等待新的合格信号"
            elif s["pending"] == pending and not s.get("terms"):
                s["terms"] = terms
            self._save(db, s)

    def start(self, chart, quote):
        if self._worker and self._worker.is_alive():
            return
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._new_session(db)
        self._stop.clear()

        def run():
            while not self._stop.is_set():
                bars, sample = [], None
                try:
                    bars = chart(*SCOPE, "dual90")["bars"]
                except Exception:
                    LOG.warning("Could not sample dual90 candles", exc_info=True)
                try:
                    sample = quote()
                except Exception:
                    LOG.warning("Could not sample dual90 quote", exc_info=True)
                if self._stop.is_set():
                    return
                try:
                    self.observe(bars, sample, _now())
                except Exception:
                    LOG.exception("Could not update dual90 paper account")
                self._stop.wait(3)
        self._worker = threading.Thread(target=run, name="dual90-paper-trial", daemon=True)
        self._worker.start()

    def stop(self):
        self._stop.set()
        if self._worker:
            self._worker.join(timeout=1)
