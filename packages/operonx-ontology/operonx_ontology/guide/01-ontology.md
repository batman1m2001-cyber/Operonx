# Ontology: operonx-ontology

```bash
uv add operonx-ontology              # extra operonx: the ontology as operonx-agents tools
```

An ontology names the things a business talks about (object types with
typed properties), how they connect (links) and what may be done to them
(actions, each with the rules that allow it). It binds to the data you
already have, so an agent reads and acts through it instead of writing SQL
against tables it has to guess. The core imports nothing from operonx; it
needs Pydantic and PyYAML.

## A file, bound to your data

```yaml file=shop.yaml
ontology: shop
objects:
  Customer:
    key: id
    description: A person who buys from the shop.
    properties: {id: int, name: str, tier: {enum: [basic, gold]}}
    bind: {table: customers}
  Order:
    key: id
    properties:
      id: int
      customer_id: int
      status: {enum: [pending, shipped, delivered, cancelled]}
      total: decimal
    bind: {table: orders}
links:
  customer: {from: Order, to: Customer, via: customer_id, inverse: orders}
actions:
  cancel_order:
    on: Order
    description: Cancel an order that has not shipped.
    params: {reason: str}
    rules:
      - {rule: "status == 'pending'", message: only a pending order can be cancelled}
    run: shop_actions:cancel
```

A binding is a `table`, an `sql` query or a `python` function, on the
source named `default` unless it says another. The ontology only reads:
a SQLite path opens read-only, and an action writes through your own code.
A source is also any DB-API connection (`sources={"default": psycopg.connect(dsn)}`):
when every binding a query touches is a `table` or `sql` on one source, the
query runs in that database, so write the bindings' SQL in its dialect.
Bindings on several sources, or a `python` one, are read into memory first.

```python file=shop_actions.py
import sqlite3


def cancel(onto, key, reason):
    with sqlite3.connect("shop.db") as c:
        c.execute("update orders set status = 'cancelled' where id = ?", (key,))
    return f"order {key} cancelled: {reason}"
```

```python
import sqlite3

with sqlite3.connect("shop.db") as c:
    c.execute("create table customers (id int, name text, tier text)")
    c.execute("create table orders (id int, customer_id int, status text, total real)")
    c.executemany("insert into customers values (?,?,?)", [(1, "Ann", "gold"), (2, "Bo", "basic")])
    c.executemany(
        "insert into orders values (?,?,?,?)",
        [(7, 1, "pending", 40.0), (8, 1, "delivered", 100.0), (9, 2, "shipped", 25.0)],
    )
```

`load` checks the whole file and raises `OntologyError` listing every
problem with its line (and a suggestion when a name is close).

## Query

A query names an object type and reads paths from it; a link is a step
(`customer.name`, `orders.total`). `select` takes aggregates (`count()`,
`sum(x)`, `avg`, `min`, `max`, `count_distinct`) and the other items are
the groups. It compiles to SQL and runs on the source when it can.

```python
import operonx_ontology as onto

o = onto.load("shop.yaml", sources={"default": "shop.db"})
r = o.query(
    {
        "object": "Customer",
        "select": ["name", "count(orders)", "sum(orders.total)"],
        "order_by": ["-sum(orders.total)"],
    }
)
assert r.rows == [("Ann", 2, 140.0), ("Bo", 1, 25.0)]
r = o.query(
    {
        "object": "Order",
        "select": ["id"],
        "where": ["customer.tier = 'gold'", "status != 'delivered'"],
    }
)
assert r.rows == [(7,)]
o.sources.close()
```

A query that does not fit raises `QueryError` with every issue and a hint;
the agent tools return that text to the model instead of raising.

## Actions: checked, then run

`check` returns every reason a call may not run, each with what the
instance holds; `act` checks, runs the function, and re-reads the data.

```python
import operonx_ontology as onto
from operonx_ontology import ActionRefused

o = onto.load("shop.yaml", sources={"default": "shop.db"})
(p,) = o.check(action="cancel_order", key=9, params={"reason": "late"})
assert p.message == "only a pending order can be cancelled (status is 'shipped')"
print(o.act("cancel_order", 7, {"reason": "late"}))
try:
    o.act("cancel_order", 7, {"reason": "again"})  # now cancelled
except ActionRefused as e:
    print(e)
o.sources.close()
```

