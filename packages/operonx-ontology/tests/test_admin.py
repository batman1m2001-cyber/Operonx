"""The admin app (operonx-ontology/1): what a studio's Ontology tab reads."""

import asyncio
import json
import sqlite3

import pytest

import operonx_ontology as onto
from operonx_ontology import ActionRefused
from operonx_ontology.admin import API, ontology_admin_app, record_to

SHOP = """\
ontology: shop
objects:
  Customer:
    key: id
    properties: {id: int, name: str}
    bind: {table: customers}
  Order:
    key: id
    properties: {id: int, customer_id: int, status: {enum: [pending, shipped]}}
    bind: {table: orders}
links:
  customer: {from: Order, to: Customer, via: customer_id, inverse: orders}
actions:
  cancel:
    on: Order
    rules: [{rule: "status == 'pending'", message: only a pending order}]
"""


@pytest.fixture
def shop(tmp_path):
    db = tmp_path / "shop.db"
    with sqlite3.connect(db) as c:
        c.execute("create table customers (id int, name text)")
        c.execute("create table orders (id int, customer_id int, status text)")
        c.executemany("insert into customers values (?,?)", [(1, "Ann"), (2, "Bo")])
        c.executemany("insert into orders values (?,?,?)", [(7, 1, "pending"), (8, 1, "shipped")])
    file = tmp_path / "shop.yaml"
    file.write_text(SHOP)
    return file, db


def call(app, method, path, body=None, root=""):
    sent = []

    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode() if body else b""}

    async def send(message):
        sent.append(message)

    path, _, query = path.partition("?")
    scope = {"type": "http", "method": method, "path": root + path, "root_path": root,
             "query_string": query.encode()}  # fmt: skip
    asyncio.run(app(scope, receive, send))
    return sent[0]["status"], json.loads(sent[1]["body"])


def test_the_contract(shop):
    file, db = shop
    app = ontology_admin_app(file, {"default": db})
    assert call(app, "GET", "/.well-known/operonx-ontology", root="/ontology") == (
        200,
        {"api": API, "name": "shop", "file": "shop.yaml", "ok": True},
    )
    status, spec = call(app, "GET", "/spec")
    assert status == 200 and spec["name"] == "shop" and spec["problems"] == []
    assert spec["objects"]["Order"]["properties"]["status"]["enum"] == ["pending", "shipped"]
    assert spec["links"]["customer"] == {
        "from": "Order", "to": "Customer", "description": "", "via": "customer_id",
        "inverse": "orders", "many": False,
    }  # fmt: skip
    assert spec["actions"]["cancel"]["rules"][0]["message"] == "only a pending order"
    status, got = call(
        app, "POST", "/query", {"object": "Customer", "select": ["name", "count(orders)"]}
    )
    assert status == 200 and got["rows"] == [["Ann", 2], ["Bo", 0]] and "SELECT" in got["sql"]
    status, got = call(app, "POST", "/query", {"object": "Custmer", "select": ["name"]})
    assert status == 400 and "Customer" in got["issues"][0]
    assert call(app, "GET", "/check") == (200, {"problems": []})
    assert call(app, "GET", "/nothing")[0] == 404


def test_an_edit_shows_on_the_next_request_and_a_broken_file_is_an_answer(shop):
    file, db = shop
    app = ontology_admin_app(file, {"default": db})
    assert call(app, "GET", "/spec")[1]["ok"]
    file.write_text(SHOP.replace("to: Customer", "to: Custmer"))
    status, spec = call(app, "GET", "/spec")
    assert status == 200 and not spec["ok"] and spec["objects"] == {}
    assert "Custmer" in spec["problems"][0]["message"] and spec["problems"][0]["line"]
    assert call(app, "GET", "/check")[0] == 409
    file.write_text(SHOP + "  ship: {on: Order}\n")
    assert sorted(call(app, "GET", "/spec")[1]["actions"]) == ["cancel", "ship"]
    with sqlite3.connect(db) as c:
        c.execute("insert into orders values (9, 99, 'lost')")
    wheres = [p["where"] for p in call(app, "GET", "/check")[1]["problems"]]
    assert wheres == ["objects.Order.properties.status", "links.customer"]


def test_the_record_is_read_from_where_the_agent_writes_it(shop, tmp_path, monkeypatch):
    file, db = shop
    (tmp_path / "shopacts.py").write_text("def cancel(onto, key):\n    return 'cancelled'\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    file.write_text(SHOP + "    run: shopacts:cancel\n")
    log = tmp_path / "acts.jsonl"
    app = ontology_admin_app(file, {"default": db}, record=log)
    assert call(app, "GET", "/record") == (200, {"kept": True, "records": []})
    o = onto.load(file, sources={"default": db}, on_act=record_to(log))
    for key in (8, 7):
        try:
            o.scoped({}, actor="ann").act("cancel", key)
        except ActionRefused:
            pass
    o.sources.close()
    records = call(app, "GET", "/record?limit=5")[1]["records"]
    assert [(r["key"], r["outcome"], r["actor"]) for r in records] == [
        (7, "done", "ann"),
        (8, "refused", "ann"),
    ]
    assert call(app, "GET", "/record?limit=1")[1]["records"][0]["key"] == 7
    assert call(ontology_admin_app(file), "GET", "/record")[1] == {"kept": False, "records": []}
