"""B1: a scoped caller reads and acts on its own rows only, and every act leaves a record."""

import sqlite3
import sys

import pytest

import operonx_ontology as onto
from operonx_ontology import ActionRefused, QueryError

SHOP = """\
ontology: shop
objects:
  Customer:
    key: id
    properties: {id: int, name: str}
    bind: BIND_CUSTOMER
  Order:
    key: id
    properties: {id: int, customer_id: int, status: {enum: [pending, shipped]}, total: decimal}
    bind: {table: orders}
  Item:
    key: id
    properties: {id: int, order_id: int, sku: str}
    bind: {table: items}
  Tag:
    key: name
    properties: {name: str}
    bind: {table: tags}
links:
  customer: {from: Order, to: Customer, via: customer_id, inverse: orders}
  order: {from: Item, to: Order, via: order_id, inverse: items}
  tags: {from: Order, to: Tag, bind: {table: order_tags}, many: true, inverse: tagged}
actions:
  cancel:
    on: Order
    rules: [{rule: "status == 'pending'", message: only a pending order can be cancelled}]
    run: scopeacts:cancel
  boom:
    on: Order
    run: scopeacts:boom
"""

ACTS = """
import sqlite3

def cancel(onto, key):
    with sqlite3.connect(DB_PATH) as c:
        c.execute("update orders set status = 'shipped' where id = ?", (key,))
    return "cancelled"

def boom(onto, key):
    raise RuntimeError("down")

def customers():
    return [{"id": 1, "name": "Ann"}, {"id": 2, "name": "Bo"}]
"""

MINE = {"Customer": {"id": 1}, "Order": {"customer_id": 1}, "Item": {"order": ...}}


@pytest.fixture(params=["on the source", "on a copy"])
def shop(request, tmp_path, monkeypatch):
    """The same shop twice: every binding SQL (the query runs on the source),
    and one python binding (the query runs on the in-memory copy)."""
    db = tmp_path / "shop.db"
    (tmp_path / "scopeacts.py").write_text(ACTS.replace("DB_PATH", repr(str(db))))
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop("scopeacts", None)
    with sqlite3.connect(db) as c:
        c.execute("create table customers (id int, name text)")
        c.execute("create table orders (id int, customer_id int, status text, total real)")
        c.execute("create table items (id int, order_id int, sku text)")
        c.execute("create table tags (name text)")
        c.execute("create table order_tags (order_id int, tag text)")
        c.executemany("insert into customers values (?,?)", [(1, "Ann"), (2, "Bo")])
        c.executemany(
            "insert into orders values (?,?,?,?)",
            [(7, 1, "pending", 40.0), (8, 1, "shipped", 100.0), (9, 2, "pending", 25.0)],
        )
        c.executemany("insert into items values (?,?,?)", [(1, 7, "a"), (2, 9, "b"), (3, 9, "c")])
        c.executemany("insert into tags values (?)", [("gift",), ("rush",)])
        c.executemany(
            "insert into order_tags values (?,?)", [(7, "gift"), (9, "gift"), (9, "rush")]
        )
    on_source = request.param == "on the source"
    bind = "{table: customers}" if on_source else "{python: 'scopeacts:customers'}"
    log = []
    o = onto.load(SHOP.replace("BIND_CUSTOMER", bind), sources={"default": db}, on_act=log.append)
    o.log = log
    yield o
    o.sources.close()


def rows(o, **q):
    return o.query(q).rows