`approval: always` on an action makes `act` refuse until it is called with
`approved=True`; as an agent tool, the runner stops and asks a person.

## Rules that say more

A param written `{type: ..., optional: true}` may be left out. Its rules
read it as `None` (`params.until is None`, or `== None`), `run` receives
`None`, and the action's tool does not require it. `context` shows it as
`until?: date`, and an enum param with its values.

A rule calls the built-in functions (`count`, `sum`, `min`, `max`, `any`,
`all`, `abs`, `len`, `lower`, `today`, `days_since`, `matches`, `exists`)
and the ones the project gives `load(..., functions={...})`: plain Python,
a value in and a value out. A rule naming any other function is a load
error, and nothing is ever `eval`'d.

- `matches(text, r'pattern')` is `re.search`. The pattern is written in the
  rule, as a raw string when it has a backslash, and compiled at load. A
  pattern that repeats a repeat of variable length (`(\d+ ?)+`) is refused
  there: it can take exponential time. A text over 10,000 characters is
  refused when the rule runs, never cut.
- `exists(Order, params.refers_to)` is whether that order is there, as the
  caller sees it (through `scoped`). `exists(Order, None)` is false.
- A function that raises refuses the call, naming the error.

```yaml file=notes.yaml
ontology: notes
objects:
  Customer:
    key: id
    properties: {id: int, name: str}
    bind: {table: customers}
  Order:
    key: id
    properties: {id: int, customer_id: int, total: decimal}
    bind: {table: orders}
actions:
  remember:
    on: Customer
    description: Keep a note about a customer.
    params:
      kind: {enum: [habit, alias]}
      text: str
      refers_to: {type: int, optional: true}
      until: {type: date, optional: true}
    rules:
      - {rule: "params.until is None or params.until > today()", message: a note ends in the future}
      - rule: not matches(params.text, r'(?:\d[ .-]?){9,}')
        message: a note holds no card or ID number
      - {rule: "not has_money(params.text)", message: a note holds no amount of money}
      - rule: params.kind != 'alias' or exists(Order, params.refers_to)
        message: an alias names an order that is there
    run: notes_actions:remember
```

```python file=notes_actions.py
def remember(onto, key, kind, text, refers_to, until):
    return f"{kind} about {key}: {text}" + (f" (until {until})" if until else "")
```

```python
import datetime
import re

import operonx_ontology as onto


def has_money(text):
    return re.search(r"\d+\s*(\$|usd|dollars?)", text, re.IGNORECASE) is not None


o = onto.load(
    "notes.yaml",
    sources={"default": "shop.db"},
    today=datetime.date(2026, 12, 4),
    functions={"has_money": has_money},
)
print(o.act("remember", 1, {"kind": "habit", "text": "likes short answers"}))
assert "remember(kind: str [habit|alias], text: str, refers_to?: int, until?: date)" in o.context()


def refused(params):
    return [p.message for p in o.check(action="remember", key=1, params=params)]


assert refused({"kind": "habit", "text": "x", "until": "2026-01-01"}) == [
    "a note ends in the future"
]
assert refused({"kind": "habit", "text": "card 4111 1111 1111 1111"}) == [
    "a note holds no card or ID number"
]
assert refused({"kind": "habit", "text": "owes 40 dollars"}) == ["a note holds no amount of money"]
assert refused({"kind": "alias", "text": "the big one", "refers_to": 8}) == []
assert refused({"kind": "alias", "text": "the big one", "refers_to": 99}) == [
    "an alias names an order that is there (exists(Order, 99) is False)"
]
o.sources.close()
```

## One caller's rows, and a record of every action

`scoped` gives the same ontology to one caller, who reads and acts on
their own rows only. A property with a value keeps the rows that hold it;
a `via` link with `...` keeps the rows whose link leads to a row the caller
sees (`"Item": {"order": ...}`). The conditions apply on every path: a
query, a step along a link or its inverse, an action's rules. A type you
do not name stays open, so name every type that holds a caller's rows.

