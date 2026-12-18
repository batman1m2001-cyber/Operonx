"""The postgres backend of a ``store:`` resource (``docs/V2_SYSTEM_PLAN.md`` §11.2).

The unit tests run on a fake pool: what reaches the database is the SQL the backend sends
around an operation (the transaction, ``READ ONLY``, the schema). One live test runs on a
real database when ``PG_DSN`` is set, and is skipped otherwise.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager, contextmanager
from typing import List

import pytest

from operonx import END, START, ExecOp, Store, graph
from operonx.core.policy import failure_type
from operonx.core.registry import ResourceHub
from operonx.providers.stores import StoreConfig, create_store
from operonx.providers.stores.postgres import PostgresStore

pytestmark = pytest.mark.unit

PG = Store("t9p_pg", "Rows on a fake postgres.", resource="store:t9p", tables=["items"],
           schema="create table if not exists items (id serial primary key, name text);")  # fmt: skip


@PG.reads
def names(db) -> List[str]:
    """Every item's name."""
    db.execute("select name from items")
    return ["n"]


@PG.writes
def put(db, name: str, fail: bool = False) -> None:
    """One item."""
    db.execute("insert into items (name) values (%s)")
    if fail:
        raise RuntimeError("after the insert")


@PG.reads
async def anames(db) -> List[str]:
    """Every item's name, async."""
    await db.execute("select name from items")
    return ["a"]


@PG.writes
async def aput(db, name: str) -> None:
    """One item, async."""
    await db.execute("insert into items (name) values (%s)")


class _Conn:
    def __init__(self, log: List[str]) -> None:
        self.log = log

    def execute(self, sql: str, params: object = None) -> "_Conn":
        self.log.append(sql)
        return self

    @contextmanager
    def transaction(self):
        self.log.append("BEGIN")
        try:
            yield
        except BaseException:
            self.log.append("ROLLBACK")
            raise
        self.log.append("COMMIT")


class _Pool:
    def __init__(self, log: List[str]) -> None:
        self.log, self.closed = log, True

    def open(self) -> None:
        self.log.append("open")
        self.closed = False

    @contextmanager
    def connection(self, timeout: float = None):
        yield _Conn(self.log)


class _AConn(_Conn):
    async def execute(self, sql: str, params: object = None) -> "_AConn":
        self.log.append(sql)
        return self

    @asynccontextmanager
    async def transaction(self):
        self.log.append("BEGIN")
        try:
            yield
        except BaseException:
            self.log.append("ROLLBACK")
            raise
        self.log.append("COMMIT")


class _Direct:
    """A connection made straight to the database (``postgres._connect``): it only closes."""

    def __init__(self, log: List[str]) -> None:
        self.log = log

    def close(self) -> None:
        self.log.append("closed")


class _ADirect(_Direct):
    async def close(self) -> None:
        self.log.append("closed")


class _APool(_Pool):
    async def open(self) -> None:
        self.log.append("aopen")
        self.closed = False

    @asynccontextmanager
    async def connection(self, timeout: float = None):
        yield _AConn(self.log)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """A hub with ``store:t9p`` on postgres, and the pools the backend takes, faked."""
    log: List[str] = []
    sync, loops = _Pool(log), {}

    def get_pool(dsn, *, loop=None, **_):
        assert dsn == "postgresql://fake/db" and loop is asyncio.get_running_loop()
        return loops.setdefault(loop, _APool(log))

    def connect(dsn, connect_timeout):
        log.append("connect")
        return _Direct(log)

    async def aconnect(dsn, connect_timeout):
        log.append("aconnect")
        return _ADirect(log)

    monkeypatch.setattr("operonx.providers.stores.postgres.get_sync_pool", lambda dsn: sync)
    monkeypatch.setattr("operonx.providers.stores.postgres.get_pool", get_pool)
    monkeypatch.setattr("operonx.providers.stores.postgres._connect", connect)
    monkeypatch.setattr("operonx.providers.stores.postgres._aconnect", aconnect)
    monkeypatch.setenv("T9P_DSN", "postgresql://fake/db")
    (tmp_path / "resources.yaml").write_text(
        "store:t9p:\n  api_type: postgres\n  dsn: ${T9P_DSN}\n", encoding="utf-8"
    )
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(tmp_path / "resources.yaml"))
    try:
        yield log
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


