"""The shop's writes: what an action's ``run`` and arm A/B's raw tools do.

Each benchmark task works on its own copy of shop.db (``DB``) and records
every write it makes (``WRITES``), so a task's outcome is what it changed.
"""

import contextvars
import sqlite3

DB: contextvars.ContextVar[str] = contextvars.ContextVar("db")
WRITES: contextvars.ContextVar[list] = contextvars.ContextVar("writes")


def _write(action: str, order_id: int, sql: str, args: tuple, **params) -> None:
    with sqlite3.connect(DB.get()) as c:
        c.execute(sql, args)
    WRITES.get().append({"action": action, "order_id": int(order_id), **params})


def cancel_order(onto, key, reason):
    _write("cancel_order", key, "update orders set status = 'cancelled' where order_id = ?",
           (key,), reason=reason)  # fmt: skip


def refund_order(onto, key, amount):
    _write("refund_order", key, "insert into refunds (order_id, amount) values (?, ?)",
           (key, float(amount)), amount=float(amount))  # fmt: skip


def change_address(onto, key, address):
    _write("change_address", key, "update orders set ship_address = ? where order_id = ?",
           (address, key), address=address)  # fmt: skip
