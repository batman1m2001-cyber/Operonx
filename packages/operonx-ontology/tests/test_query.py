"""O1: reading through the ontology — queries, their errors, check(), context, tools."""

import json
import sqlite3
import sys
import textwrap
from pathlib import Path

import pytest

import operonx_ontology as onto
from operonx_ontology import QueryError

ROOT = Path(__file__).parents[1]
ACME = ROOT / "benchmarks" / "acme"
sys.path.insert(0, str(ROOT / "benchmarks"))
from grade import correct, load_questions  # noqa: E402


@pytest.fixture(scope="module")
def acme():
    o = onto.load(ROOT / "examples" / "acme.yaml", sources={"default": ACME / "acme.db"})
    yield o
    o.sources.close()


# -- the reference queries answer every ACME question ------------------------------------------


def test_reference_answers_every_acme_question(acme):
    ref = json.loads((ACME / "reference.json").read_text())
    questions = load_questions(ACME)
    assert len(questions) == 44 and set(ref) == {q["id"] for q in questions}
    wrong = [q["id"] for q in questions if not correct(q["rows"], acme.query(ref[q["id"]]).rows)]
    assert wrong == []


def test_grade_matches_columns_as_multisets():
    gold = [[1, "a"], [2, "b"]]
    assert correct(gold, [["b", 2.0, "x"], ["a", 1, "y"]])  # order, extra column, 2 == 2.0
    assert not correct(gold, [[1, "a"]])
    assert not correct(gold, [[1, "a"], [2, "c"]])


# -- the query language ------------------------------------------------------------------------


def test_select_paths_and_aggregates(acme):
    r = acme.query({"object": "Claim", "select": ["policy.holder.name", "sum(total_loss)"]})
    assert r.columns == ["policy.holder.name", "sum(total_loss)"]
    assert r.rows == [("Mary Holder", 13600)]


def test_where_order_and_limit(acme):
    r = acme.query(
        {
            "object": "Premium",
            "select": ["amount"],
            "where": ["amount >= 16000", "paid_on.policy_number = '31003000336'"],
            "order_by": ["-amount"],
            "limit": 2,
        }
    )
    assert r.rows == [(20000,), (18000,)] and r.truncated
    assert "truncated" in r.as_dict()


def test_where_on_a_to_many_path_keeps_one_row_per_object(acme):
    r = acme.query(
        {"object": "Policy", "select": ["policy_number"], "where": ["claims.total_loss > 5000"]}
    )
    assert r.rows == [("31003000336",)]


def test_enum_values_match_whatever_the_case(acme):
    upper = acme.query({"object": "Party", "select": ["count()"], "where": ["type = 'Person'"]})
    lower = acme.query({"object": "Party", "select": ["count()"], "where": ["type = 'person'"]})
    assert upper.rows == lower.rows and upper.rows[0][0] > 2


def test_aliases_and_plurals_name_an_object(acme):
    assert acme.query({"object": "claims", "select": ["count()"]}).rows == [(2,)]
    assert acme.query({"object": "customer", "select": ["count()"]}).rows[0][0] >= 2


def test_bad_queries_say_what_exists(acme):
    with pytest.raises(QueryError) as e:
        acme.query({"object": "Invoice", "select": ["count()"]})
    assert "Claim" in str(e.value)
    with pytest.raises(QueryError) as e:
        acme.query({"object": "Claim", "select": ["amount", "sum(claim_number)"]})
    msg = str(e.value)
    assert "total_loss" in msg  # the unknown property lists the real ones
    assert "sum" in msg  # sum of a str is refused
    assert len(e.value.issues) == 2  # every issue at once


def test_check_query_returns_the_issues(acme):
    assert acme.check({"object": "Claim", "select": ["count()"]}) == []
    assert acme.check({"object": "Claim", "select": ["nope"]})


# -- bindings ----------------------------------------------------------------------------------