def test_the_factory_builds_postgres_and_clickhouse_is_no_store():
    assert isinstance(create_store(StoreConfig(api_type="postgres", dsn="x")), PostgresStore)
    with pytest.raises(ValueError, match="dsn"):
        create_store(StoreConfig(api_type="postgres"))
    with pytest.raises(ValueError):
        StoreConfig(api_type="clickhouse")  # a trace sink, not a store


def test_a_read_runs_read_only_a_write_commits_and_a_raise_rolls_back(fake):
    assert names() == ["n"]
    schema = PG.schema
    assert fake == ["connect", "closed", "open",  # the pool's first connection, made directly
                    "BEGIN", schema, "COMMIT",  # the schema, once, at the first open
                    "BEGIN", "SET TRANSACTION READ ONLY", "select name from items", "COMMIT"]  # fmt: skip
    fake.clear()
    put(name="x")
    assert fake == ["BEGIN", "insert into items (name) values (%s)", "COMMIT"]
    fake.clear()
    with pytest.raises(RuntimeError):
        put(name="x", fail=True)
    assert fake == ["BEGIN", "insert into items (name) values (%s)", "ROLLBACK"]


async def test_an_async_operation_takes_the_loops_pool(fake):
    assert await anames() == ["a"]
    assert fake[-5:] == ["aopen", "BEGIN", "SET TRANSACTION READ ONLY",
                         "select name from items", "COMMIT"]  # fmt: skip
    assert fake.count(PG.schema) == 1  # the schema ran on the sync pool, in a thread
    fake.clear()
    await aput(name="y")
    assert fake == ["BEGIN", "insert into items (name) values (%s)", "COMMIT"]


async def test_in_a_graph_a_plain_node_and_an_async_node_each_take_their_handle(fake):
    @graph
    def g(name: str):
        p = put(name=name)
        a = anames()
        START >> p >> a >> END

    out = await ExecOp(g, params={"name": None}, errors="raise").invoke({"name": "z"})
    assert out["value"] == ["a"]
    assert fake.count("insert into items (name) values (%s)") == 1
    assert fake.count("SET TRANSACTION READ ONLY") == 1


@pytest.mark.parametrize(
    "dsn, where",
    [
        ("postgresql://qc:s3cret@db.lan:6543/corpus", "db.lan:6543/corpus"),
        (
            "postgres://qc:s3cret@db.lan/corpus?sslmode=require&connect_timeout=5",
            "db.lan:5432/corpus",
        ),
        (
            "postgresql:///corpus?host=db.lan&port=6543&user=qc&password=s3cret",
            "db.lan:6543/corpus",
        ),
        ("host=db.lan port=6543 dbname=corpus user=qc password=s3cret", "db.lan:6543/corpus"),
        ("host='db.lan' dbname = corpus password='s3 cret'", "db.lan:5432/corpus"),
        ("postgresql://qc:s3cret@h1:5433,h2:5434/corpus", "h1:5433,h2:5434/corpus"),
        ("postgresql://qc:s3cret@[::1]:5432/corpus", "[::1]:5432/corpus"),
        ("postgresql://qc:s3cret@db.lan", "db.lan:5432"),
        ("dbname=corpus", "localhost:5432/corpus"),
    ],
)
def test_where_a_postgres_store_is_names_no_user_and_no_password(dsn, where):
    assert PostgresStore(StoreConfig(api_type="postgres", dsn=dsn)).where == where


def test_a_dsn_that_does_not_parse_is_not_shown():
    with pytest.raises(ValueError, match="does not parse") as e:
        PostgresStore(StoreConfig(api_type="postgres", dsn="host=x password='s3cret")).where
    assert "s3cret" not in str(e.value)


def test_the_store_hands_out_where_its_backend_is_and_connects_to_nothing(fake):
    assert PG.where == "fake:5432/db"
    assert fake == []  # no pool opened, no schema run
    with pytest.raises(TypeError, match="names no resource"):
        Store("t9p_bare", "Nowhere.").where


