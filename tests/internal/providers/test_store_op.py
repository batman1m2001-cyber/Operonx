"""The ``store`` block (``docs/V2_BLOCK_CONTRACTS.md``, ``store``): a store's operations, run on
the sqlite backend against a real file.

What a store operation is: ``@LEDGER.reads`` / ``@LEDGER.writes`` on a ``Store`` declared with
``resource=`` make the function the operation; its first parameter is the backend's handle.
In a graph it is a node of kind ``store`` (``StoreOp``); elsewhere it runs at once. It takes
keywords only, and one called inside another of the same store runs on its handle. A store
with no resource has no operations.
"""

from __future__ import annotations

import sqlite3
import textwrap
from typing import List, Optional

import pytest

from operonx import END, START, ExecOp, Store, graph, op
from operonx.cli.blocks import blocks
from operonx.core.registry import ResourceHub
from operonx.providers.ops.store import StoreOp
from operonx.providers.stores import StoreConfig, StoreType, create_store
from operonx.stores import touched_by

pytestmark = pytest.mark.unit

SCHEMA = """
create table if not exists notes (id integer primary key, text text not null unique, at real);
"""

NOTES = Store("t5a_notes", "A table of notes, for the store tests.", resource="store:t5a",
              tables=["notes"])  # fmt: skip


@NOTES.writes(idempotent=True)
def make_tables(db) -> None:
    """The tables, made if they are not there."""
    db.executescript(SCHEMA)


@NOTES.writes
def add(db, text: str, at: Optional[float] = None) -> int:
    """One note; its id."""
    make_tables()  # another operation of the store: on the same handle
    return db.execute("insert into notes (text, at) values (?, ?)", (text, at)).lastrowid


@NOTES.writes(idempotent=True)
def add_twice_then_fail(db, text: str) -> None:
    """Adds a note, then raises: nothing of it is kept."""
    db.execute("insert into notes (text) values (?)", (text,))
    raise RuntimeError("after the insert")


@NOTES.reads
def texts(db, like: str = "%") -> List[str]:
    """The notes' texts, oldest first."""
    return [
        r["text"]
        for r in db.execute("select text from notes where text like ? order by id", (like,))
    ]


@NOTES.reads
def sneaky(db) -> None:
    """A read that tries to write."""
    db.execute("insert into notes (text) values ('x')")