def test_check_runs_every_binding(acme):
    assert acme.check() == []


def test_check_reports_a_binding_without_a_property(tmp_path):
    db = tmp_path / "s.db"
    with sqlite3.connect(db) as c:
        c.execute("create table customer (id int, label text)")
    o = onto.load(
        "ontology: s\nobjects:\n  Customer:\n    key: id\n"
        "    properties: {id: int, name: str}\n    bind: {table: customer}\n",
        sources={"default": db},
    )
    (p,) = o.check()
    assert "name" in p.message and "label" in p.message


SHOP = """\
ontology: shop
objects:
  Customer:
    key: id
    properties: {id: int, name: str}
    bind: {python: "shopdata:customers"}
  Order:
    key: id
    properties: {id: int, customer_id: int, total: decimal}
    bind: {table: orders}
links:
  customer: {from: Order, to: Customer, via: customer_id, inverse: orders}
"""


def test_python_binding_joins_a_sql_one_in_memory(tmp_path, monkeypatch):
    (tmp_path / "shopdata.py").write_text(
        textwrap.dedent(
            """
            def customers():
                return [{"id": 1, "name": "Ann"}, {"id": 2, "name": "Bo"}]
            """
        )
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    db = tmp_path / "shop.db"
    with sqlite3.connect(db) as c:
        c.execute("create table orders (id int, customer_id int, total real)")
        c.executemany("insert into orders values (?,?,?)", [(1, 1, 10), (2, 1, 5), (3, 2, 7)])
    o = onto.load(SHOP, sources={"default": db})
    r = o.query(
        {"object": "Customer", "select": ["name", "sum(orders.total)"], "order_by": ["name"]}
    )
    assert r.rows == [("Ann", 15), ("Bo", 7)]
    assert o.check() == []


def test_a_python_binding_with_no_rows_is_empty_not_broken(tmp_path, monkeypatch):
    (tmp_path / "emptydata.py").write_text("def customers():\n    return []\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    db = tmp_path / "shop.db"
    with sqlite3.connect(db) as c:
        c.execute("create table orders (id int, customer_id int, total real)")
    o = onto.load(
        SHOP.replace("shopdata:customers", "emptydata:customers"), sources={"default": db}
    )
    assert o.check() == []  # no rows: no column is missing, no link is broken
    assert o.query({"object": "Customer", "select": ["count()"]}).rows == [(0,)]


def test_an_object_without_a_bind_has_no_data(tmp_path):
    o = onto.load("ontology: s\nobjects:\n  Thing: {key: id, properties: {id: int}}\n")
    with pytest.raises(QueryError, match="no bind"):
        o.query({"object": "Thing", "select": ["count()"]})


# -- for an agent ------------------------------------------------------------------------------


def test_context_fits_its_budget(acme):
    full = acme.context("how many claims")
    assert "Claim" in full and "loss_ratio" in full
    small = acme.context("total loss of each claim", budget=500)
    assert len(small) / 3.5 <= 500
    assert "  total_loss: decimal" in small  # the object the question names, in full
    assert "Other object types" in small
    tiny = acme.context("total loss of each claim", budget=250)
    assert len(tiny) / 3.5 <= 250 and tiny.index("Claim:") < tiny.index("Policy:")


def test_tools_describe_and_query(acme):
    describe, query = acme.tools()
    assert describe.name == "describe" and query.name == "query"
    assert "Claim" in describe.fn()
    assert ".policy → Policy" in describe.fn("Claim")
    out = query.fn("Claim", ["count()"])
    assert out == {"columns": ["count()"], "rows": [[2]]}
    assert query.schema["properties"]["object"]["enum"] == list(acme.spec.objects)


def test_operonx_adapter_makes_a_toolset(acme):
    pytest.importorskip("operonx_agents")
    from operonx_ontology.operonx import ontology_tools

    ts = ontology_tools(acme, prefix="acme_")
    assert "acme_query" in repr(ts) and "acme_describe" in repr(ts)


def test_a_property_on_another_object_says_where_it_lives(acme):
    (p,) = acme.check({"object": "Premium", "select": ["sum(total_loss)"]})
    assert "query object Claim" in p.message


def test_paths_forgive_the_words_a_model_uses(acme):
    one = acme.query({"object": "Policy", "select": ["sum(claims.total_loss)"]}).rows
    for path in ["Claim.total_loss", "claim.total_loss", "Claims.total_loss"]:
        assert acme.query({"object": "Policy", "select": [f"sum({path})"]}).rows == one
    # one step further, when only one two-step path reaches it
    r = acme.query({"object": "Claim", "select": ["claim_number", "holder.name"]})
    assert {row[1] for row in r.rows} == {"Mary Holder"}
    # two readings: say which
    (p,) = acme.check({"object": "Party", "select": ["claims.claim_number"]})
    assert "policies_held.claims" in p.message and "policies_sold.claims" in p.message


def test_a_property_one_step_away_and_the_path_the_query_takes(acme):
    r = acme.query({"object": "Policy", "select": ["policy_number", "sum(total_loss)"]})
    assert ("31003000336", 13600) in r.rows
    r = acme.query(
        {"object": "Party", "select": ["policies_sold.policy_number", "claims.claim_number"]}
    )
    assert sorted(r.rows) == [("31003000336", "12312701"), ("31003000336", "12312702")]


def test_a_date_compares_as_text_whatever_the_column_affinity(tmp_path):
    db = tmp_path / "d.db"
    with sqlite3.connect(db) as c:
        c.execute("create table person (id int, born DATE)")  # numeric affinity
        c.executemany("insert into person values (?, ?)", [(1, "1949-05-01"), (2, "1976-01-29")])
    o = onto.load(
        "ontology: d\nobjects:\n  Person:\n    key: id\n"
        "    properties: {id: int, born: date}\n    bind: {table: person}\n",
        sources={"default": db},
    )
    assert o.query({"object": "Person", "select": ["id"], "where": ["born < '1950'"]}).rows == [
        (1,)
    ]
    assert o.query({"object": "Person", "select": ["id"], "where": ["born >= '1976'"]}).rows == [
        (2,)
    ]


def test_and_inside_one_where_string_is_several_conditions(acme):
    one = acme.query({"object": "Premium", "select": ["count()"],
                      "where": ["amount >= 16000 AND amount < 20000"]}).rows  # fmt: skip
    two = acme.query({"object": "Premium", "select": ["count()"],
                      "where": ["amount >= 16000", "amount < 20000"]}).rows  # fmt: skip
    assert one == two and one[0][0] > 0
    between = acme.query({"object": "Premium", "select": ["count()"],
                          "where": ["amount between 16000 and 19999"]}).rows  # fmt: skip
    assert between == one


def test_a_subquery_value_says_what_to_do_instead(acme):
    (p,) = acme.check({"object": "Claim", "select": ["claim_number"],
                       "where": ["total_loss = (SELECT MAX(total_loss) FROM claim)"]})  # fmt: skip
    assert "not a subquery" in p.message and "limit 1" in p.message


BIRD = ROOT / "benchmarks" / "bird_financial"


@pytest.mark.skipif(
    not (BIRD / "financial.db").exists(), reason="run benchmarks/bird_financial/build.py"
)
def test_reference_answers_the_bird_questions_it_can_express():
    o = onto.load(ROOT / "examples" / "financial.yaml", sources={"default": BIRD / "financial.db"})
    assert o.check() == []
    ref = json.loads((BIRD / "reference.json").read_text())
    qs = {q["id"]: q for q in load_questions(BIRD)}
    assert len(qs) == 27 and len(ref) == 17
    assert [k for k, q in ref.items() if not correct(qs[k]["rows"], o.query(q).rows)] == []
