"""O4: extraction — documents into the object types' tables, checked and merged."""

import json
import sqlite3

import pytest

import operonx_ontology as onto
from operonx_ontology import OntologyError
from operonx_ontology.extract import _parts, load_document, normalize_key

UNITS = """\
ontology: units
objects:
  Unit:
    key: name
    description: A team in one region.
    properties:
      name: str
      region: {enum: [north, south]}
      leave_days: {type: int, description: days of annual leave}
      taxi_cap: {type: int, description: taxi refund cap in dong}
      head: str
  Person:
    key: name
    properties: {name: str, unit_name: str}
links:
  unit: {from: Person, to: Unit, via: unit_name, inverse: people}
"""

ANSWERS = {
    "a.md": {"Unit": [{"name": "Khối Nhân sự miền Bắc", "region": "north", "leave_days": "12"}]},
    "b.md": {
        "unit": [
            {"name": "khối nhân sự Miền Bắc", "taxi_cap": "250.000 đồng", "leave_days": 14},
            {"name": "Khối Kỹ thuật", "region": "west", "leave_days": "many"},
        ],
        "Person": [{"name": "Lan", "unit_name": "KHOI NHAN SU MIEN BAC"}],
        "Ghost": [{"x": 1}],
    },
    "c.md": 'Sure! ```json\n{"Unit": [{"name": "Khối Kỹ thuật", "head": "Minh"}]}\n```',
    "d.md": "I could not find anything.",
}


def fake_llm(calls):
    def llm(prompt: str) -> str:
        doc = prompt.split("Document ")[-1].split(":")[0].split(" part")[0]
        calls.append((doc, prompt))
        out = ANSWERS[doc]
        return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)

    return llm


@pytest.fixture()
def docs(tmp_path):
    paths = []
    for name in ANSWERS:
        (tmp_path / name).write_text(f"# {name}\n\nsome policy text", encoding="utf-8")
        paths.append(tmp_path / name)
    return paths


def test_extract_checks_merges_and_writes(tmp_path, docs):
    o = onto.load(UNITS)
    calls: list = []
    rep = o.extract(docs, fake_llm(calls), into=tmp_path / "x.db")
    assert rep.calls == 4 and len(calls) == 4
    assert rep.rows == {"Unit": 2, "Person": 1} and rep.new == {"Unit": 2, "Person": 1}
    (conflict,) = rep.conflicts
    assert "leave_days is 12 (a.md) and 14 (b.md); kept 12" in conflict.message
    msgs = " | ".join(p.message for p in rep.problems)
    assert "region is one of north, south, not 'west'; left out" in msgs  # enum checked
    assert "leave_days is a number (int), not 'many'" in msgs
    assert "no object type 'Ghost'" in msgs
    assert "d.md: ValueError: no JSON object" in msgs
    # the ontology now reads what was written: the binding is the table
    r = o.query({"object": "Unit", "select": ["name", "leave_days", "taxi_cap", "head"],
                 "order_by": ["name"]})  # fmt: skip
    assert r.rows == [("Khối Kỹ thuật", None, None, "Minh"),
                      ("Khối Nhân sự miền Bắc", 12, 250000, None)]  # fmt: skip
    # the link column took the target's own spelling, so the link joins
    r = o.query({"object": "Person", "select": ["name", "unit.leave_days"]})
    assert r.rows == [("Lan", 12)]
    with sqlite3.connect(tmp_path / "x.db") as c:
        assert c.execute("select _docs from Unit where head = 'Minh'").fetchone() == ("b.md; c.md",)
    o.sources.close()


def test_a_second_run_fills_existing_rows(tmp_path, docs):
    db = tmp_path / "x.db"
    o = onto.load(UNITS)
    o.extract(docs[:1], fake_llm([]), into=db)
    o.sources.close()
    o = onto.load(UNITS, sources={"default": db})  # no bind: extract binds the table
    rep = o.extract(docs[1:2], fake_llm([]), objects=["Unit"])
    assert rep.new == {"Unit": 1} and rep.filled == {"Unit": 1} and rep.rows == {"Unit": 2}
    r = o.query({"object": "Unit", "select": ["taxi_cap"], "where": ["leave_days = 12"]})
    assert r.rows == [(250000,)]
    with sqlite3.connect(db) as c:
        assert c.execute("select count(*) from Unit").fetchone() == (2,)
    o.sources.close()


