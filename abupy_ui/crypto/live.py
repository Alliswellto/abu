"""Persist the user's live order intent before dispatching it to a venue."""
import json
import re
import sqlite3
import time
from contextlib import closing
from decimal import Decimal
from uuid import UUID

from .live_errors import Rejected, Uncertain
from .paper import validated_order


class LiveOrders:
    def __init__(self, path, adapters=None):
        if adapters is None:
            from . import binance, okx
            adapters = {"okx": okx, "binance": binance}
        self.adapters = adapters
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS live_orders (
                id TEXT PRIMARY KEY, intent TEXT NOT NULL, result TEXT NOT NULL
            )""")

    def state(self):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT result FROM live_orders ORDER BY rowid DESC LIMIT 20")
            return {"venues": {k: a.configured() for k, a in self.adapters.items()},
                    "orders": [json.loads(row[0]) for row in rows]}

    def submit(self, body):
        key, market, symbol, action, _ = validated_order(body)
        if body.get("confirmed") is not True:
            raise ValueError("请先确认实盘委托。")
        venue, price = body.get("venue"), body.get("price")
        if not isinstance(venue, str) or venue not in self.adapters:
            raise ValueError("请选择交易所。")
        if (not isinstance(price, str) or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,8})?", price)
                or Decimal(price) <= 0):
            raise ValueError("请输入有效的 USDT 限价，最多 8 位小数。")
        order = dict(id=key, venue=venue, market=market, symbol=symbol, action=action,
                     price=price, quantity=body["quantity"])
        adapter = self.adapters[venue]
        # Commit first. After a timeout, crash or concurrent retry only a lookup is safe.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT intent,result FROM live_orders WHERE id=?", (key,)).fetchone()
            if row:
                if json.loads(row[0]) != order:
                    raise ValueError("此编号已经用于另一笔委托。")
                return json.loads(row[1])
            if not adapter.configured():
                raise ValueError("请先在本机配置该交易所的实盘 API 凭证。")
            client_id = UUID(key).hex
            result = dict(order, status="unknown", orderId="", clientId=client_id,
                          ts=int(time.time() * 1000), message="委托已记录，等待交易所确认。")
            db.execute("INSERT INTO live_orders VALUES (?, ?, ?)",
                       (key, json.dumps(order), json.dumps(result)))
        try:
            response = adapter.place(order, client_id)
            update = dict(orderId=response["orderId"], status="submitted", message="交易所已受理限价委托。")
        except Rejected as exc:
            update = dict(status="rejected", message=str(exc))
        except Uncertain as exc:
            update = dict(status="unknown", message=str(exc))
        except Exception:
            # Never return raw authentication/transport errors or resubmit on an ambiguous failure.
            update = dict(status="unknown", message="委托结果待确认，请查询交易所订单状态。")
        return self._save(key, update, result)

    def refresh(self, key):
        if not isinstance(key, str):
            raise ValueError("订单编号无效。")
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT intent,result FROM live_orders WHERE id=?", (key,)).fetchone()
        if not row:
            raise ValueError("未找到本地委托。")
        order, prior = map(json.loads, row)
        if prior["status"] == "rejected":
            return prior
        adapter = self.adapters[order["venue"]]
        if not adapter.configured():
            raise ValueError("查单需要该交易所的 API 凭证。")
        try:
            current = adapter.lookup(order, prior["clientId"])
        except (Rejected, Uncertain) as exc:
            raise ValueError(str(exc)) from None
        if not current:
            return dict(prior, message="交易所暂未返回此单，请稍后查询或到交易所核对。")
        return self._save(key, dict(status=current["status"], orderId=current["orderId"],
                                    message="已从交易所更新委托状态。"), prior)

    def _save(self, key, update, expected):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            latest = json.loads(db.execute("SELECT result FROM live_orders WHERE id=?", (key,)).fetchone()[0])
            # A concurrent lookup may already have observed a later execution state.
            if latest == expected or (latest["status"] == expected["status"] == "unknown"):
                latest.update(update)
                db.execute("UPDATE live_orders SET result=? WHERE id=?", (json.dumps(latest), key))
            return latest
