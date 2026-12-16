"""C21–C24: a project's stores (STORES_PLAN S3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from operonx.lint.rules import lint_path

pytestmark = pytest.mark.unit

STORE = '''
from operonx import Store

ledger = Store("ledger", "What we own.", resource="store:main")

@ledger.reads
def balance(db, account):
    """select the balance from the ledger (a docstring is not SQL)."""
    return db.execute("SELECT sum(amount) FROM transactions WHERE account = ?", (account,)).fetchone()

@ledger.writes
def add(db, row):
    def one(r):
        db.execute(f"insert into transactions values ({r})")
    one(row)

def _rows(db):
    return db.execute("select * from transactions")
'''

OPS = """
from operonx import graph, op
from ledger.store import add, balance

@op
def keep(row: dict):
    add(row=row)
    return {"ok": True}

@graph
def keep_ledger(row):
    k = keep(row=row)
"""


def _project(tmp_path: Path, files: dict) -> Path:
    root = tmp_path / "shop"
    base = {
        "operonx.toml": '[app]\nentry = "app.main:APP"\n',
        "src/ledger/__init__.py": "",
        "src/ledger/store.py": STORE,
    }
    for rel, text in {**base, **files}.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


def _found(root: Path) -> list:
    return sorted(
        (f.rule, f.file.name, f.severity)
        for f in lint_path(root)
        if f.rule in {"C21", "C22", "C23", "C24"}
    )


def test_a_project_that_keeps_the_convention_is_clean(tmp_path):
    assert _found(_project(tmp_path, {"src/ledger/ops.py": OPS})) == []


def test_sql_outside_a_store_is_found(tmp_path):
    root = _project(
        tmp_path,
        {
            "src/ledger/ops.py": (
                "from operonx import op\n"
                'Q = "delete from transactions where id = ?"\n'
                "@op\n"
                "def wipe(db):\n"
                '    db.execute("UPDATE accounts SET closed = 1")\n'
                '    log = "select a file from the list"  # prose, and it reads as SQL: opted out\n'
                "    return {}\n"
            ),
            "tests/test_x.py": 'Q = "insert into transactions values (1)"\n',
            "scripts/seed.py": 'Q = "insert into transactions values (1)"\n',
        },
    )
    # one finding a function (its first statement), one for the module's own; tests and scripts are not read
    assert _found(root) == [("C21", "ops.py", "error")] * 2
    ops = root / "src/ledger/ops.py"
    ops.write_text(
        ops.read_text(encoding="utf-8").replace(
            'closed = 1")', 'closed = 1")  # operonx: allow[C21]'
        ),
        encoding="utf-8",
    )
    assert _found(root) == [("C21", "ops.py", "error")]


def test_a_marked_function_may_hold_sql_anywhere(tmp_path):
    one_file = (
        "from operonx import Store\n"
        'notes = Store("notes", resource="store:main")\n'
        'SCHEMA = "create table if not exists notes (text)"\n'  # a module that declares a Store is a store's module
        "@notes.writes\n"
        "def keep(db, text):\n"
        '    db.execute("insert into notes values (?)", (text,))\n'
    )
    assert _found(_project(tmp_path, {"src/notes.py": one_file})) == []


def test_a_public_store_function_with_sql_is_marked(tmp_path):
    root = _project(
        tmp_path,
        {
            "src/prices/__init__.py": "",
            "src/prices/store.py": 'def latest(db):\n    return db.execute("select * from prices")\n',
        },
    )
    assert _found(root) == [("C22", "store.py", "error")]


def test_a_store_with_no_resource_is_asked_for_one_not_for_a_mark_it_refuses(tmp_path):
    """operonx 2: a Store with no resource= refuses @X.reads, so C22 names the resource and the
    operation's form instead of the mark alone (a 1.x project after `operonx migrate`)."""
    store = (
        "from operonx import Store\n"
        'PRICES = Store("prices", "Public prices.")\n'
        'def latest():\n    return con.execute("select * from prices")\n'
    )
    root = _project(tmp_path, {"src/prices/__init__.py": "", "src/prices/store.py": store})
    [f] = [f for f in lint_path(root) if f.rule == "C22"]
    assert f.severity == "error" and f.file.name == "store.py"
    assert "PRICES" in f.message and 'resource="store:<name>"' in f.message
    assert "latest(db, ...)" in f.message and "add @<store>.reads" not in f.message
    # with a resource, the mark is the fix, as before
    store = store.replace('"Public prices.")', '"Public prices.", resource="store:main")')
    root = _project(tmp_path / "b", {"src/prices/__init__.py": "", "src/prices/store.py": store})
    [f] = [f for f in lint_path(root) if f.rule == "C22"]
    assert "add @<store>.reads" in f.message


def test_a_flow_named_as_a_store_and_the_old_keywords(tmp_path):
    root = _project(
        tmp_path,
        {
            "src/ledger/graph.py": (
                "from operonx import graph, op\n"
                '@op(writes="ledger", retry=None)\n'
                "def keep(row: dict):\n"
                "    return {}\n"
                "@graph\n"
                "def ledger_flow(row):\n"
                "    k = keep(row=row)\n"
                "@graph\n"
                "def ledger(row):\n"
                "    k = keep(row=row)\n"
                "@graph\n"
                "def keep_ledger(row):\n"
                "    k = keep(row=row)\n"
            )
        },
    )
    assert _found(root) == [
        ("C23", "graph.py", "error"),
        ("C23", "graph.py", "error"),
        ("C24", "graph.py", "warning"),
    ]


def test_a_store_operation_with_options_is_marked(tmp_path):
    """operonx 2: ``@notes.writes(idempotent=True)`` marks the function as ``@notes.writes`` does."""
    store = 'from operonx import Store\nNOTES = Store("notes", resource="store:main", tables=["notes"])\n'
    ops = (
        "from notes.store import NOTES\n"
        "@NOTES.writes(idempotent=True)\n"
        "def keep(db, text):\n"
        '    db.execute("insert or replace into notes values (?)", (text,))\n'
    )
    files = {"src/notes/__init__.py": "", "src/notes/store.py": store, "src/notes/ops.py": ops}
    assert _found(_project(tmp_path, files)) == []
    bare = ops.replace("@NOTES.writes(idempotent=True)\n", "")
    assert _found(_project(tmp_path / "b", {**files, "src/notes/ops.py": bare})) == [
        ("C21", "ops.py", "error")
    ]
