"""The redis backend of a ``store:`` resource (``docs/V2_SYSTEM_PLAN.md`` §12.1 point 1).

The unit tests run on a fake client: what reaches redis is the commands an operation sends
on the handle the library gives it. redis-py's own clients are built (never connected) to
check how they are configured. One live test runs on a real redis when ``REDIS_DSN`` is set,
and is skipped otherwise.
"""

from __future__ import annotations

import asyncio
import os
import textwrap
import uuid
from typing import Any, List, Optional

import pytest

from operonx import END, START, ExecOp, Store, graph
from operonx.core.policy import failure_type
from operonx.core.registry import ResourceHub
from operonx.providers.stores import StoreConfig, create_store
from operonx.providers.stores import redis as backend
from operonx.providers.stores.redis import RedisStore, close_clients

pytestmark = pytest.mark.unit

CALLS = Store("t12_calls", "Call logs on a fake redis.", resource="store:t12r",
              tables=["callbot:call:*"])  # fmt: skip


@CALLS.writes(idempotent=True)
def keep(db, call_id: str, doc: str, ttl: int = 60) -> bool:
    """One call's log, and its day's index."""
    pipe = db.pipeline()
    pipe.set(f"callbot:call:{call_id}", doc, ex=ttl)
    pipe.sadd("callbot:calls:day:20261216", call_id)
    pipe.expire("callbot:calls:day:20261216", ttl)
    return bool(pipe.execute()[0])


@CALLS.reads
def logs(db, call_ids: List[str]) -> List[Optional[str]]:
    """The logs of some calls, in their order."""
    return db.mget([f"callbot:call:{c}" for c in call_ids])


@CALLS.reads
async def alogs(db, call_ids: List[str]) -> List[Optional[str]]:
    """``logs``, async."""
    return await db.mget([f"callbot:call:{c}" for c in call_ids])


@CALLS.writes
async def akeep(db, call_id: str, doc: str) -> bool:
    """``keep``, async, not idempotent: SET NX."""
    return bool(await db.set(f"callbot:call:{call_id}", doc, nx=True))


class _Fake:
    """A redis client: a dict, and every command in order."""

    def __init__(self, log: List[Any], data: dict) -> None:
        self.log, self.data, self.closed = log, data, False

    def set(self, key, value, ex=None, nx=False):
        self.log.append(("set", key, ex, nx))
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True

    def sadd(self, key, *members):
        self.log.append(("sadd", key))
        return len(members)

    def expire(self, key, seconds):
        self.log.append(("expire", key, seconds))
        return True

    def mget(self, keys):
        self.log.append(("mget", tuple(keys)))
        return [self.data.get(k) for k in keys]

    def pipeline(self):
        fake = self

        class _Pipe:
            def __init__(self):
                self.calls = []

            def __getattr__(self, name):
                return lambda *a, **k: self.calls.append((name, a, k))

            def execute(self):
                return [getattr(fake, n)(*a, **k) for n, a, k in self.calls]

        return _Pipe()

    def close(self):
        self.closed = True


class _AFake(_Fake):
    async def set(self, key, value, ex=None, nx=False):  # type: ignore[override]
        return _Fake.set(self, key, value, ex, nx)

    async def mget(self, keys):  # type: ignore[override]
        return _Fake.mget(self, keys)

    async def aclose(self):
        self.closed = True


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """A hub with ``store:t12r`` on redis, its clients fake: (the commands, the clients made)."""
    log: List[Any] = []
    made: List[_Fake] = []
    data: dict = {}

    def client(self, aio):
        made.append((_AFake if aio else _Fake)(log, data))
        return made[-1]

    monkeypatch.setattr(RedisStore, "_client", client)
    monkeypatch.setattr(backend, "_SYNC", {})
    monkeypatch.setenv("T12_REDIS_DSN", "redis://:s3cret@10.0.0.1:6379,10.0.0.2:6380")
    (tmp_path / "resources.yaml").write_text(
        "store:t12r:\n  api_type: redis\n  dsn: ${T12_REDIS_DSN}\n  cluster: true\n  timeout: 1\n",
        encoding="utf-8",
    )
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(tmp_path / "resources.yaml"))
    try:
        yield log, made
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


