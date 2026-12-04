"""H3, H4: what a rule may call — the project's functions, matches(), exists()."""

import datetime
import re
import sqlite3
import sys

import pytest

import operonx_ontology as onto
from operonx_ontology import ActionRefused, OntologyError
from operonx_ontology.__main__ import main
from operonx_ontology.rules import MATCH_MAX

HOME = """\
ontology: home
objects:
  Person:
    key: id
    properties: {id: str, name: str}
    bind: {table: people}
  Account:
    key: id
    properties: {id: str, owner: str, name: str}
    bind: {table: accounts}
actions:
  remember:
    on: Person
    params:
      kind: {enum: [alias, habit]}
      text: str
      refers_to: {type: str, optional: true}
    rules:
      - {rule: "not has_money(params.text)", message: a note never holds an amount of money}
      - rule: not matches(params.text, r'(?:\\d[ -]?){12,}')
        message: never a card number
      - rule: "params.kind != 'alias' or exists(Account, params.refers_to)"
        message: an alias names an account that is there
    run: homeacts2:remember
"""


def has_money(text):
    if text == "boom":
        raise RuntimeError("broken")
    return bool(re.search(r"\d+\s*(?:đ|vnd|tr|triệu|tỷ)\b", text or "", re.IGNORECASE))


FUNCTIONS = {"has_money": has_money}


@pytest.fixture()
def home(tmp_path, monkeypatch):
    db = tmp_path / "home.db"
    (tmp_path / "homeacts2.py").write_text(
        "def remember(onto, key, kind, text, refers_to):\n    return [kind, text, refers_to]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop("homeacts2", None)
    with sqlite3.connect(db) as c:
        c.execute("create table people (id text, name text)")
        c.executemany("insert into people values (?,?)", [("ong", "Ong"), ("em", "Mymy")])
        c.execute("create table accounts (id text, owner text, name text)")
        c.executemany(
            "insert into accounts values (?,?,?)",
            [("tcb", "ong", "Techcombank"), ("vcb", "em", "Vietcombank")],
        )
    o = onto.load(HOME, sources={"default": db}, functions=FUNCTIONS)
    yield o
    o.sources.close()


def call(o, text, kind="habit", refers_to=None, key="ong"):
    params = {"kind": kind, "text": text, "refers_to": refers_to}
    return [p.message for p in o.check(action="remember", key=key, params=params)]


def test_a_project_function_is_called_by_its_name(home):
    assert call(home, "likes short answers") == []
    assert call(home, "owes 5 triệu") == ["a note never holds an amount of money"]


def test_a_function_the_project_did_not_register_is_a_load_error():
    with pytest.raises(OntologyError) as got:
        onto.load(HOME)
    msg = str(got.value)
    assert "has_money() is not allowed" in msg and "matches, exists" in msg


@pytest.mark.parametrize(
    "functions, said",
    [
        ({"count": len}, "'count' is a built-in rule function"),
        ({"has money": len}, "'has money' is not a name"),
        ({"has_money": 3}, "'has_money' is not callable"),
    ],
)
def test_bad_functions_are_refused_at_load(functions, said):
    with pytest.raises(OntologyError, match=said):
        onto.load(HOME, functions=functions)


def test_matches_searches_a_pattern_written_in_the_rule(home):
    assert call(home, "card 4111 1111 1111 1111") == ["never a card number"]
    assert call(home, "call at 0901 234") == []


def test_a_pattern_is_checked_at_load():
    def load(pattern):
        text = HOME.replace(r"r'(?:\d[ -]?){12,}'", pattern)
        return onto.load(text, functions=FUNCTIONS)

    with pytest.raises(OntologyError, match="does not compile"):
        load(r"r'(\d'")
    with pytest.raises(OntologyError, match="exponential"):
        load(r"r'(\d+ ?)+'")
    load(r"r'(\d{4}[ -]?){3}\d{4}'")  # a bounded repeat of a fixed one: fine
    with pytest.raises(OntologyError, match="a raw string"):
        load(r"'\b\d{9}'")  # '\b' would be a backspace
    with pytest.raises(OntologyError, match="a pattern written in the rule"):
        load("params.kind")


def test_a_text_too_long_for_matches_is_refused_not_cut(home):
    (msg,) = call(home, "a" * MATCH_MAX + " 4111111111111111")
    assert msg.startswith("never a card number (could not be checked: the text is 10017 char")


def test_a_function_that_raises_refuses_the_call(home):
    log = []
    home.on_act = log.append
    (msg,) = call(home, "boom")
    assert msg == (
        "a note never holds an amount of money "
        "(could not be checked: has_money() failed: RuntimeError: broken)"
    )
    with pytest.raises(ActionRefused):
        home.act("remember", "ong", {"kind": "habit", "text": "boom"})
    assert log[-1]["outcome"] == "refused"


def test_exists_reads_whether_an_instance_is_there(home):
    assert call(home, "TCB", kind="alias", refers_to="tcb") == []
    (msg,) = call(home, "ACB", kind="alias", refers_to="acb")
    assert msg == "an alias names an account that is there (exists(Account, 'acb') is False)"
    assert call(home, "x", kind="alias") == [
        "an alias names an account that is there (exists(Account, None) is False)"
    ]
    assert call(home, "x", kind="habit") == []  # or: the rule does not read exists


def test_exists_sees_what_the_caller_sees(home):
    ong = home.scoped({"Account": {"owner": "ong"}})
    assert call(ong, "TCB", kind="alias", refers_to="tcb") == []
    assert call(ong, "VCB", kind="alias", refers_to="vcb") != []  # Mymy's account


def test_exists_names_an_object_type():
    with pytest.raises(OntologyError, match="no object type 'Acount'"):
        onto.load(HOME.replace("exists(Account,", "exists(Acount,"), functions=FUNCTIONS)
    with pytest.raises(OntologyError, match="exists takes an object type and a key"):
        onto.load(HOME.replace("exists(Account,", "exists("), functions=FUNCTIONS)


def test_the_command_line_and_the_admin_app_take_the_functions(home, tmp_path, monkeypatch):
    (tmp_path / "homerules.py").write_text(
        "import re\nFUNCTIONS = {'has_money': lambda t: bool(re.search(r'\\d', t or ''))}\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    file = tmp_path / "home.yaml"
    file.write_text(HOME)
    db = str(tmp_path / "home.db")
    assert main(["check", str(file), db]) == 1  # has_money is not there
    assert main(["check", str(file), db, "--functions", "homerules:FUNCTIONS"]) == 0
    assert main(["check", str(file), db, "--functions", "homerules:NOPE"]) == 1

    from operonx_ontology.admin import ontology_admin_app
    from tests.test_admin import call as get

    app = ontology_admin_app(file, {"default": db}, functions=FUNCTIONS)
    status, spec = get(app, "GET", "/spec")
    assert status == 200 and spec["ok"] and "remember" in spec["actions"]


def test_a_rule_compiled_without_the_ontology_cannot_use_exists():
    from operonx_ontology.rules import RuleError, compile_rule

    rule = compile_rule("exists(T, 1)", lambda p: False, [], "T", objects=["T"])
    with pytest.raises(RuleError, match="needs the ontology"):
        rule.evaluate(lambda p, m: None)


def test_an_ontology_made_directly_checks_its_functions(home):
    assert onto.Ontology(home.spec, functions=FUNCTIONS).functions == FUNCTIONS
    with pytest.raises(OntologyError, match="built-in"):
        onto.Ontology(home.spec, functions={"len": len}, today=datetime.date(2026, 1, 1))
