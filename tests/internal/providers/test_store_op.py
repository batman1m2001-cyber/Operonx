"""The ``store`` block (``docs/V2_BLOCK_CONTRACTS.md``, ``store``): a store's operations, run on
the sqlite backend against a real file.

What a store operation is: ``@LEDGER.reads`` / ``@LEDGER.writes`` on a ``Store`` declared with
``resource=`` make the function the operation; its first parameter is the backend's handle.
In a graph it is a node of kind ``store`` (``StoreOp``); elsewhere it runs at once. It takes
keywords only, and one called inside another on the same resource runs on its handle. A store
with no resource has no operations.
"""

from __future__ import annotations

import asyncio
import sqlite3
import textwrap
import threading
from typing import List, Optional

import pytest

from operonx import END, PARENT, START, ExecOp, Store, graph, op
from operonx.cli.blocks import blocks
from operonx.core.registry import ResourceHub
from operonx.providers.ops.store import StoreOp
from operonx.providers.stores import StoreConfig, StoreType, create_store
from operonx.stores import _BACKENDS, touched_by

pytestmark = pytest.mark.unit

SCHEMA = """
create table if not exists notes (id integer primary key, text text not null unique, at real);
"""

NOTES = Store("t5a_notes", "A table of notes, for the store tests.", resource="store:t5a",
              tables=["notes"])  # fmt: skip


@NOTES.writes(idempotent=True)
def make_tables(db) -> None:
    """The tables, made if they are not there."""
    db.execute(SCHEMA)  # one statement: executescript would commit the write's transaction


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


TAGS = Store("t5a_tags", "Tags on the same file as the notes.", resource="store:t5a",
             tables=["tags"])  # fmt: skip


@TAGS.writes
def tag(db, text: str) -> int:
    """One tag; its id."""
    db.execute("create table if not exists tags (id integer primary key, text text not null)")
    return db.execute("insert into tags (text) values (?)", (text,)).lastrowid


@TAGS.reads
def tags(db) -> List[str]:
    """Every tag's text."""
    return [r["text"] for r in db.execute("select text from tags order by id")]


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
        "stores": ["t5a_notes"],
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


@NOTES.reads
def counted(db, like: str = "%") -> dict:
    """The notes' texts and how many: two outputs."""
    rows = [r["text"] for r in db.execute("select text from notes where text like ?", (like,))]
    if not rows:
        return {"rows": [], "count": 0}
    return {"rows": rows, "count": len(rows)}


class Refused(ValueError):
    http_status = 400


@NOTES.writes
def add_checked(db, text: str) -> int:
    """A note, refused when it is empty: the project's own exception."""
    if not text:
        raise Refused("a note needs a text")
    return db.execute("insert into notes (text) values (?)", (text,)).lastrowid


async def test_an_operation_returning_a_dict_gives_named_outputs_as_a_transform(hub):
    @graph
    def keep(first: str):
        a = add(text=first)
        c = counted()
        START >> a >> c >> END

    built = keep(first=PARENT["first"])
    node = built._ops["c"]
    assert set(node.outputs) == {"rows", "count"}
    assert set(built._ops["a"].outputs) == {"value"}  # any other return: `value`
    out = await _run(keep, first="milk")
    assert out["rows"] == ["milk"] and out["count"] == 1 and "value" not in out


async def test_an_exception_the_project_raises_in_an_operation_passes_through_unchanged(hub):
    @graph
    def keep(text: str):
        a = add_checked(text=text)
        START >> a >> END

    with pytest.raises(Exception) as got:
        await _run(keep, text="")
    assert type(got.value.__cause__ or got.value).__name__ in ("Refused", "OpFailed")
    out = await _run(keep, errors="record", text="")
    (record,) = out["$errors"].values()
    assert record["type"] == "Refused" and record["http_status"] == 400
    assert record["reason"] == "a note needs a text" and record["failed"] == "internal"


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


async def test_two_stores_on_one_resource_share_one_transaction(hub):
    seen = []

    @NOTES.writes
    def note_and_tag(db, text: str, fail: bool = False) -> None:
        add(text=text)
        seen.append(db)
        tag(text=text)  # another store, the same file: this handle, this transaction
        if fail:
            raise RuntimeError("after both writes")

    note_and_tag(text="a")
    assert (texts(), tags()) == (["a"], ["a"])
    with pytest.raises(RuntimeError):
        note_and_tag(text="b", fail=True)
    assert (texts(), tags()) == (["a"], ["a"])  # both undone