@pytest.fixture
def hub(tmp_path):
    yaml = textwrap.dedent(f"""
        store:t5a:
          api_type: sqlite
          path: {(tmp_path / "data" / "notes.db").as_posix()}
          timeout: 0.2
    """)
    (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:
        yield tmp_path / "data" / "notes.db"
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


async def _run(g, errors="raise", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


# ─── the contract: ports, kind, verb, resource, policies ────────────────


def test_in_a_graph_an_operation_is_a_store_node_with_its_ports():
    @graph
    def g(text: str):
        a = add(text=text)
        START >> a >> END

    node = g(text="x")._ops["a"]
    assert isinstance(node, StoreOp)
    assert (node.kind, node.verb, node.resource) == ("store", "write", "store:t5a")
    assert list(node.inputs) == ["text", "at"]  # the handle is not a port
    assert node.inputs["text"].required and not node.inputs["at"].required
    assert list(node.outputs) == ["value"] and node.outputs["value"].type is int
    assert node.description == "One note; its id."


def test_the_ir_record_of_an_operation():
    @graph
    def g():
        r = texts(like="a%")
        START >> r >> END

    assert g()._ops["r"].operation == {
        "store": "t5a_notes",
        "name": "texts",
        "verb": "read",
        "tables": ["notes"],
        "idempotent": False,
        "parameters": [{"name": "like", "type": "str", "required": False}],
        "returns": "List[str]",
    }


def test_a_write_is_never_retried_unless_it_is_idempotent():
    from operonx import Retry
    from operonx.core.ops import GraphOp

    @graph
    def g(text: str):
        a = add(text=text)
        m = make_tables()
        START >> a >> m >> END

    built = g(text="x")
    assert built._ops["a"]._retry_off  # not even by the run's default retry
    assert not built._ops["m"]._retry_off and built._ops["m"]._policy is None
    with pytest.raises(ValueError, match="never retried"):
        with GraphOp(name="g"):
            add(text="x", retry=Retry())
    with GraphOp(name="g"):
        m = make_tables(retry=Retry(max_attempts=2))
    assert m._policy.retry.max_attempts == 2


def test_a_write_takes_no_cache_and_a_read_takes_retry_and_cache():
    from operonx import Retry
    from operonx.core.ops import GraphOp

    with pytest.raises(ValueError, match="never memoised"):
        with GraphOp(name="g"):
            make_tables(cache=True)
    with GraphOp(name="g"):
        r = texts(retry=Retry(max_attempts=2), cache=True)
    assert r._policy.retry.max_attempts == 2 and r.cache is True


def test_the_handle_must_be_the_first_parameter():
    with pytest.raises(TypeError, match="first parameter"):

        @NOTES.reads
        def nothing() -> int:
            return 1


def test_a_resource_is_a_store_resource_and_tables_go_with_it():
    with pytest.raises(TypeError, match="store:<name>"):
        Store("t5a_bad", resource="http:x")
    with pytest.raises(TypeError, match="tables="):
        Store("t5a_bad", tables=["a"])
    with pytest.raises(TypeError, match="resource="):
        Store("t5a_bad").writes(idempotent=True)


def test_a_store_with_no_resource_has_no_operations():
    bare = Store("t5a_bare", "A store with no resource.")
    for how in (bare.reads, bare.writes):
        with pytest.raises(TypeError, match="operonx migrate"):

            @how
            def balance(db) -> int:
                return 1


def test_an_operation_takes_keywords_only():
    with pytest.raises(TypeError, match="keywords only"):
        texts("a%")
    with pytest.raises(TypeError, match="keywords only"):
        texts(object(), like="a%")  # a handle passed by hand


# ─── the sqlite backend, on a real file ─────────────────────────────────


async def test_a_graph_writes_then_reads_a_real_file(hub):
    @graph
    def keep(first: str, second: str):
        a = add(text=first)
        b = add(text=second)
        r = texts()
        START >> a >> b >> r >> END

    out = await _run(keep, first="milk", second="bread")
    assert out["value"] == ["milk", "bread"]
    with sqlite3.connect(hub) as con:  # it is on disk
        assert con.execute("select count(*) from notes").fetchone()[0] == 2


async def test_outside_a_graph_an_operation_runs_on_its_own_handle(hub):
    assert add(text="a") == 1
    assert texts() == ["a"]
    assert texts(like="b%") == []


async def test_an_operation_inside_another_runs_on_its_handle(hub):
    seen = []

    @NOTES.writes
    def add_two(db, first: str, second: str) -> List[int]:
        seen.append(db)
        ids = [add(text=first), add(text=second)]  # each on this handle: one transaction
        seen.append(texts())  # a read inside the write sees what it wrote
        return ids

    assert add_two(first="a", second="b") == [1, 2]
    assert seen[1] == ["a", "b"]

    @NOTES.writes
    def add_then_fail(db, text: str) -> None:
        add(text=text)
        raise RuntimeError("after the inner write")

    with pytest.raises(RuntimeError):
        add_then_fail(text="c")
    assert texts() == ["a", "b"]  # the inner write was in the outer transaction: undone


async def test_a_write_inside_a_read_is_refused(hub):
    make_tables()

    @NOTES.reads
    def read_then_write(db) -> None:
        add(text="x")

    with pytest.raises(TypeError, match="reads only"):
        read_then_write()


async def test_a_node_runs_the_operations_it_calls_on_its_handle(hub):
    @graph
    def g(text: str):
        a = add(text=text)  # add calls make_tables() inside: same handle
        START >> a >> END

    assert (await _run(g, text="n"))["value"] == 1
    assert texts() == ["n"]


async def test_a_write_that_raises_keeps_nothing(hub):
    make_tables()
    with pytest.raises(RuntimeError):
        add_twice_then_fail(text="half")
    assert texts() == []


@pytest.mark.parametrize(
    "case,expected",
    [("conflict", "conflict"), ("denied", "denied"), ("timeout", "timeout")],
)
async def test_each_failure_type_a_store_gives(hub, case, expected):
    make_tables()
    add(text="taken")
    seen = []

    @op
    def handler(failed: dict = None):
        seen.append(failed)
        return {"ok": True}

    if case == "conflict":

        @graph
        def g():
            a = add(text="taken")
            a.on_error(handler())
            START >> a >> END

    elif case == "denied":

        @graph
        def g():
            a = sneaky()
            a.on_error(handler())
            START >> a >> END

    else:

        @graph
        def g():
            a = add(text="late")
            a.on_error(handler())
            START >> a >> END

    lock = None
    if case == "timeout":  # another connection holds the write lock past the resource's 0.2 s
        lock = sqlite3.connect(hub)
        lock.execute("begin immediate")
    try:
        await _run(g)
    finally:
        if lock is not None:
            lock.rollback()
            lock.close()
    assert [(f["type"], f["kind"], f["block"]) for f in seen] == [(expected, "store", "a")]


def test_the_config_and_the_backends_not_built_yet(tmp_path):
    assert StoreConfig().api_type is StoreType.SQLITE
    with pytest.raises(ValueError, match="path"):
        create_store(StoreConfig())
    for name in ("postgres", "clickhouse"):
        with pytest.raises(NotImplementedError):
            create_store(StoreConfig(api_type=name))
    store = create_store(StoreConfig(path=str(tmp_path / "x.db")))
    with store.handle(write=True) as db:
        db.execute("create table t (a)")
    with store.handle(write=False) as db:
        assert db.execute("select count(*) from t").fetchone()[0] == 0


def test_an_operation_keeps_the_mark_the_ir_threads_read():
    assert touched_by(texts) == [("store", "t5a_notes", "reads")]
    assert touched_by(add) == [("store", "t5a_notes", "writes")]


# ─── operonx blocks --json ──────────────────────────────────────────────


def test_the_store_kind_is_built_and_lists_its_class():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "store"]
    assert kind["status"] == "built"
    assert kind["resource_category"] == "store"
    assert kind["verbs"] == ["read", "write"]
    assert [c["name"] for c in kind["classes"]] == [
        "operonx.providers.ops.store.StoreOp",
        "operonx.app.jobs.runs.RunsOp",  # the read of a job's record, `runs:<job>` (step 5b)
    ]
    assert kind["classes"][0]["ports"] is None  # an operation's ports are its own


# ─── the IR ─────────────────────────────────────────────────────────────

IR_STORE = """
from typing import List
from operonx import Store

BOOK = Store("t5a_book", "Every entry.", resource="store:t5a", tables=["entries"])

@BOOK.reads
def entries(db, owner: str) -> List[dict]:
    return []

@BOOK.writes(idempotent=True)
def keep(db, rows: List[dict]) -> int:
    return 0
"""

IR_FLOW = """
from operonx import END, START, graph
from t5a_ir_store import entries, keep

@graph
def keep_book(owner, rows):
    k = keep(rows=rows)
    e = entries(owner=owner)
    START >> k >> e >> END
"""


def test_the_ir_shows_each_operation_and_the_store_its_resource_and_tables(tmp_path):
    from operonx.ir.extract import extract_project
    from operonx.ir.manifest import Manifest

    (tmp_path / "t5a_ir_store.py").write_text(IR_STORE, encoding="utf-8")
    (tmp_path / "t5a_ir_flow.py").write_text(IR_FLOW, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        '[project]\nname="d"\n[[graph]]\nname="keep_book"\nentry="t5a_ir_flow:keep_book"\n',
        encoding="utf-8",
    )
    ir = extract_project(Manifest.load(tmp_path))
    nodes = {n["name"]: n for g in ir["graphs"] for n in g["nodes"]}
    k, e = nodes["k"], nodes["e"]
    assert (k["block_kind"], k["resource"], k["writes"]) == ("store", "store:t5a", ["t5a_book"])
    assert (e["block_kind"], e["reads"]) == ("store", ["t5a_book"])
    assert k["operation"] == {
        "store": "t5a_book",
        "name": "keep",
        "verb": "write",
        "tables": ["entries"],
        "idempotent": True,
        "parameters": [{"name": "rows", "type": "List[dict]", "required": True}],
        "returns": "int",
    }
    (book,) = [s for s in ir["stores"] if s["name"] == "t5a_book"]
    assert (book["resource"], book["tables"]) == ("store:t5a", ["entries"])
    assert [w["op"] for w in book["writers"]] == ["keep_book.k"]
    assert [r["op"] for r in book["readers"]] == ["keep_book.e"]