# ─── the config and the DSN ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "dsn, cluster, where",
    [
        ("redis://:s3cret@10.0.0.1:6379,10.0.0.2:6380", True, "10.0.0.1:6379,10.0.0.2:6380/0"),
        ("10.0.0.1:7000,10.0.0.2", True, "10.0.0.1:7000,10.0.0.2:6379/0"),  # the bot's form
        ("rediss://app:s3cret@cache.lan:6380/2", False, "cache.lan:6380/2"),
        ("redis://cache.lan", False, "cache.lan:6379/0"),
        ("redis://:p%40ss@[::1]:6379/1", False, "[::1]:6379/1"),
    ],
)
def test_where_a_redis_store_is_names_no_user_and_no_password(dsn, cluster, where):
    store = create_store(StoreConfig(api_type="redis", dsn=dsn, cluster=cluster))
    assert isinstance(store, RedisStore) and store.where == where


@pytest.mark.parametrize(
    "dsn, cluster, says",
    [
        ("redis://:s3cret@h1:1,h2:2", False, "several hosts: that is a cluster"),
        ("redis://:s3cret@h1:1/3", True, "one database"),
        ("redis://:s3cret@h1:1/0?ssl_cert_reqs=none", False, "no query"),
        ("unix:///tmp/s3cret.sock", False, "redis:// or rediss://"),
        ("redis://:s3cret@h1:port", False, "host:port"),
        ("", False, "needs dsn"),
    ],
)
def test_a_dsn_the_backend_cannot_read_is_refused_without_being_shown(dsn, cluster, says):
    with pytest.raises(ValueError, match=says) as e:
        RedisStore(StoreConfig(api_type="redis", dsn=dsn, cluster=cluster))
    assert "s3cret" not in str(e.value)


def test_the_clients_are_redis_pys_with_its_retries_off_and_the_stores_timeout():
    """Built, never connected: an asyncio cluster client connects at its first command."""
    from redis.asyncio import Redis
    from redis.asyncio.cluster import RedisCluster

    config = StoreConfig(api_type="redis", dsn="redis://:s3cret@h1:7000,h2:7001", cluster=True,
                         timeout=1.5)  # fmt: skip
    client = RedisStore(config)._client(aio=True)
    assert isinstance(client, RedisCluster)
    assert sorted(n.name for n in client.nodes_manager.startup_nodes.values()) == [
        "h1:7000",
        "h2:7001",
    ]
    assert client.retry.get_retries() == 0  # operonx's policy retries, not the client
    kwargs = client.connection_kwargs
    assert (kwargs["password"], kwargs["decode_responses"]) == ("s3cret", True)
    assert kwargs["socket_timeout"] == kwargs["socket_connect_timeout"] == 1.5
    one = RedisStore(StoreConfig(api_type="redis", dsn="redis://h:6379/2", timeout=0.5))
    client = one._client(aio=True)
    assert isinstance(client, Redis) and client.get_retry().get_retries() == 0
    kwargs = client.connection_pool.connection_kwargs
    assert (kwargs["host"], kwargs["port"], kwargs["db"]) == ("h", 6379, 2)


def test_schema_is_refused_at_the_first_handle(fake, monkeypatch):
    Store("t12_with_schema", "Tables on redis.", resource="store:t12r",
          schema="create table if not exists x (a);")  # fmt: skip
    try:
        with pytest.raises(TypeError, match="takes no schema="):
            logs(call_ids=["a"])
    finally:
        from operonx.stores import _DECLARED

        _DECLARED["store"].pop("t12_with_schema", None)


# ─── the handles ────────────────────────────────────────────────────────


def test_a_plain_operation_runs_on_the_processes_one_client_with_no_transaction(fake):
    log, made = fake
    assert keep(call_id="c1", doc='{"a": 1}') is True
    assert logs(call_ids=["c1", "c2"]) == ['{"a": 1}', None]
    assert len(made) == 1  # one client for the process, not one per call
    assert log == [
        ("set", "callbot:call:c1", 60, False),
        ("sadd", "callbot:calls:day:20261216"),
        ("expire", "callbot:calls:day:20261216", 60),
        ("mget", ("callbot:call:c1", "callbot:call:c2")),
    ]  # no BEGIN, no MULTI: the commands as the operation sent them


