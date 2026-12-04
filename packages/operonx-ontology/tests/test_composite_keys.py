"""H5: an object type whose key is several properties (earmarks, a price per series and date)."""

import sqlite3
import sys

import pytest

import operonx_ontology as onto
from operonx_ontology import ActionRefused, OntologyError
from operonx_ontology.draft import draft

PLANS = """\
ontology: plans
objects:
  Goal:
    key: id
    properties: {id: str, name: str}
    bind: {table: goals}
  Account:
    key: id
    properties: {id: str, name: str}
    bind: {table: accounts}
  Earmark:
    description: Money of an account set aside for a goal.
    key: [goal_id, account_id, asset_id]
    properties: {goal_id: str, account_id: str, asset_id: str, amount: decimal}
    bind: {table: earmarks}
  Price:
    key: [series, date]
    properties: {series: str, date: date, value: decimal}
    bind: {table: market_series}
links:
  goal: {from: Earmark, to: Goal, via: goal_id, inverse: earmarks}
  account: {from: Earmark, to: Account, via: account_id, inverse: earmarks}
actions:
  release:
    on: Earmark
    description: Release an earmark.
    params: {why: str}
    rules: ["amount > 0", "goal.name != 'locked'"]
    run: planacts:release
"""


@pytest.fixture()
def plans(tmp_path, monkeypatch):
    db = tmp_path / "plans.db"
    (tmp_path / "planacts.py").write_text("def release(onto, key, why):\n    return key\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop("planacts", None)
    with sqlite3.connect(db) as c:
        c.execute("create table goals (id text primary key, name text)")
        c.execute("create table accounts (id text primary key, name text)")
        c.execute(
            "create table earmarks (goal_id text references goals(id), account_id text "
            "references accounts(id), asset_id text, amount real, "
            "primary key (goal_id, account_id, asset_id))"
        )
        c.execute(
            "create table market_series (series text, date text, value real, "
            "primary key (series, date))"
        )
        c.executemany("insert into goals values (?,?)", [("home", "House"), ("edu", "School")])
        c.executemany("insert into accounts values (?,?)", [("tcb", "TCB"), ("vcb", "VCB")])
        c.executemany(
            "insert into earmarks values (?,?,?,?)",
            [
                ("home", "tcb", "VND", 100.0),
                ("home", "tcb", "USD", 5.0),
                ("home", "vcb", "VND", 50.0),
                ("edu", "tcb", "VND", 0.0),
            ],
        )
        c.executemany(
            "insert into market_series values (?,?,?)",
            [
                ("SJC", "2026-11-30", 152.0),
                ("SJC", "2026-12-01", 153.0),
                ("VNI", "2026-12-01", 1.2),
            ],
        )
    o = onto.load(PLANS, sources={"default": db})
    yield o
    o.sources.close()


def test_count_and_query_a_type_with_a_composite_key(plans):
    assert plans.query({"object": "Earmark", "select": ["count()"]}).rows == [(4,)]
    select = ["name", "count(earmarks)", "sum(earmarks.amount)"]
    r = plans.query({"object": "Goal", "select": select, "order_by": ["name"]})
    assert r.rows == [("House", 3, 155.0), ("School", 1, 0.0)]
    r = plans.query({"object": "Price", "select": ["series", "count()", "max(date)"]})
    assert r.rows == [("SJC", 2, "2026-12-01"), ("VNI", 1, "2026-12-01")]
    # across a to-many step, each earmark still counts once
    r = plans.query({"object": "Account", "select": ["name", "count(earmarks)"],
                     "where": ["earmarks.goal.name = 'House'"]})  # fmt: skip
    assert r.rows == [("TCB", 2), ("VCB", 1)]
    r = plans.query({"object": "Earmark", "select": ["asset_id"],
                     "where": ["goal.earmarks.amount = 50"], "order_by": ["asset_id"]})  # fmt: skip
    assert r.rows == [("USD",), ("VND",), ("VND",)]  # the three of the goal that has one of 50
    assert '(t0."goal_id", t0."account_id", t0."asset_id") IN' in r.sql


def test_a_scope_narrows_a_composite_key_type(plans):
    home = plans.scoped({"Goal": {"id": "home"}, "Earmark": {"goal": ...}})
    assert home.query({"object": "Earmark", "select": ["count()"]}).rows == [(3,)]
    with pytest.raises(ActionRefused, match="no Earmark"):
        home.act("release", ["edu", "tcb", "VND"], {"why": "x"})


def test_a_composite_object_is_read_through_its_properties(plans):
    with pytest.raises(
        onto.QueryError, match=r"Earmark's key is \(goal_id, account_id, asset_id\)"
    ):
        plans.query({"object": "Goal", "select": ["earmarks"]})
    with pytest.raises(onto.QueryError, match="name a property of it"):
        plans.query({"object": "Goal", "select": ["name"], "where": ["earmarks = 'x'"]})
    r = plans.query({"object": "Goal", "select": ["name"], "where": ["earmarks is not null"]})
    assert sorted(r.rows) == [("House",), ("School",)]


def test_check_reads_a_composite_key(plans, tmp_path):
    assert plans.check() == []
    with sqlite3.connect(tmp_path / "plans.db") as c:
        c.execute("create table e2 (goal_id text, account_id text, asset_id text, amount real)")
        c.executemany(
            "insert into e2 values (?,?,?,?)",
            [("home", "tcb", "VND", 1), ("home", "tcb", "VND", 2), ("home", None, "VND", 3)],
        )
    o = onto.load(PLANS.replace("{table: earmarks}", "{table: e2}"),
                  sources={"default": tmp_path / "plans.db"})  # fmt: skip
    msgs = [p.message for p in o.check()]
    assert "Earmark: 1 row(s) have no (goal_id, account_id, asset_id) (the key)" in msgs
    assert (
        "Earmark: 1 row(s) repeat a (goal_id, account_id, asset_id) (the key), "
        "e.g. ('home', 'tcb', 'VND')"
    ) in msgs
    o.sources.close()


def test_an_action_on_a_composite_key(plans):
    assert plans.act("release", ["home", "tcb", "VND"], {"why": "bought"}) == ("home", "tcb", "VND")
    key = {"goal_id": "home", "account_id": "vcb", "asset_id": "VND"}
    assert plans.act("release", key, {"why": "x"}) == ("home", "vcb", "VND")
    with pytest.raises(ActionRefused, match="amount > 0"):
        plans.act("release", ["edu", "tcb", "VND"], {"why": "x"})
    (p,) = plans.check(action="release", key=["home", "tcb", "EUR"], params={"why": "x"})
    assert p.message == "no Earmark with (goal_id, account_id, asset_id) ('home', 'tcb', 'EUR')"
    (p,) = plans.check(action="release", key="home", params={"why": "x"})
    assert "the key is (goal_id, account_id, asset_id): give 3 values" in p.message
    (p,) = plans.check(action="release", key={"goal_id": "home"}, params={"why": "x"})
    assert p.message == "account_id is required"


def test_an_action_tool_takes_each_part_of_the_key(plans):
    tool = plans.tools()[-1]
    assert tool.schema["required"] == ["goal_id", "account_id", "asset_id", "why"]
    got = tool.fn(goal_id="home", account_id="tcb", asset_id="USD", why="x")
    assert got == {"done": "release", "result": ("home", "tcb", "USD")}
    assert "  key (goal_id, account_id, asset_id)" in plans.context()


def test_exists_takes_a_composite_key(plans, tmp_path):
    text = PLANS.replace(
        'rules: ["amount > 0", "goal.name != \'locked\'"]',
        "params: {why: str, series: str, day: date}\n"
        "    rules: ['exists(Price, [params.series, params.day])']",
    ).replace("    params: {why: str}\n", "")
    (tmp_path / "planacts.py").write_text(
        "def release(onto, key, why, series, day):\n    return 1\n"
    )
    sys.modules.pop("planacts", None)
    o = onto.load(text, sources={"default": tmp_path / "plans.db"})
    key = ["home", "tcb", "VND"]
    assert o.check(action="release", key=key,
                   params={"why": "x", "series": "SJC", "day": "2026-12-01"}) == []  # fmt: skip
    assert o.check(action="release", key=key,
                   params={"why": "x", "series": "SJC", "day": "2026-12-02"})  # fmt: skip
    o.sources.close()


@pytest.mark.parametrize(
    "link, said",
    [
        (
            "{from: Goal, to: Earmark, via: name}",
            "a link cannot end at a type with a composite key",
        ),
        ("{from: Goal, to: Earmark, bind: {table: x}}", "a link cannot join a type with a comp"),
    ],
)
def test_a_link_cannot_end_at_a_composite_key(link, said):
    with pytest.raises(OntologyError, match=said):
        onto.load(PLANS.replace("links:\n", f"links:\n  bad: {link}\n"))


def test_a_key_names_its_properties():
    with pytest.raises(OntologyError, match="key 'asset' is not one of Earmark's properties"):
        onto.load(PLANS.replace("account_id, asset_id]", "account_id, asset]"))
    with pytest.raises(OntologyError, match="a key is a property's name, or a list of them"):
        onto.load(PLANS.replace("key: [series, date]", "key: [series, 3]"))
    one = onto.load(PLANS.replace("key: [series, date]", "key: [series]"))
    assert one.spec.objects["Price"].key == "series"


def test_draft_writes_a_composite_key_and_links_from_it(plans, tmp_path):
    text = draft(tmp_path / "plans.db")
    assert "    key: [goal_id, account_id, asset_id]\n" in text
    assert "    key: [series, date]\n" in text
    o = onto.load(text, sources={"default": tmp_path / "plans.db"})
    assert {(k.from_, k.via) for k in o.spec.links.values()} == {
        ("Earmarks", "goal_id"), ("Earmarks", "account_id"),
    }  # fmt: skip
    assert o.check() == []
    o.sources.close()
