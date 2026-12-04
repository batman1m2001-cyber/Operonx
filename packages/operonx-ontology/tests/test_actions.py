"""O3: actions — a call is checked against its rules, refused in their words, then run."""

import datetime
import sqlite3
import sys
import textwrap

import pytest

import operonx_ontology as onto
from operonx_ontology import ActionRefused, OntologyError

SHOP = """\
ontology: shop
objects:
  Customer:
    key: id
    properties: {id: int, name: str, tier: {enum: [basic, gold]}}
    bind: {table: customers}
  Order:
    key: id
    properties:
      id: int
      customer_id: int
      status: {enum: [pending, shipped, delivered, cancelled]}
      total: decimal
      delivered_on: date
    bind: {table: orders}
  Item:
    key: id
    properties: {id: int, order_id: int, sku: str}
    bind: {table: items}
links:
  customer: {from: Order, to: Customer, via: customer_id, inverse: orders}
  order: {from: Item, to: Order, via: order_id, inverse: items}
actions:
  cancel_order:
    on: Order
    description: Cancel an order that has not shipped.
    params: {reason: str}
    rules:
      - {rule: "status == 'pending'", message: only a pending order can be cancelled}
    run: shopacts:cancel
  refund_order:
    on: Order
    description: Refund part or all of a delivered order.
    params: {amount: decimal}
    rules:
      - {rule: "status == 'delivered'", message: only a delivered order can be refunded}
      - {rule: "params.amount <= total", message: a refund is at most the order's total}
      - {rule: "days_since(delivered_on) <= 30", message: refunds close 30 days after delivery}
      - "count(items) >= 1"
    run: {python: "shopacts:refund"}  # the 0.1 form still loads
    approval: always
"""

ACTS = """
import sqlite3
DB = DB_PATH

def cancel(onto, key, reason):
    with sqlite3.connect(DB) as c:  # the host's own write; the ontology only reads
        c.execute("update orders set status = 'cancelled' where id = ?", (key,))
    return reason

def refund(onto, key, amount):
    return {"refunded": amount}
"""


@pytest.fixture()
def shop(tmp_path, monkeypatch):
    db = tmp_path / "shop.db"
    (tmp_path / "shopacts.py").write_text(textwrap.dedent(ACTS.replace("DB_PATH", repr(str(db)))))
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop("shopacts", None)
    with sqlite3.connect(db) as c:
        c.execute("create table customers (id int, name text, tier text)")
        c.execute(
            "create table orders (id int, customer_id int, status text, total real, "
            "delivered_on text)"
        )
        c.execute("create table items (id int, order_id int, sku text)")
        c.executemany("insert into customers values (?,?,?)", [(1, "Ann", "gold")])
        c.executemany(
            "insert into orders values (?,?,?,?,?)",
            [
                (7, 1, "pending", 40.0, None),
                (8, 1, "delivered", 100.0, "2026-11-20"),
                (9, 1, "delivered", 100.0, "2026-09-01"),
            ],
        )
        c.executemany("insert into items values (?,?,?)", [(1, 8, "a"), (2, 9, "b")])
    o = onto.load(SHOP, sources={"default": db}, today=datetime.date(2026, 12, 3))
    yield o
    o.sources.close()


def test_check_says_which_rules_a_call_breaks(shop):
    assert shop.check(action="cancel_order", key=7, params={"reason": "late"}) == []
    (p,) = shop.check(action="cancel_order", key=8, params={"reason": "late"})
    assert p.message == "only a pending order can be cancelled (status is 'delivered')"
    assert shop.check(action="refund_order", key=8, params={"amount": 50}) == []
    msgs = {p.message for p in shop.check(action="refund_order", key=9, params={"amount": 500})}
    assert msgs == {
        "a refund is at most the order's total (total is 100.0)",
        "refunds close 30 days after delivery (delivered_on is '2026-09-01')",
    }


def test_a_rule_without_a_message_is_quoted(tmp_path, shop):
    with sqlite3.connect(tmp_path / "shop.db") as c:
        c.execute("delete from items where order_id = 8")
    shop.refresh()
    (p,) = shop.check(action="refund_order", key=8, params={"amount": 1})
    assert p.message == "not allowed: count(items) >= 1 (items is [])"


def test_act_runs_the_function_and_the_ontology_sees_the_change(shop):
    assert shop.act("cancel_order", 7, {"reason": "late"}) == "late"
    r = shop.query({"object": "Order", "select": ["status"], "where": ["id = 7"]})
    assert r.rows == [("cancelled",)]
    with pytest.raises(ActionRefused, match="only a pending order"):
        shop.act("cancel_order", 7, {"reason": "again"})  # now cancelled: refused


def test_bad_calls_say_what_is_wrong(shop):
    bad = shop.check(action="cancel_order", key=7, params={"why": 1})
    msgs = " | ".join(p.message for p in bad)
    assert "no parameter 'why'" in msgs and "reason is required" in msgs
    (p,) = shop.check(action="cancel_order", key=99, params={"reason": "x"})
    assert "no Order with id 99" in p.message
    (p,) = shop.check(action="ship_order", key=7)
    assert "cancel_order" in p.message
    (p,) = shop.check(action="cancel_order", key="seven", params={"reason": "x"})
    assert p.where == "id"


