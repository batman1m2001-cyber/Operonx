"""B6: a Postgres connection as the source. The query runs in the database, not on a copy.

Needs ``OPERONX_TEST_PG_DSN`` (a throwaway server) and psycopg; skips otherwise.
"""

import os
import uuid

import pytest

import operonx_ontology as onto

PG = os.environ.get("OPERONX_TEST_PG_DSN", "")
pytestmark = pytest.mark.skipif(not PG, reason="set OPERONX_TEST_PG_DSN")

SHOP = """\
ontology: shop
objects:
  Customer:
    key: id
    properties: {id: int, name: str, tier: {enum: [basic, gold]}}
    bind: {table: customers}
  Order:
    key: id
    properties: {id: int, customer_id: int, status: str, total: decimal, promo: bool}
    bind: {sql: "select *, note like '%promo%' as promo from orders"}
links:
  customer: {from: Order, to: Customer, via: customer_id, inverse: orders}
"""


@pytest.fixture
def shop():
    psycopg = pytest.importorskip("psycopg")
    schema = f"onto_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(PG, autocommit=True) as conn:
        conn.execute(f"create schema {schema}")
        conn.execute(f"set search_path to {schema}")
        conn.execute("create table customers (id int, name text, tier text)")
        conn.execute(
            "create table orders (id int, customer_id int, status text, total numeric, note text)"
        )
        conn.execute("insert into customers values (1, 'Ann', 'gold'), (2, 'Bo', 'basic')")
        conn.execute(
            "insert into orders values (7, 1, 'pending', 40, 'promo may'),"
            " (8, 1, 'delivered', 100, ''), (9, 2, 'shipped', 25, '')"
        )
        o = onto.load(SHOP, sources={"default": conn})
        yield o, conn
        conn.execute(f"drop schema {schema} cascade")


def test_a_query_runs_in_postgres(shop, monkeypatch):
    o, _ = shop
    monkeypatch.setattr(o, "_materialize", None)  # a copy would fail the test
    r = o.query(
        {
            "object": "Customer",
            "select": ["name", "count(orders)", "sum(orders.total)"],
            "where": ["orders.status != 'cancelled'"],
            "order_by": ["-sum(orders.total)"],
        }
    )
    assert [(n, c, float(s)) for n, c, s in r.rows] == [("Ann", 2, 140.0), ("Bo", 1, 25.0)]
    # a parameter beside a binding that holds a % of its own
    r = o.query(
        {"object": "Order", "select": ["id"], "where": ["customer.tier = 'gold'", "promo = true"]}
    )
    assert r.rows == [(7,)]
    ann = o.scoped({"Customer": {"id": 1}, "Order": {"customer_id": 1}})
    assert ann.query({"object": "Order", "select": ["count()"]}).rows == [(2,)]


def test_check_reads_postgres(shop):
    o, conn = shop
    assert o.check() == []
    conn.execute("insert into orders values (7, 99, 'pending', 1, '')")
    assert [p.where for p in o.check()] == ["objects.Order.key", "links.customer"]
