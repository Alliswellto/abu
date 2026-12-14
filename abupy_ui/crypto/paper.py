"""Local paper account. USDT, 1x isolated margin, quantities in base currency."""
import json
import math
import re
import sqlite3
import time
from contextlib import closing
from decimal import Decimal
from uuid import UUID

TRADE_SYMBOLS = ("BTC", "ETH")
ACTIONS = {"spot": ("buy", "sell"),
           "perp": ("open_long", "close_long", "open_short", "close_short")}


def validated_order(order):
    market, symbol, action, quantity = (order.get(k) for k in ("market", "symbol", "action", "quantity"))
    if market not in ("spot", "perp") or symbol not in TRADE_SYMBOLS or action not in ACTIONS[market]:
        raise ValueError("请选择有效的市场、币种和操作。")
    if not isinstance(quantity, str) or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,8})?", quantity):
        raise ValueError("数量须为正数，最多 8 位小数。")
    amount = Decimal(quantity)
    if amount <= 0:
        raise ValueError("数量必须大于零。")
    try:
        key = str(UUID(str(order.get("id"))))
    except ValueError:
        raise ValueError("订单编号无效。") from None
    return key, market, symbol, action, amount


def settle(state, symbol, action, amount, price):
    side = action.split("_")[-1] if "_" in action else "spot"
    key = side + ":" + symbol
    positions = state["positions"]
    position = positions.get(key, {"qty": "0", "cost": "0"})
    held, cost, cash = (Decimal(value) for value in (position["qty"], position["cost"], state["cash"]))
    value = price * amount
    if action in ("buy", "open_long", "open_short"):
        if value > cash:
            raise ValueError("可用模拟资金不足。")
        cash -= value
        cost += value
        held += amount
    else:
        if amount > held:
            raise ValueError("可卖出或平仓的数量不足。")
        basis = cost if amount == held else cost * amount / held
        # An isolated short can lose at most the margin assigned to the closed quantity.
        cash += max(Decimal(0), 2 * basis - value) if side == "short" else value
        cost -= basis
        held -= amount
    if held:
        positions[key] = {"qty": str(held), "cost": str(cost)}
    else:
        del positions[key]
    state["cash"] = str(cash)


class Account:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS account (id INTEGER PRIMARY KEY, state TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS fills (id TEXT PRIMARY KEY, fill TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO account VALUES (1, ?)",
                       (json.dumps({"cash": "100000", "positions": {}}),))

    @staticmethod
    def _balances(db):
        return json.loads(db.execute("SELECT state FROM account WHERE id=1").fetchone()[0])

    def state(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN")
            state = self._balances(db)
            rows = db.execute("SELECT fill FROM fills ORDER BY rowid DESC LIMIT 20")
            state["fills"] = [json.loads(row[0]) for row in rows]
            return state

    def execute(self, order, get_quote):
        key, market, symbol, action, amount = validated_order(order)
        details = dict(id=key, market=market, symbol=symbol, action=action, quantity=str(amount))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT fill FROM fills WHERE id=?", (key,)).fetchone()
            if previous:
                fill = json.loads(previous[0])
                if any(fill[k] != v for k, v in details.items()):
                    raise ValueError("此订单编号已用于其他订单。")
                return fill
            quote = get_quote(market, symbol) or {}
            ts, price = quote.get("ts"), quote.get("price")
            if (not isinstance(ts, (int, float)) or not -5000 <= time.time() * 1000 - ts <= 60_000
                    or not isinstance(price, (float, int)) or not math.isfinite(price) or price <= 0):
                raise ValueError("该市场暂无有效实时报价，请稍后再试。")
            price = Decimal(str(price))
            state = self._balances(db)
            settle(state, symbol, action, amount, price)
            fill = dict(details, price=str(price), ts=int(time.time() * 1000), quoteTs=int(ts))
            db.execute("UPDATE account SET state=? WHERE id=1", (json.dumps(state),))
            db.execute("INSERT INTO fills VALUES (?, ?)", (key, json.dumps(fill)))
            return fill