async def test_a_write_of_another_store_inside_a_read_is_refused(hub):
    make_tables()

    @NOTES.reads
    def read_then_tag(db) -> None:
        tag(text="x")

    with pytest.raises(TypeError, match="reads only"):
        read_then_tag()


async def test_a_plain_operation_inside_an_async_one_is_refused_and_the_reverse(hub):
    make_tables()

    @NOTES.reads
    async def async_read(db) -> List[str]:
        return texts()  # a plain def on the async handle

    with pytest.raises(TypeError, match="plain def and is called inside async def"):
        await async_read()

    @NOTES.reads
    async def async_texts(db) -> List[str]:
        return [r["text"] for r in db.execute("select text from notes")]

    @NOTES.reads
    def plain_read(db) -> object:
        return asyncio.run(async_texts())  # its handle would be the sync one

    with pytest.raises(TypeError, match="async def and is called inside plain def"):
        await asyncio.to_thread(plain_read)  # a loop of its own, in a thread
    assert await async_texts() == []


async def test_an_async_operation_gets_the_async_handle_and_a_plain_node_runs_off_the_loop(hub):
    make_tables()
    where = {}

    @NOTES.writes
    async def add_async(db, text: str) -> int:
        where["async"] = threading.get_ident()
        return db.execute("insert into notes (text) values (?)", (text,)).lastrowid

    @NOTES.reads
    def count(db) -> int:
        where["plain"] = threading.get_ident()
        return db.execute("select count(*) from notes").fetchone()[0]

    @graph
    def g(text: str):
        a = add_async(text=text)
        c = count()
        START >> a >> c >> END

    built = g(text="x")
    assert (built._ops["a"].bound, built._ops["c"].bound) == ("io", "cpu")
    assert (await _run(g, text="x"))["value"] == 1
    loop = threading.get_ident()
    assert where["async"] == loop and where["plain"] != loop  # the plain def ran in a thread


async def test_a_hub_swap_reaches_an_operation_that_already_ran(hub, tmp_path):
    @graph
    def g(text: str):
        a = add(text=text)
        START >> a >> END

    engine = ExecOp(g, params={"text": None}, errors="raise")
    await engine.invoke({"text": "first"})
    other = tmp_path / "other.db"
    ResourceHub.instance().register(StoreConfig(path=str(other)), "store:t5a", persist=False)
    make_tables()
    await engine.invoke({"text": "second"})  # the same built op, the new file
    assert texts() == ["second"]
    with sqlite3.connect(hub) as con:
        assert [r[0] for r in con.execute("select text from notes")] == ["first"]


async def test_a_relative_path_is_read_from_the_resources_folder(tmp_path, monkeypatch):
    (tmp_path / "conf").mkdir()
    (tmp_path / "conf" / "resources.yaml").write_text(
        "store:t5a:\n  api_type: sqlite\n  path: data/rel.db\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)  # not the working directory's
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(tmp_path / "conf" / "resources.yaml"))
    try:
        make_tables()
        assert (tmp_path / "conf" / "data" / "rel.db").is_file()
        assert not (tmp_path / "data").exists()
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


def test_the_backend_is_looked_up_when_a_handle_opens_not_when_the_engine_is_made(tmp_path):
    (tmp_path / "resources.yaml").write_text(
        "store:t5a:\n  api_type: sqlite\n  path: ${T5A_UNSET_STATE}\n", encoding="utf-8"
    )
    before = ResourceHub._instance
    with pytest.warns(Warning):
        ResourceHub.set_instance(ResourceHub.from_yaml(tmp_path / "resources.yaml"))
    try:

        @graph
        def g(text: str):
            a = add(text=text)
            START >> a >> END

        _BACKENDS.pop("store:t5a", None)
        ExecOp(g, params={"text": None})  # no location needed until a handle opens
        with pytest.raises(RuntimeError, match="T5A_UNSET_STATE"):
            add(text="x")
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


# ─── schema=: the library makes a store's tables at the first open ─────

