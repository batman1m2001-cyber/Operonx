"""B2: a starting file from the data (draft), and the file against its data (check)."""

import sqlite3
from pathlib import Path

import pytest

import operonx_ontology as onto
from operonx_ontology.__main__ import main
from operonx_ontology.draft import draft

BENCH = Path(__file__).resolve().parents[1] / "benchmarks"


@pytest.fixture
def shop(tmp_path):
    db = tmp_path / "shop.db"
    with sqlite3.connect(db) as c:
        c.execute("create table customers (id integer primary key, name text, tier text)")
        c.execute(
            "create table orders (id integer primary key, customer_id int references customers(id),"
            " status text, total decimal(10,2), placed date)"
        )
        c.execute("create table tags (name text)")
        c.execute("create table order_tags (order_id int, tag_name text)")
        c.execute('create table "odd names" (id int, "unit price" real)')
        c.executemany(
            "insert into customers values (?,?,?)",
            [(i, f"c{i}", "gold" if i % 2 else "basic") for i in range(1, 9)],
        )
        c.executemany(
            "insert into orders values (?,?,?,?,?)",
            [
                (i, 1 + i % 8, "pending" if i % 3 else "shipped", 10.5, "2026-01-02")
                for i in range(20)
            ],
        )
    return db


def test_a_draft_reads_tables_columns_keys_and_foreign_keys(shop):
    o = onto.load(draft(shop), sources={"default": shop})
    order = o.spec.objects["Orders"]
    assert order.key == "id" and order.bind.table == "orders"
    types = {name: p.type for name, p in order.properties.items()}
    want = ["int", "int", "str", "decimal", "date"]
    assert types == dict(zip(["id", "customer_id", "status", "total", "placed"], want))
    assert order.properties["status"].enum == ["shipped", "pending"]
    link = o.spec.links["orders_customer"]
    assert (link.from_, link.to, link.via) == ("Orders", "Customers", "customer_id")
    assert link.inverse == "orders"
    # a column that is not a name gets one, through an sql binding
    assert "unit_price" in o.spec.objects["OddNames"].properties
    # the drafted file runs against the data it was drafted from
    assert o.check() == []
    got = o.query({"object": "Customers", "select": ["count(orders)"], "where": ["id = 1"]})
    assert got.rows == [(3,)]
    o.sources.close()


def test_a_draft_says_what_it_guessed(shop):
    text = draft(shop)
    assert "key: name\n" in text  # tags: its one column, nothing to say
    assert "guessed (the first column): the table declares no primary key" in text  # order_tags
    with sqlite3.connect(shop) as c:
        c.execute("create table refunds (refunds_id int, orders_id int, note text)")
    text = draft(shop)
    assert "key: refunds_id  # guessed: the table declares no primary key" in text
    assert "refunds_orders:  # guessed from the column's name" in text


def test_a_draft_from_csv_headers(tmp_path):
    (tmp_path / "people.csv").write_text("id,name,joined\n1,Ann,2026-01-02\n2,Bo,2026-02-03\n")
    (tmp_path / "visits.csv").write_text("id,people_id,minutes\n1,1,30\n2,1,12.5\n")
    spec = onto.load(draft(tmp_path)).spec
    types = {n: p.type for n, p in spec.objects["People"].properties.items()}
    assert types == {"id": "int", "name": "str", "joined": "date"}
    assert spec.objects["Visits"].properties["minutes"].type == "float"
    assert spec.links["visits_people"].to == "People" and spec.objects["People"].bind is None
    with pytest.raises(FileNotFoundError):
        draft(tmp_path / "nothing.db")


@pytest.mark.parametrize("db", ["acme/acme.db", "bird_financial/financial.db", "policy/shop.db"])
def test_a_draft_of_the_benchmark_databases_loads_and_checks_clean(db):
    path = BENCH / db
    if not path.exists():
        pytest.skip(f"no {db}")
    text = draft(path)
    o = onto.load(text, sources={"default": path})
    # what is left is what the draft already says: a guessed key the data does not hold to
    faults = o.check()
    assert all(p.where.endswith(".key") for p in faults)
    assert len(faults) == text.count("not a key in the data")
    o.sources.close()


FAULTY = """\
ontology: shop
objects:
  Customer:
    key: id
    properties: {id: int, name: str}
    bind: BIND_CUSTOMER
  Order:
    key: id
    properties: {id: int, customer_id: int, status: {enum: [pending, shipped]}}
    bind: {table: orders}
  Tag:
    key: name
    properties: {name: str}
    bind: {table: tags}
links:
  customer: {from: Order, to: Customer, via: customer_id, inverse: orders}
  tags: {from: Order, to: Tag, bind: {table: order_tags}, inverse: tagged}
"""


