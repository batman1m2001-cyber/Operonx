"""C21–C23: a project's stores (STORES_PLAN S3, V2_SYSTEM_PLAN §11)."""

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
        if f.rule in {"C21", "C22", "C23"}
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


def test_a_flow_named_as_a_store(tmp_path):
    root = _project(
        tmp_path,
        {
            "src/ledger/graph.py": (
                "from operonx import graph, op\n"
                "@op(retry=None)\n"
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
    ]


CONNECTS = """
import sqlite3
from contextlib import contextmanager

import psycopg_pool as pools
from operonx import Store
from operonx.providers.vector_stores._pg import get_pool

LEDGER = Store("ledger", resource="store:main")

POOL = pools.AsyncConnectionPool("x", open=False)


@contextmanager
def connect():
    con = sqlite3.connect("data/state.db")
    yield con


@LEDGER.reads
def balance(db, account):
    import psycopg

    with psycopg.connect("x") as cx:
        return cx.execute("select 1").fetchone()


@LEDGER.writes
async def seed(db, rows):
    pool = get_pool("x")
    async with await __import__("psycopg").AsyncConnection.connect("x") as cx:
        return pool, cx
"""


def test_a_connection_opened_by_the_project_is_flagged(tmp_path):
    """C21 for a connection or a pool the project opens; C22 when an operation opens its own."""
    root = _project(tmp_path, {"src/ledger/store.py": CONNECTS})
    lines = CONNECTS.splitlines()

    def at(text: str) -> int:
        return next(i for i, line in enumerate(lines, 1) if text in line)

    found = sorted((f.rule, f.line, f.message.split(":")[0]) for f in lint_path(root)
                   if f.rule in {"C21", "C22"})  # fmt: skip
    assert found == [
        (
            "C21",
            at("POOL ="),
            "module level opens a database connection (psycopg_pool.AsyncConnectionPool)",
        ),
        ("C21", at("sqlite3.connect"), "connect() opens a database connection (sqlite3.connect)"),
        (
            "C22",
            at("psycopg.connect"),
            "the store operation balance() opens its own connection (psycopg.connect)",
        ),
        (
            "C22",
            at("get_pool("),
            "the store operation seed() opens its own connection (operonx.providers.vector_stores._pg.get_pool)",
        ),
    ]  # `__import__("psycopg")` is not read: only names an import binds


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


TABLES = """
from operonx import Store

LEDGER = Store("ledger", "What we own.", resource="store:main", tables=["transactions"])
PRICES = Store("prices", "Public prices.", resource="store:main", tables=["prices"])

@LEDGER.reads
def worth(db):
    return db.execute(
        "with last as (select max(day) d from prices) "
        "select sum(t.amount * p.close) from transactions t join prices p on p.ticker = t.ticker "
        "where p.day = (select d from last) and extract(year from t.at) = 2026"
    ).fetchone()

@LEDGER.reads
@PRICES.reads
def worth_stacked(db):
    return db.execute(
        "select sum(t.amount * p.close) from transactions t join prices p on p.ticker = t.ticker"
    ).fetchone()

@PRICES.writes
def keep(db, rows):
    db.executemany(
        "insert into prices (ticker, day, close) values (?, ?, ?) "
        "on conflict (ticker, day) do update set close = excluded.close", rows
    )

@LEDGER.reads
def schema_of(db):
    return db.execute("select name from sqlite_master where type = 'table'").fetchall()
"""


def test_c22_reads_the_union_of_the_tables_of_an_operations_stores(tmp_path):
    """An operation's SQL names the tables of its stores: the union of their tables= when
    marks stack (V2_SYSTEM_PLAN §11.5 point 1); a table outside them is a missing thread."""
    root = _project(tmp_path, {"src/ledger/store.py": TABLES})
    found = [f for f in lint_path(root) if f.rule == "C22"]
    assert [(f.severity, f.message.split(":")[0]) for f in found] == [
        ("warning", "worth() names the table prices, which the tables= of LEDGER do not list")
    ]
    assert "@<store>.reads / .writes, stacked" in found[0].message


REDIS_CLIENTS = """
import redis
import redis.asyncio as aioredis
from redis.asyncio.cluster import ClusterNode, RedisCluster

_client = None


def client():
    return redis.Redis(host="h", port=6379)


def cluster(nodes):
    return RedisCluster(startup_nodes=[ClusterNode(h, 6379) for h in nodes])


async def from_url(url):
    return aioredis.from_url(url)
"""


def test_a_redis_client_made_by_the_project_is_flagged(tmp_path):
    """C21: the library opens a store's redis client from its resource (``api_type: redis``)."""
    root = _project(tmp_path, {"src/calls/_store.py": REDIS_CLIENTS})
    found = sorted(f.message.split(":")[0] for f in lint_path(root) if f.rule == "C21")
    assert found == [
        "client() opens a database connection (redis.Redis)",
        "cluster() opens a database connection (redis.asyncio.cluster.RedisCluster)",
        "from_url() opens a database connection (redis.asyncio.from_url)",
    ]