EVENTS = Store("t5b_events", "Events, their table made by the library.", resource="store:t5b",
               tables=["events"],
               schema="create table if not exists events (id integer primary key, what text);")  # fmt: skip


@EVENTS.reads
def events(db) -> List[str]:
    """Every event, oldest first."""
    return [r["what"] for r in db.execute("select what from events order by id")]


@EVENTS.writes
def happen(db, what: str) -> int:
    """One event; its id."""
    return db.execute("insert into events (what) values (?)", (what,)).lastrowid


BARE = Store("t5b_bare", "Rows whose table a job makes.", resource="store:t5c", tables=["rows"])


@BARE.reads
def row_count(db) -> int:
    """How many rows."""
    return db.execute("select count(*) from rows").fetchone()[0]


@pytest.fixture
def new_files(tmp_path):
    (tmp_path / "resources.yaml").write_text(
        "store:t5b:\n  api_type: sqlite\n  path: new/events.db\n"
        "store:t5c:\n  api_type: sqlite\n  path: none/rows.db\n",
        encoding="utf-8",
    )
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(tmp_path / "resources.yaml"))
    try:
        yield tmp_path
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


async def test_the_first_read_on_a_new_file_is_empty(new_files):
    assert events() == []  # the schema ran on a write connection before the read opened
    assert (new_files / "new" / "events.db").is_file()

    @graph
    def g(what: str):
        h = happen(what=what)
        e = events()
        START >> h >> e >> END

    assert (await _run(g, what="born"))["value"] == ["born"]