async def test_async_llm_and_parts(tmp_path):
    o = onto.load(UNITS)
    seen = []

    async def llm(prompt: str) -> str:
        seen.append(prompt)
        return '{"Unit": [{"name": "U%d"}]}' % len(seen)

    text = "\n\n".join("para %d " % i + "x" * 50 for i in range(10))
    rep = await o.aextract([("big", text)], llm, into=tmp_path / "x.db", chunk_chars=200)
    assert rep.calls == len(seen) > 1 and "Document big part 1/" in seen[0]
    assert rep.rows["Unit"] == rep.calls
    o.sources.close()


def test_prompt_lists_types_enums_and_rules(tmp_path):
    o = onto.load(UNITS)
    calls: list = []
    o.extract([("a.md", "x")], fake_llm(calls), into=tmp_path / "x.db", objects=["Unit"])
    p = calls[0][1]
    assert "Unit — A team in one region." in p and "Person" not in p
    assert "region: one of: north, south" in p and "name: str (the key: always give it)" in p
    assert "leave_days: int — days of annual leave" in p
    o.sources.close()


def test_what_extract_refuses():
    o = onto.load(UNITS)
    with pytest.raises(OntologyError, match="into="):
        o.extract([("a", "x")], lambda p: "{}")
    with pytest.raises(OntologyError, match="no object type 'Nope'"):
        o.extract([("a", "x")], lambda p: "{}", into=":memory:", objects=["Nope"])
    sql = onto.load(
        "ontology: s\nobjects:\n"
        "  T: {key: id, properties: {id: int}, bind: {sql: 'select 1 as id'}}\n"
    )
    with pytest.raises(OntologyError, match="writes only to a table"):
        sql.extract([("a", "x")], lambda p: "{}", into=":memory:")


def test_helpers(tmp_path):
    assert normalize_key("  Khối  ĐÀO tạo ") == normalize_key("khoi dao TAO")
    assert _parts("a\n\nb", 100) == ["a\n\nb"]
    assert all(len(p) <= 10 for p in _parts("x" * 25 + "\n\nyy", 10))
    (tmp_path / "n.txt").write_text("hello", encoding="utf-8")
    assert load_document(tmp_path / "n.txt") == ("n.txt", "hello")
    assert load_document(("n", "t")) == ("n", "t")
    assert load_document("just text\nhere", 3) == ("doc3", "just text\nhere")


def test_schema_puts_every_property_inside_its_instance(tmp_path):
    from operonx_ontology.extract import json_schema

    o = onto.load(UNITS)
    s = json_schema(o, ["Unit"])
    item = s["properties"]["Unit"]["items"]
    assert s["required"] == ["Unit"] and s["additionalProperties"] is False
    assert item["additionalProperties"] is False
    assert item["required"] == ["name", "region", "leave_days", "taxi_cap", "head"]
    assert item["properties"]["name"] == {"type": "string"}
    assert item["properties"]["region"] == {"enum": ["north", "south", None]}
    assert item["properties"]["leave_days"] == {"type": ["integer", "null"]}

    got = []

    def llm(prompt, schema=None):
        got.append(schema)
        return json.dumps({"Unit": [{"name": "A", "region": None, "leave_days": 3,
                                     "taxi_cap": None, "head": None}]})  # fmt: skip

    rep = o.extract([("a.md", "text")], llm, into=tmp_path / "x.db", objects=["Unit"], schema=True)
    assert got == [json_schema(o, ["Unit"])] and rep.rows == {"Unit": 1} and not rep.problems
    o.extract([("b.md", "text")], fake_llm([]), into=tmp_path / "y.db")  # no schema= by default
