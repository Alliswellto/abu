"""One persistent, public-data-only paper trial shared by all chart selections."""
import json
import logging
import sqlite3
import threading
import time
from contextlib import closing

from .strategy import analyze, execute_pending

LOG = logging.getLogger(__name__)
TRIAL = dict(symbol="BTC", venue="okx", market="perp", interval="1m")


def _now():
    return time.time_ns() // 1_000_000


class ForwardTrial:
    def __init__(self, path):
        self.path = path
        self._stop = threading.Event()
        self._worker = None
        self._session_start = _now()
        result = analyze([], "1m", market="perp", mode="forward", now=self._session_start,
                         trade_after=self._session_start)
        initial = dict(startedAt=self._session_start, lastObservedAt=None, updatedAt=None,
                       status="等待首个行情样本", summary=result["metrics"], state=result["state"])
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS forward_trial (id INTEGER PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS forward_events (kind TEXT NOT NULL, data TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO forward_trial VALUES (1, ?)", (json.dumps(initial),))

    def snapshot(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN")
            data = json.loads(db.execute("SELECT data FROM forward_trial WHERE id=1").fetchone()[0])
            data.pop("state")
            for kind in ("trades", "fills"):
                events = db.execute("SELECT data FROM forward_events WHERE kind=? ORDER BY rowid DESC LIMIT 20",
                                    (kind,))
                data[kind] = list(reversed([json.loads(row[0]) for row in events]))
        if data["updatedAt"] and _now() - data["updatedAt"] > 60_000:
            data["status"] = "等待恢复行情采样"
        return dict(TRIAL, **data)

    def observe(self, bars, quote, now):
        # A second terminal process can share this DB. Consume each observation
        # and append its executions together so restarts cannot duplicate trades.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            trial = json.loads(db.execute("SELECT data FROM forward_trial WHERE id=1").fetchone()[0])
            if (trial["updatedAt"] or 0) >= now:
                return
            state = trial["state"]
            result = analyze(bars, "1m", market="perp", mode="forward", state=state,
                             trade_after=max(trial["startedAt"], self._session_start), now=now)
            fresh_bar = any(b["closed"] and 0 <= now - b["end"] < 90_000 for b in bars)
            ts = quote.get("ts") if quote else None
            fresh_tick = (isinstance(ts, (float, int)) and 0 <= now - ts <= 30_000
                          and ts > (trial["lastObservedAt"] or 0))
            if fresh_tick and fresh_bar:
                result = execute_pending(result["state"], quote["price"], int(ts), now=now)
                trial["lastObservedAt"] = int(ts)
                trial["status"] = "正在跟踪"
            elif not fresh_bar:
                trial["status"] = "等待新的已收盘 K 线"
            elif not trial["lastObservedAt"] or now - trial["lastObservedAt"] > 30_000:
                trial["status"] = "等待新鲜报价"
            for kind in ("fills", "trades"):
                db.executemany("INSERT INTO forward_events VALUES (?, ?)",
                               ((kind, json.dumps(row, ensure_ascii=False)) for row in result[kind]))
            trial.update(state=result["state"], summary=result["metrics"], updatedAt=now)
            db.execute("UPDATE forward_trial SET data=? WHERE id=1", (json.dumps(trial, ensure_ascii=False),))

    def start(self, chart, quote):
        if self._worker is not None:
            return

        def run():
            while not self._stop.is_set():
                try:
                    packet = chart("BTC", "okx", "perp", "1m")
                    self.observe(packet["bars"], quote(), _now())
                except Exception:
                    LOG.exception("Forward paper trial could not sample market data")
                self._stop.wait(3)

        self._worker = threading.Thread(target=run, name="forward-paper-trial", daemon=True)
        self._worker.start()

    def stop(self):
        self._stop.set()
        if self._worker:
            self._worker.join(timeout=1)