def test_two_threads_run_the_schema_once(new_files, monkeypatch):
    from operonx.providers.stores.sqlite import SqliteStore

    calls = []
    real = SqliteStore.prepare

    def slow_prepare(self, schemas):
        calls.append(list(schemas))
        threading.Event().wait(0.1)  # the other thread arrives meanwhile
        real(self, schemas)

    monkeypatch.setattr(SqliteStore, "prepare", slow_prepare)
    gate = threading.Barrier(2)
    got = []

    def first_read():
        gate.wait()
        got.append(events())

    threads = [threading.Thread(target=first_read) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got == [[], []]
    assert calls == [[EVENTS.schema]]  # once, for the one store with a schema on store:t5b


def test_a_store_declared_later_runs_its_schema_at_the_next_handle(new_files):
    assert events() == []
    later = Store("t5b_later", "Declared after the backend opened.", resource="store:t5b",
                  schema="create table if not exists later (x);")  # fmt: skip

    @later.reads
    def count_later(db) -> int:
        return db.execute("select count(*) from later").fetchone()[0]

    assert count_later() == 0


def test_a_missing_table_is_not_found():
    from operonx.core.policy import failure_type

    con = sqlite3.connect(":memory:")
    with pytest.raises(sqlite3.OperationalError) as caught:
        con.execute("select * from nowhere")
    assert failure_type(caught.value) == "not_found"


async def test_no_schema_and_no_file_fails_transport(new_files):
    seen = []

    @op
    def handler(failed: dict = None):
        seen.append(failed)
        return {"ok": True}

    @graph
    def g():
        r = row_count()
        r.on_error(handler())
        START >> r >> END

    await _run(g)
    assert [f["type"] for f in seen] == ["transport"]
    assert not (new_files / "none").exists()  # a read makes nothing


def test_schema_is_text_and_goes_with_a_resource():
    with pytest.raises(TypeError, match="schema= is the DDL"):
        Store("t5b_bad", resource="store:t5b", schema=["create table x (a)"])
    with pytest.raises(TypeError, match="schema= goes with"):
        Store("t5b_bad", schema="create table if not exists x (a);")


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


def test_the_config_and_the_sqlite_backend(tmp_path):
    assert StoreConfig().api_type is StoreType.SQLITE
    assert [t.value for t in StoreType] == ["sqlite", "postgres", "redis"]
    with pytest.raises(ValueError, match="path"):
        create_store(StoreConfig())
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
        "stores": ["t5a_book"],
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


# ─── marks stack: one operation of several stores on one resource (§11.5 point 1) ───


@NOTES.reads
@TAGS.reads
def everything(db) -> List[str]:
    """Every note's text, then every tag's: one read of two stores."""
    rows = db.execute("select text from notes order by id").fetchall()
    return [r["text"] for r in rows] + tags()


def test_marks_stack_into_one_operation_of_each_store():
    @graph
    def g():
        e = everything()
        START >> e >> END

    node = g()._ops["e"]
    assert [s.name for s in node.stores] == ["t5a_notes", "t5a_tags"]  # the marks, top-down
    assert (node.verb, node.resource) == ("read", "store:t5a")
    assert node.operation["stores"] == ["t5a_notes", "t5a_tags"]
    assert node.operation["tables"] == ["notes", "tags"]  # the stores' together
    assert node.specific_metadata["stores"] == ["t5a_notes", "t5a_tags"]
    assert touched_by(everything) == [
        ("store", "t5a_notes", "reads"),
        ("store", "t5a_tags", "reads"),
    ]


def test_a_stacked_operation_runs_on_one_handle(hub, monkeypatch):
    add(text="n1")
    tag(text="t1")
    opened = []
    kind = type(_BACKENDS["store:t5a"].backend)
    real = kind.handle

    def counting(self, write):
        opened.append(write)
        return real(self, write)

    monkeypatch.setattr(kind, "handle", counting)
    assert everything() == ["n1", "t1"]  # tags() inside runs on the same handle
    assert opened == [False]


def _stack(top, bottom):
    def two(db) -> None:
        """Marked twice."""

    return top(bottom(two))


def test_marks_that_cannot_stack_are_refused_at_the_line_of_the_function():
    line = _stack.__code__.co_firstlineno + 1  # `def two`
    where = rf"test_store_op\.py:{line}: store operation two\(\)"
    with pytest.raises(
        TypeError, match=where + r" .*store:t5a and @t5b_events\.reads on store:t5b"
    ):
        _stack(EVENTS.reads, NOTES.reads)
    with pytest.raises(TypeError, match=where + r" .*one verb"):
        _stack(NOTES.writes, TAGS.reads)
    with pytest.raises(TypeError, match=where + r" .*different idempotent="):
        _stack(NOTES.writes(idempotent=True), TAGS.writes)
    with pytest.raises(TypeError, match=where + r" is marked @t5a_notes\.reads twice"):
        _stack(NOTES.reads, NOTES.reads)
    # the same verb, resource and idempotent= stack
    both = _stack(NOTES.writes(idempotent=True), TAGS.writes(idempotent=True))
    assert touched_by(both) == [("store", "t5a_notes", "writes"), ("store", "t5a_tags", "writes")]


IR2_STORE = """
from typing import List
from operonx import Store

BOOK = Store("t5d_book", "Every entry.", resource="store:t5d", tables=["entries"])
NAMES = Store("t5d_names", "Who is who.", resource="store:t5d", tables=["names"])

@BOOK.reads
@NAMES.reads
def entries_by_name(db, owner: str) -> List[dict]:
    return []
"""

IR2_FLOW = """
from operonx import END, START, graph
from t5d_ir_store import entries_by_name

@graph
def look(owner):
    r = entries_by_name(owner=owner)
    START >> r >> END
"""


def test_the_ir_draws_a_thread_to_each_store_of_a_stacked_operation(tmp_path):
    from operonx.ir.extract import extract_project
    from operonx.ir.manifest import Manifest

    (tmp_path / "t5d_ir_store.py").write_text(IR2_STORE, encoding="utf-8")
    (tmp_path / "t5d_ir_flow.py").write_text(IR2_FLOW, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        '[project]\nname="d"\n[[graph]]\nname="look"\nentry="t5d_ir_flow:look"\n',
        encoding="utf-8",
    )
    ir = extract_project(Manifest.load(tmp_path))
    (r,) = [n for g in ir["graphs"] for n in g["nodes"] if n["name"] == "r"]
    assert r["reads"] == ["t5d_book", "t5d_names"]
    assert r["operation"]["stores"] == ["t5d_book", "t5d_names"]
    assert r["operation"]["tables"] == ["entries", "names"]
    readers = {s["name"]: [x["op"] for x in s["readers"]] for s in ir["stores"]}
    assert readers["t5d_book"] == readers["t5d_names"] == ["look.r"]  # listed under each


def test_where_a_sqlite_store_is_is_its_file(hub):
    assert NOTES.where == TAGS.where == str(hub)  # the resource's path, from its file's folder
    assert not hub.exists()  # nothing opened