def test_an_async_operation_takes_its_loops_client_closed_when_the_loop_ends(fake):
    log, made = fake

    async def twice():
        await akeep(call_id="c1", doc="x")
        return await alogs(call_ids=["c1"])

    assert asyncio.run(twice()) == ["x"]
    assert len(made) == 1 and made[0].closed  # one client for the loop, closed at its end
    assert asyncio.run(alogs(call_ids=["c1"])) == ["x"]
    assert len(made) == 2 and made[1].closed  # a new loop, a new client
    assert not backend._LOOPS  # nothing kept of a loop that ended


async def test_close_clients_closes_the_running_loops_and_the_sync_ones(fake):
    log, made = fake
    await alogs(call_ids=["c1"])
    await asyncio.to_thread(logs, call_ids=["c1"])
    assert [c.closed for c in made] == [False, False]
    await close_clients()
    assert [c.closed for c in made] == [True, True]


async def test_in_a_graph_a_redis_node_runs_on_the_loops_client(fake):
    log, made = fake

    @graph
    def g(call_ids: list):
        r = alogs(call_ids=call_ids)
        START >> r >> END

    out = await ExecOp(g, params={"call_ids": None}, errors="raise").invoke({"call_ids": ["z"]})
    assert out["value"] == [None] and log == [("mget", ("callbot:call:z",))]


def test_the_store_hands_out_where_it_is_and_connects_to_nothing(fake):
    log, made = fake
    assert CALLS.where == "10.0.0.1:6379,10.0.0.2:6380/0"
    assert made == [] and log == []


# ─── failures ───────────────────────────────────────────────────────────


def test_each_failure_type_a_redis_store_gives():
    from redis import exceptions as e

    assert (
        failure_type(e.ConnectionError("Error 111 connecting to h:6379. Refused.")) == "transport"
    )
    assert failure_type(e.TimeoutError("Timeout reading from h:6379")) == "timeout"
    assert failure_type(e.AuthenticationError("invalid password")) == "denied"
    assert failure_type(e.NoPermissionError("NOPERM this user has no permissions")) == "denied"
    assert failure_type(e.ClusterDownError("CLUSTERDOWN The cluster is down")) == "transport"
    assert failure_type(e.TryAgainError("TRYAGAIN")) == "transport"
    assert (
        failure_type(e.ReadOnlyError("READONLY You can't write against a read only replica"))
        == "transport"
    )
    try:  # how a cluster with no reachable seed says it
        try:
            raise e.ConnectionError("Error 111 connecting to h:7000")
        except e.ConnectionError as cause:
            raise e.RedisClusterException("Redis Cluster cannot be connected.") from cause
    except e.RedisClusterException as err:
        assert failure_type(err) == "transport"
    assert failure_type(e.ResponseError("WRONGTYPE")) == "internal"


def test_a_host_that_refuses_fails_at_once_and_the_client_does_not_retry(fake, monkeypatch):
    """The client's retries are off: a refused connect is the operation's failure, typed
    ``transport``, and a write that is not idempotent is sent once."""
    from redis import exceptions as e

    log, made = fake
    sent = []

    def refused(self, key, value, ex=None, nx=False):
        sent.append(key)
        raise e.ConnectionError("Error 10061 connecting to 10.0.0.1:6379. Refused.")

    monkeypatch.setattr(_AFake, "set", refused)
    with pytest.raises(e.ConnectionError) as err:
        asyncio.run(akeep(call_id="c9", doc="x"))
    assert failure_type(err.value) == "transport" and sent == ["callbot:call:c9"]


# ─── a live redis, when there is one ────────────────────────────────────


@pytest.mark.skipif(not os.environ.get("REDIS_DSN"), reason="no REDIS_DSN: no live redis")
def test_live_a_write_and_a_read_on_a_real_redis(tmp_path):  # pragma: no cover - needs a redis
    cluster = os.environ.get("REDIS_CLUSTER", "") in ("1", "true")
    (tmp_path / "resources.yaml").write_text(
        textwrap.dedent(f"""
            store:t12r:
              api_type: redis
              dsn: ${{REDIS_DSN}}
              cluster: {str(cluster).lower()}
              timeout: 2
        """),
        encoding="utf-8",
    )
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(tmp_path / "resources.yaml"))
    try:
        call_id = f"operonx-test-{uuid.uuid4().hex}"
        assert keep(call_id=call_id, doc="live", ttl=30) is True
        assert logs(call_ids=[call_id]) == ["live"]
        assert asyncio.run(alogs(call_ids=[call_id])) == ["live"]
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1