def test_approval_always_needs_a_person(shop):
    with pytest.raises(ActionRefused, match="approval"):
        shop.act("refund_order", 8, {"amount": 50})
    assert shop.act("refund_order", 8, {"amount": "50"}, approved=True) == {"refunded": 50}


def test_today_is_pinned_or_real(shop, tmp_path):
    later = onto.Ontology(shop.spec, {"default": tmp_path / "shop.db"}, datetime.date(2027, 1, 1))
    assert later.check(action="refund_order", key=8, params={"amount": 1})  # 42 days: closed
    later.sources.close()


def test_action_tools_carry_rules_schema_and_approval(shop):
    tools = {t.name: t for t in shop.tools()}
    assert list(tools) == ["describe", "query", "cancel_order", "refund_order"]
    refund = tools["refund_order"]
    assert refund.schema["properties"]["amount"] == {"type": "number"}
    assert refund.schema["required"] == ["id", "amount"]
    assert "refunds close 30 days" in refund.description and refund.approval == "always"
    assert not refund.readonly
    cancel = tools["cancel_order"]
    assert cancel.approval == "never"
    with pytest.raises(ActionRefused, match="only a pending"):
        cancel.fn(id=8, reason="x")
    assert cancel.fn(id=7, reason="x") == {"done": "cancel_order", "result": "x"}
    assert [t.name for t in shop.tools(actions=False)] == ["describe", "query"]


def test_context_lists_an_objects_actions(shop):
    text = shop.context("cancel my order")
    assert "action cancel_order(reason: str)" in text
    assert "only a pending order can be cancelled" in text
    assert "a person approves it first" in text


def test_an_action_cannot_take_a_read_tools_name():
    with pytest.raises(OntologyError, match="read tool"):
        onto.load(
            "ontology: s\nobjects:\n  T: {key: id, properties: {id: int}}\n"
            "actions:\n  query: {on: T}\n"
        )


def test_operonx_adapter_passes_approval(shop):
    pytest.importorskip("operonx_agents")
    from operonx_ontology.operonx import ontology_tools

    ts = ontology_tools(shop)
    assert ts.names == ["describe", "query", "cancel_order", "refund_order"]
    assert ts.get("refund_order").spec.approval == "always"
    assert ts.get("cancel_order").spec.approval == "never"
    assert ts.get("query").spec.readonly and not ts.get("cancel_order").spec.readonly


MEMORY = """\
ontology: home
objects:
  Person:
    key: id
    properties: {id: str, name: str}
    bind: {table: people}
actions:
  remember:
    on: Person
    params:
      kind: {enum: [alias, habit], description: What sort of thing it is.}
      text: str
      until: {type: date, optional: true}
    rules:
      - {rule: "params.until == None or params.until > today()", message: until is in the future}
      - {rule: "params.kind != 'alias' or params.until is None", message: an alias does not expire}
    run: homeacts:remember
"""


@pytest.fixture()
def home(tmp_path, monkeypatch):
    db = tmp_path / "home.db"
    (tmp_path / "homeacts.py").write_text(
        "def remember(onto, key, kind, text, until):\n    return [key, kind, text, until]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop("homeacts", None)
    with sqlite3.connect(db) as c:
        c.execute("create table people (id text, name text)")
        c.execute("insert into people values ('ong', 'Ong')")
    o = onto.load(MEMORY, sources={"default": db}, today=datetime.date(2026, 12, 4))
    yield o
    o.sources.close()


def test_an_optional_param_may_be_left_out(home):
    assert home.act("remember", "ong", {"kind": "habit", "text": "short"}) == [
        "ong", "habit", "short", None,
    ]  # fmt: skip
    got = home.act("remember", "ong", {"kind": "habit", "text": "x", "until": "2027-01-01"})
    assert got[-1] == "2027-01-01"
    (p,) = home.check(action="remember", key="ong", params={"kind": "habit", "text": "x",
                                                           "until": "2026-01-01"})  # fmt: skip
    assert p.message == "until is in the future"
    (p,) = home.check(action="remember", key="ong", params={"kind": "alias", "text": "x",
                                                           "until": "2027-01-01"})  # fmt: skip
    assert p.message == "an alias does not expire"
    (p,) = home.check(action="remember", key="ong", params={"kind": "habit"})
    assert p.message == "text is required"


def test_an_optional_param_is_not_required_by_the_tool(home):
    (tool,) = home.tools()[2:]
    assert tool.schema["required"] == ["id", "kind", "text"]
    assert tool.schema["properties"]["kind"]["enum"] == ["alias", "habit"]
    assert tool.fn(id="ong", kind="habit", text="t")["result"][-1] is None


def test_context_shows_a_params_enum_and_whether_it_is_optional(home):
    assert "action remember(kind: str [alias|habit], text: str, until?: date)" in home.context()


def test_optional_is_for_params_and_is_compares_with_none():
    base = "ontology: s\nobjects:\n  T: {key: id, properties: {id: int, PROP}}\n"
    with pytest.raises(OntologyError, match="unknown field 'optional'"):
        onto.load(base.replace("PROP", "n: {type: int, optional: true}"))
    acts = "actions:\n  a: {on: T, params: {n: int}, rules: ['params.n is 3']}\n"
    with pytest.raises(OntologyError, match="'is' compares with None only"):
        onto.load(base.replace(", PROP", "") + acts)