@pytest.fixture(params=["on the source", "on a copy"])
def faulty(request, tmp_path, monkeypatch):
    db = tmp_path / "shop.db"
    (tmp_path / "faultydata.py").write_text(
        "def customers():\n    return [{'id': 1, 'name': 'Ann'}, {'id': 2, 'name': 'Bo'}]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    with sqlite3.connect(db) as c:
        c.execute("create table customers (id int, name text)")
        c.execute("create table orders (id int, customer_id int, status text)")
        c.execute("create table tags (name text)")
        c.execute("create table order_tags (order_id int, tag text)")
        c.executemany("insert into customers values (?,?)", [(1, "Ann"), (2, "Bo")])
        c.executemany("insert into tags values (?)", [("gift",)])
        c.executemany(
            "insert into orders values (?,?,?)",
            [(7, 1, "pending"), (8, 2, "Shipped"), (9, None, " ")],
        )
        c.executemany("insert into order_tags values (?,?)", [(7, "gift")])
    on_source = request.param == "on the source"
    bind = "{table: customers}" if on_source else "{python: 'faultydata:customers'}"
    file = tmp_path / "shop.yaml"
    file.write_text(FAULTY.replace("BIND_CUSTOMER", bind))
    return file, db


def test_check_finds_the_faults_planted_in_the_data(faulty, capsys):
    file, db = faulty
    o = onto.load(file, sources={"default": db})
    assert o.check() == []  # a null link, a blank and another case of an enum value are fine
    o.sources.close()
    with sqlite3.connect(db) as c:
        c.execute("insert into orders values (7, 1, 'pending')")  # a repeated key
        c.execute("insert into orders values (null, 1, 'pending')")  # no key
        c.execute("insert into orders values (10, 99, 'pending')")  # a customer that is not there
        c.execute("insert into orders values (11, 1, 'canceled')")  # outside the enum
        c.execute("insert into order_tags values (12, 'rush')")  # neither end exists
    o = onto.load(file, sources={"default": db})
    assert [str(p) for p in o.check()] == [
        "objects.Order.key: Order: 1 row(s) have no id (the key)",
        "objects.Order.key: Order: 1 row(s) repeat a id (the key), e.g. 7",
        "objects.Order.properties.status: Order.status: 1 row(s) hold a value outside the enum: "
        "'canceled' (1)",
        "links.customer: link customer: 1 Order row(s) have a customer_id that is no Customer, "
        "e.g. 99",
        "links.tags: link tags: 1 pair(s) name a Order that is not there, e.g. 12",
        "links.tags: link tags: 1 pair(s) name a Tag that is not there, e.g. 'rush'",
    ]
    assert o.scoped({"Order": {"customer_id": 1}}).check() == o.check()
    o.sources.close()
    assert main(["check", str(file), str(db)]) == 1
    assert "6 problem(s)" in capsys.readouterr().out


def test_the_command_line_drafts_a_file_that_checks_clean(shop, tmp_path, capsys):
    out = tmp_path / "drafted.yaml"
    assert main(["draft", str(shop), "-o", str(out), "--name", "shop"]) == 0
    assert out.read_text().splitlines()[2] == "ontology: shop"
    assert main(["check", str(out), "--source", f"default={shop}"]) == 0
    assert "0 problem(s)" in capsys.readouterr().out
    assert main(["draft", str(shop)]) == 0
    assert "ontology: shop" in capsys.readouterr().out


@pytest.fixture
def ledger(tmp_path):
    db = tmp_path / "ledger.db"
    with sqlite3.connect(db) as c:
        c.execute("create table accounts (id text primary key, name text)")
        c.execute(
            "create table transactions (id integer primary key, account_id text, "
            "counter_id text, amount real)"
        )
        c.execute("create table proofs (id integer primary key, tx_id int, kind text)")
        c.executemany("insert into accounts values (?,?)", [("tcb", "TCB"), ("vcb", "VCB")])
        c.executemany(
            "insert into transactions values (?,?,?,?)",
            [(1, "tcb", "vcb", 10.0), (2, "vcb", None, 5.0)],
        )
        c.execute("insert into proofs values (1, 1, 'app')")
    return db


def test_a_draft_names_the_id_columns_it_could_not_link(ledger):
    text = draft(ledger)
    head = text.split("ontology:")[0]
    assert "#   transactions.counter_id\n" in head and "#   proofs.tx_id\n" in head
    assert "transactions.account_id" not in head  # linked by its name
    assert "--link COLUMN=TABLE" in head
    o = onto.load(text, sources={"default": ledger})
    assert {(k.from_, k.via) for k in o.spec.links.values()} == {("Transactions", "account_id")}
    o.sources.close()


def test_a_draft_links_what_it_is_told(ledger, tmp_path):
    told = {"transactions.counter_id": "accounts", "tx_id": "Transactions"}
    text = draft(ledger, links=told)
    assert "Not linked" not in text
    o = onto.load(text, sources={"default": ledger})
    got = {(k.from_, k.via, k.to) for k in o.spec.links.values()}
    assert got == {
        ("Transactions", "account_id", "Accounts"),
        ("Transactions", "counter_id", "Accounts"),
        ("Proofs", "tx_id", "Transactions"),
    }
    assert o.check() == []
    r = o.query({"object": "Proofs", "select": ["kind", "proofs_tx.account_id"]})
    assert r.rows == [("app", "tcb")]
    o.sources.close()
    with pytest.raises(ValueError, match="no column 'payee_id'"):
        draft(ledger, links={"payee_id": "accounts"})
    with pytest.raises(ValueError, match="no table 'acounts'"):
        draft(ledger, links={"counter_id": "acounts"})
    out = tmp_path / "ledger.yaml"
    args = ["draft", str(ledger), "-o", str(out), "--link", "counter_id=accounts"]
    assert main([*args, "--link", "proofs.tx_id=transactions"]) == 0
    assert "Not linked" not in out.read_text()
    assert main(["draft", str(ledger), "--link", "counter_id=nope"]) == 1