`on_act` receives one record per `act` call, run or refused.

```python
import operonx_ontology as onto
from operonx_ontology import ActionRefused

log = []
o = onto.load("shop.yaml", sources={"default": "shop.db"}, on_act=log.append)
ann = o.scoped({"Customer": {"id": 1}, "Order": {"customer_id": 1}}, actor="ann")
assert ann.query({"object": "Order", "select": ["count()"]}).rows == [(2,)]
try:
    ann.act("cancel_order", 9, {"reason": "not mine"})  # Bo's order
except ActionRefused as e:
    assert str(e) == "no Order with id 9"
assert (log[0]["actor"], log[0]["action"], log[0]["outcome"]) == ("ann", "cancel_order", "refused")
o.sources.close()
```

Give an agent `ann.tools()` (or `ontology_tools(ann)`) and every tool call
is that caller's. The record is a dict: `at`, `actor`, `action`, `key`,
`params`, `outcome` (`done`, `refused`, `failed`), then `result`,
`reasons` or `error`; write it where you keep your audit trail.

## Start from the data, then check the file against it

`draft` writes a starting file from a SQLite database or CSV files: one
object type per table, a property per column, a link per foreign key.
Where the database declares nothing it guesses (a key, a type, an enum, a
link from a column named after another table) and says so in a comment.
Review it, rename what reads badly, then add descriptions, rules and
actions; a CSV draft has no binding until the rows are in a table. A
`*_id` column it could not link (`counter_id`, `tx_id`: no table is named
so) is listed at the top of the file; tell it with
`draft(db, links={"transactions.counter_id": "accounts"})`, or link it by
hand.

`check()` with no argument runs the file against the data: a column the
binding does not give, rows with no key or a repeated one, a value outside
an enum, a link pointing at a row that is not there.

```python
import operonx_ontology as onto

text = onto.draft("shop.db")
assert "key: id  # guessed: the table declares no primary key" in text
assert "orders_customer:  # guessed from the column's name" in text
drafted = onto.load(text, sources={"default": "shop.db"})
assert sorted(drafted.spec.objects) == ["Customers", "Orders"]
drafted.sources.close()

o = onto.load("shop.yaml", sources={"default": "shop.db"})
assert o.check() == []
o.sources.close()
```

```bash norun
python -m operonx_ontology draft shop.db -o shop.yaml
python -m operonx_ontology draft ledger.db --link counter_id=accounts --link proofs.tx_id=transactions
python -m operonx_ontology check shop.yaml shop.db     # exit 1 when it finds a problem
```

## A key of several properties

`key: [sku, day]` makes a composite key, for a table whose primary key is
several columns (`draft` writes it so). `count()` counts each instance
once, and `check()` reads the key whole. A path that ends on such an object
names a property of it. An action's key, and `exists`'s, is a list in key
order or a dict by property; `run` receives a tuple. A link may start at
such a type (`via` one of its columns) but not end at one.

```yaml file=stock.yaml
ontology: stock
objects:
  Stock:
    key: [sku, day]
    properties: {sku: str, day: date, units: int}
    bind: {table: stock}
```

```python
import sqlite3

import operonx_ontology as onto

with sqlite3.connect("stock.db") as c:
    c.execute("create table stock (sku text, day text, units int, primary key (sku, day))")
    rows = [("tea", "2026-12-01", 5), ("tea", "2026-12-02", 3), ("cup", "2026-12-02", 9)]
    c.executemany("insert into stock values (?,?,?)", rows)
o = onto.load("stock.yaml", sources={"default": "stock.db"})
r = o.query({"object": "Stock", "select": ["sku", "count()", "max(day)"], "order_by": ["sku"]})
assert r.rows == [("cup", 1, "2026-12-02"), ("tea", 2, "2026-12-02")]
assert o.check() == []
assert "key: [sku, day]" in onto.draft("stock.db")
o.sources.close()
```

## Many types: a directory of zones

Past a few dozen types, write the ontology as a directory. Each folder is a
zone, and folders nest (`retail/lending/loan` is zone `retail.lending.loan`).
`ontology.yaml` at the top names the ontology. A zone's optional
`zone.yaml` holds its `description` and `owner`; the owner passes down to the
zones below. Every other `*.yaml` holds `objects`, `links` and `actions`,
written as in one file.