def test_every_read_path_stops_at_the_callers_rows(shop):
    mine = shop.scoped(MINE, actor="ann")
    # the type itself, and a filter that names another caller's row
    assert rows(mine, object="Order", select=["id"], order_by=["id"]) == [(7,), (8,)]
    assert rows(mine, object="Order", select=["id"], where=["id = 9"]) == []
    assert rows(mine, object="Order", select=["count()", "sum(total)"]) == [(2, 140.0)]
    # a link forward, from a type scoped through it
    assert rows(mine, object="Item", select=["sku", "order.total"]) == [("a", 40.0)]
    bo = rows(mine, object="Item", select=["count()"], where=["order.customer.name = 'Bo'"])
    assert bo == [(0,)]
    # the inverse of a link
    assert rows(mine, object="Customer", select=["name", "count(orders)"]) == [("Ann", 2)]
    per_order = rows(mine, object="Order", select=["id", "count(items)"], order_by=["id"])
    assert per_order == [(7, 1), (8, 0)]
    # a link table, both ways, from a type left open
    tagged = rows(mine, object="Order", select=["id", "tags.name"], order_by=["id"])
    assert tagged == [(7, "gift")]
    by_tag = [("gift", 1), ("rush", 0)]
    assert rows(mine, object="Tag", select=["name", "count(tagged)"], order_by=["name"]) == by_tag
    # the whole ontology still sees everything
    everyone = rows(shop, object="Order", select=["id", "tags.name"], order_by=["id", "tags.name"])
    assert everyone == [(7, "gift"), (9, "gift"), (9, "rush")]  # an untagged order gives no row
    assert rows(shop, object="Order", select=["count()"]) == [(3,)]
    by_tag = [("gift", 2), ("rush", 1)]
    assert rows(shop, object="Tag", select=["name", "count(tagged)"], order_by=["name"]) == by_tag


def test_an_action_on_another_callers_row_finds_no_row(shop):
    mine = shop.scoped(MINE, actor="ann")
    (p,) = mine.check(action="cancel", key=9)
    assert p.message == "no Order with id 9"
    with pytest.raises(ActionRefused):
        mine.act("cancel", 9)
    assert rows(shop, object="Order", select=["status"], where=["id = 9"]) == [("pending",)]
    assert mine.act("cancel", 7) == "cancelled"
    assert rows(shop, object="Order", select=["status"], where=["id = 7"]) == [("shipped",)]


def test_the_tools_of_a_scoped_ontology_are_scoped(shop):
    tools = {t.name: t for t in shop.scoped(MINE).tools()}
    got = tools["query"].fn(object="Order", select=["id"], order_by=["id"])
    assert [list(r) for r in got["rows"]] == [[7], [8]]
    with pytest.raises(ActionRefused, match="no Order with id 9"):
        tools["cancel"].fn(id=9)


def test_scoping_again_only_narrows(shop):
    mine = shop.scoped(MINE)
    assert rows(mine.scoped({"Order": {"customer_id": 2}}), object="Order", select=["id"]) == []
    pending = mine.scoped({"Order": {"status": "PENDING"}})
    assert rows(pending, object="Order", select=["id"]) == [(7,)]
    assert rows(mine, object="Order", select=["count()"]) == [(2,)]


def test_a_scope_names_what_exists(shop):
    with pytest.raises(QueryError) as err:
        shop.scoped(
            {"Ordr": {"id": 1}, "Order": {"owner": 1, "tags": ...}, "Item": {"order_id": "x"}}
        )
    text = str(err.value)
    assert "no object type 'Ordr'" in text and "Order has no property 'owner'" in text
    assert "Order.tags: ... needs a via link from Order" in text and "order_id" in text


def test_every_act_leaves_a_record(shop):
    mine = shop.scoped(MINE, actor="ann")
    mine.act("cancel", 7)
    with pytest.raises(ActionRefused):
        mine.act("cancel", 8)
    with pytest.raises(ActionRefused):
        mine.act("cancel", 9)
    with pytest.raises(RuntimeError):
        shop.act("boom", 9)
    got = [(r["actor"], r["action"], r["key"], r["outcome"]) for r in shop.log]
    assert got == [
        ("ann", "cancel", 7, "done"),
        ("ann", "cancel", 8, "refused"),
        ("ann", "cancel", 9, "refused"),
        (None, "boom", 9, "failed"),
    ]
    assert shop.log[0]["result"] == "cancelled" and shop.log[0]["at"].endswith("+00:00")
    assert shop.log[1]["reasons"] == ["only a pending order can be cancelled (status is 'shipped')"]
    assert shop.log[3]["error"] == "RuntimeError: down"


def test_a_record_that_cannot_be_written_does_not_undo_the_action(shop, caplog):
    def broken(record):
        raise OSError("disk full")

    shop.on_act = broken
    assert shop.act("cancel", 7) == "cancelled"
    assert "on_act failed for cancel" in caplog.text