def _refused(log: List[str]):
    import psycopg

    def connect(dsn, connect_timeout):
        log.append(f"connect {connect_timeout}")
        raise psycopg.OperationalError('connection to server at "10.0.0.9", port 5432 failed: '
                                       "Connection refused")  # fmt: skip

    async def aconnect(dsn, connect_timeout):
        connect(dsn, connect_timeout)

    return connect, aconnect


def test_a_host_that_refuses_fails_as_transport_at_once_and_the_pool_stays_shut(fake, monkeypatch):
    """The pool would retry a refused host in the background until its whole timeout (30 s
    here) passed; its first connection is made directly, so the refusal is the answer."""
    connect, _ = _refused(fake)
    monkeypatch.setattr("operonx.providers.stores.postgres._connect", connect)
    with pytest.raises(Exception) as e:
        names()
    assert failure_type(e.value) == "transport"
    assert fake == ["connect 30"]  # libpq's connect_timeout: the resource's timeout
    with pytest.raises(Exception):
        names()
    assert fake == ["connect 30", "connect 30"]  # the pool never opened: tried again, directly


async def test_an_async_operation_on_a_refusing_host_fails_at_once_too(fake, monkeypatch):
    _, aconnect = _refused(fake)
    monkeypatch.setattr("operonx.providers.stores.postgres._aconnect", aconnect)
    ResourceHub.instance().register(
        StoreConfig(api_type="postgres", dsn="postgresql://fake/db", timeout=0.5),
        "store:t9p",
        persist=False,
    )
    with pytest.raises(Exception) as e:
        await aput(name="x")
    assert failure_type(e.value) == "transport"
    assert "aopen" not in fake and "connect 2" in fake  # libpq waits 2 s at least


def test_each_failure_type_a_postgres_store_gives():
    import psycopg
    import psycopg_pool
    from psycopg import errors

    assert failure_type(errors.UndefinedTable("no items")) == "not_found"
    assert failure_type(errors.UniqueViolation("taken")) == "conflict"
    assert failure_type(errors.SerializationFailure("lost")) == "conflict"
    assert failure_type(errors.LockNotAvailable("lock_timeout")) == "timeout"
    assert failure_type(errors.QueryCanceled("statement_timeout")) == "timeout"
    assert failure_type(errors.InsufficientPrivilege("no")) == "denied"
    assert failure_type(errors.ReadOnlySqlTransaction("a read")) == "denied"
    assert failure_type(psycopg.OperationalError("connection refused")) == "transport"
    assert failure_type(psycopg_pool.PoolTimeout("no connection in 30s")) == "transport"


# ─── live: a real database, only with PG_DSN ────────────────────────────


@pytest.mark.integration
@pytest.mark.skipif(not os.environ.get("PG_DSN"), reason="needs PG_DSN, a database to write to")
async def test_live_a_store_on_postgres(tmp_path):
    import psycopg

    from operonx.providers.vector_stores._pg import close_pools

    table = f"t9p_{uuid.uuid4().hex[:10]}"
    live = Store("t9p_live", "A table of the live test.", resource="store:t9p_live",
                 tables=[table], schema=f"create table if not exists {table} (name text unique);")  # fmt: skip

    @live.writes
    def keep(db, name: str) -> None:
        db.execute(f"insert into {table} (name) values (%s)", (name,))

    @live.reads
    async def kept(db) -> List[str]:
        cur = await db.execute(f"select name from {table} order by name")
        return [r[0] for r in await cur.fetchall()]

    (tmp_path / "resources.yaml").write_text(
        "store:t9p_live:\n  api_type: postgres\n  dsn: ${PG_DSN}\n", encoding="utf-8"
    )
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(tmp_path / "resources.yaml"))
    try:
        assert await kept() == []  # the schema made the table
        await asyncio.to_thread(keep, name="b")
        await asyncio.to_thread(keep, name="a")
        assert await kept() == ["a", "b"]
        with pytest.raises(errors_unique()):
            await asyncio.to_thread(keep, name="a")
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1
        await close_pools()
        with psycopg.connect(os.environ["PG_DSN"], autocommit=True) as conn:
            conn.execute(f"drop table if exists {table}")


def errors_unique() -> type:
    from psycopg import errors

    return errors.UniqueViolation