```yaml file=shop/ontology.yaml
ontology: shop
description: The shop's customers and their orders.
```

```yaml file=shop/customers/zone.yaml
description: Who buys from the shop.
owner: Customer Care
```

```yaml file=shop/customers/types.yaml
objects:
  Customer:
    key: id
    description: A person who buys from the shop.
    properties: {id: int, name: str, tier: {enum: [basic, gold]}}
    bind: {table: customers}
```

```yaml file=shop/orders/types.yaml
objects:
  Order:
    key: id
    properties:
      id: int
      customer_id: int
      status: {enum: [pending, shipped, delivered, cancelled]}
      total: decimal
    bind: {table: orders}
links:
  customer: {from: Order, to: Customer, via: customer_id, inverse: orders}
actions:
  cancel_order:
    on: Order
    params: {reason: str}
    rules:
      - {rule: "status == 'pending'", message: only a pending order can be cancelled}
    run: shop_actions:cancel
```

Three rules keep every name with one owner. A type name is unique across
the whole tree, and queries use the short name (`Customer`, never
`customers.Customer`). A link is written in its `from` type's zone; an
action is written in its `on` type's zone. It may point at any other zone.
`load` names the file and line of each break.

An agent is given **a zone**, not the whole ontology: `o.zone(path)` is an
`Ontology` whose context and tools show that zone's types (and those of the
zones below it). Its queries can still step out along a link.

```python
import operonx_ontology as onto

o = onto.load("shop", sources={"default": "shop.db"})
assert o.spec.zone_of == {"Customer": "customers", "Order": "orders"}
orders = o.zone("orders")
assert "Customer" not in orders.context("open orders")
r = orders.query({"object": "Order", "select": ["customer.name", "sum(total)"]})
assert r.rows == [("Ann", 140.0), ("Bo", 25.0)]
assert o.check(zone="orders") == []
o.sources.close()
```

```bash norun
python -m operonx_ontology check shop/ shop.db --zone orders
```

A whole ontology of more than 60 types still works for an agent, though
less well than a zone. Its tools stop listing every type name, and
`describe` finds its way. With no argument it lists the top zones. Given a
zone, it lists that zone's child zones and types. Other words return the 10
best-matching types, each with its zone. `context` then ends with the top
zones instead of "… and N more".

## See it in a studio

`ontology_admin_app` is an ASGI app a studio's Ontology tab reads: the map
of object types and links, a query box, `check`'s findings and the action
record. It only reads, and it loads the file again when the file changes.

```python norun
from operonx.app import ServiceOp, asgi, operon

import operonx_ontology as onto
from operonx_ontology.admin import ontology_admin_app, record_to


@operon
def shop():  # the project's @operon: operonx.toml, [project] app = "main:shop"
    ServiceOp(
        "ontology",
        asgi("/ontology", port=8022),
        app=ontology_admin_app("shop.yaml", {"default": "shop.db"}, record="acts.jsonl"),
    )


o = onto.load("shop.yaml", sources={"default": "shop.db"}, on_act=record_to("acts.jsonl"))
```

## For an agent

`context(question)` is a short text for the system prompt: the object
types the question is about, their properties, links and actions, cut to
a token budget. `tools()` gives `describe`, `query` and one tool per
action, plain functions with JSON schemas.

```python
import operonx_ontology as onto

o = onto.load("shop.yaml", sources={"default": "shop.db"})
print(o.context("which gold customers have open orders?", budget=600))
assert [t.name for t in o.tools()] == ["describe", "query", "cancel_order"]
o.sources.close()
```

With operonx-agents (extra `operonx`), `ontology_tools(o)` is a `Toolset`
whose action tools carry `readonly=False` and the action's `approval`:

```python norun
from operonx_agents import Agent, Model

from operonx_ontology.operonx import ontology_tools

agent = Agent(
    name="shop",
    model=Model("assistant"),
    instructions="Answer from the shop's data.\n\n" + o.context(question),
    tools=ontology_tools(o),
)
```
