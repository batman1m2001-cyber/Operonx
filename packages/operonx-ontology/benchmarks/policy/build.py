"""Build shop.db: six customers, fifteen orders, their items. Today is 2026-12-03.

env -u VIRTUAL_ENV uv run python benchmarks/policy/build.py
"""

import sqlite3
from pathlib import Path

HERE = Path(__file__).resolve().parent

CUSTOMERS = [
    (1, "Ann Lee", "basic"), (2, "Binh Tran", "gold"), (3, "Carla Diaz", "basic"),
    (4, "Dev Patel", "gold"), (5, "Eva Novak", "basic"), (6, "Femi Ade", "basic"),
]  # fmt: skip
# order_id, customer, status, total, placed_on, delivered_on
ORDERS = [
    (1001, 1, "pending", 45.0, "2026-12-01", None),
    (1002, 1, "shipped", 120.0, "2026-11-28", None),
    (1003, 2, "delivered", 300.0, "2026-11-20", "2026-11-25"),
    (1004, 2, "delivered", 80.0, "2026-09-25", "2026-10-01"),
    (1005, 3, "delivered", 250.0, "2026-11-22", "2026-11-28"),
    (1006, 3, "cancelled", 60.0, "2026-11-15", None),
    (1007, 4, "pending", 500.0, "2026-12-02", None),
    (1008, 4, "delivered", 150.0, "2026-11-05", "2026-11-10"),
    (1009, 5, "shipped", 35.0, "2026-11-30", None),
    (1010, 5, "delivered", 90.0, "2026-10-28", "2026-11-03"),
    (1011, 5, "delivered", 90.0, "2026-10-27", "2026-11-02"),
    (1012, 6, "pending", 30.0, "2026-12-02", None),
    (1013, 6, "shipped", 75.0, "2026-11-29", None),
    (1014, 1, "delivered", 400.0, "2026-11-26", "2026-12-01"),
    (1015, 2, "pending", 220.0, "2026-12-03", None),
]


def build(path: Path = HERE / "shop.db") -> Path:
    path.unlink(missing_ok=True)
    with sqlite3.connect(path) as c:
        c.execute("create table customers (customer_id integer primary key, name text, tier text)")
        c.execute(
            "create table orders (order_id integer primary key, customer_id integer, status text,"
            " total real, placed_on text, delivered_on text, ship_address text)"
        )
        c.execute(
            "create table items (item_id integer primary key, order_id integer, sku text,"
            " price real, qty integer)"
        )
        c.execute("create table refunds (order_id integer, amount real)")
        c.executemany("insert into customers values (?,?,?)", CUSTOMERS)
        c.executemany(
            "insert into orders values (?,?,?,?,?,?,?)",
            [(*o, f"{o[0] % 97} Main St") for o in ORDERS],
        )
        items, n = [], 1
        for oid, _, _, total, _, _ in ORDERS:
            items.append((n, oid, f"SKU-{oid}", total, 1))
            n += 1
        c.executemany("insert into items values (?,?,?,?,?)", items)
    return path


if __name__ == "__main__":
    build()
