"""The redis backend of a ``store:`` resource (redis-py, ``redis.asyncio``)."""

from __future__ import annotations

import asyncio
import threading
import weakref
from contextlib import asynccontextmanager, contextmanager
from typing import Any, AsyncIterator, Dict, Iterator, List, NamedTuple, Sequence, Tuple
from urllib.parse import unquote

from operonx.providers.stores.config import StoreConfig

__all__ = ["RedisStore", "close_clients"]

#: The port of a host that names none.
DEFAULT_PORT = 6379


class _Dsn(NamedTuple):
    """A redis DSN as read here: ``redis[s]://[user:password@]host:port[,host:port...][/db]``."""

    tls: bool
    username: str | None
    password: str | None
    hosts: Tuple[Tuple[str, int], ...]
    db: int


def _read_dsn(dsn: str) -> _Dsn:
    """A redis DSN, several hosts by commas (redis-py's ``from_url`` reads one). A DSN with
    no scheme (``h1:6379,h2:6379``) is ``redis://``. Refused, without the DSN in the message:
    another scheme, a query, a host with a port that is not a number."""
    scheme, sep, rest = dsn.strip().partition("://")
    if not sep:
        scheme, rest = "redis", dsn.strip()
    if scheme not in ("redis", "rediss"):
        raise ValueError(f"a redis store's dsn is redis:// or rediss://, not {scheme}://")
    netloc, _, path = rest.partition("/")
    if "?" in netloc or "?" in path:
        raise ValueError("a redis store's dsn takes no query: the client's options are the store's")
    userinfo, at, hostlist = netloc.rpartition("@")
    username = password = None
    if at:
        user, colon, secret = userinfo.partition(":")
        username = unquote(user) or None
        password = unquote(secret) if colon else None
    hosts: List[Tuple[str, int]] = []
    for item in hostlist.split(","):
        item = item.strip()
        if not item:
            continue
        if item.startswith("["):  # [::1]:6379
            host, _, tail = item[1:].partition("]")
            port = tail[1:] if tail.startswith(":") else ""
        else:
            host, _, port = item.rpartition(":") if ":" in item else (item, "", "")
        if not host or (port and not port.isdigit()):
            raise ValueError("a redis store's dsn names a host that does not read as host:port")
        hosts.append((host, int(port) if port else DEFAULT_PORT))
    if not hosts:
        raise ValueError("a redis store's dsn names no host")
    db = path.strip("/")
    if db and not db.isdigit():
        raise ValueError("a redis store's dsn ends with a database number (/0), or nothing")
    return _Dsn(scheme == "rediss", username, password, tuple(hosts), int(db or 0))


#: The sync clients, by DSN, cluster and timeout: one for the process, from any thread.
_SYNC: Dict[Tuple[str, bool, float], Any] = {}
_SYNC_LOCK = threading.Lock()


class _LoopClients(dict):
    """The async clients of one event loop, by DSN, cluster and timeout; ``closer`` closes
    them when the loop shuts its async generators down (``asyncio.run`` does)."""

    __slots__ = ("closer",)


#: The async clients of each running loop: a client belongs to the loop it connected on.
_LOOPS: "weakref.WeakKeyDictionary[Any, _LoopClients]" = weakref.WeakKeyDictionary()


async def _closing(clients: _LoopClients) -> AsyncIterator[None]:
    """Held open for the loop's life; its ``finally`` runs at ``loop.shutdown_asyncgens()``
    (the end of ``asyncio.run``, uvicorn, pytest-asyncio) and closes the loop's clients."""
    try:
        yield
    finally:
        _LOOPS.pop(asyncio.get_running_loop(), None)
        for client in list(clients.values()):
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001 — a client that will not close is left to the loop's end
                pass
        clients.clear()


async def _loop_clients() -> _LoopClients:
    """The running loop's clients; the first call on a loop starts the generator that closes
    them when the loop ends."""
    loop = asyncio.get_running_loop()
    clients = _LOOPS.get(loop)
    if clients is None:
        clients = _LOOPS[loop] = _LoopClients()
        clients.closer = _closing(clients)  # held here: the loop keeps its generators weakly
        await clients.closer.__anext__()
    return clients


async def close_clients() -> None:
    """Close the running loop's async clients and the process's sync ones: for tests and a
    clean shutdown. The loop's end closes its own without this."""
    clients = _LOOPS.get(asyncio.get_running_loop())
    if clients is not None:
        await clients.closer.aclose()
    with _SYNC_LOCK:
        sync = list(_SYNC.values())
        _SYNC.clear()
    for client in sync:
        try:
            client.close()
        except Exception:  # noqa: BLE001 — shutdown is best-effort
            pass


class RedisStore:
    """A store on redis, or a redis cluster (``cluster: true``), through redis-py.

    ::

        store:calls:
          api_type: redis
          dsn: redis://:${REDIS_PASSWORD}@10.0.0.1:6379,10.0.0.2:6379
          cluster: true
          timeout: 1.0

    - The handle is the client itself: ``redis.asyncio.Redis`` (or ``RedisCluster``) for an
      ``async def`` operation, one per DSN and running loop and closed when the loop ends;
      ``redis.Redis`` (or ``RedisCluster``) for a plain one, one per process. Replies are
      text (``decode_responses``).
    - No transaction: an operation's commands are sent one by one, or in the client's
      pipeline (a cluster's is not atomic). A read is not kept from writing. The client
      retries nothing: a failed command fails the operation, and operonx retries a read, or
      a write declared ``idempotent=True``, by the node's policy.
    - ``timeout`` is how long a connect and each command wait, then the operation fails with
      type ``transport`` (no connection) or ``timeout`` (no reply). A host that refuses
      fails at once.
    - ``schema=`` is refused: redis has no tables; the keys are the operations'.
    - :attr:`where` is ``host:port,host:port/db``, for a message: never the password.
    """

    __slots__ = ("config", "dsn", "_key")

    def __init__(self, config: StoreConfig):
        if not config.dsn:
            raise ValueError("a redis store needs dsn: in its resource (redis://host:port)")
        self.config = config
        self.dsn = _read_dsn(config.dsn)
        if config.cluster and self.dsn.db:
            raise ValueError("a redis cluster has one database: its dsn ends with /0 or nothing")
        if not config.cluster and len(self.dsn.hosts) > 1:
            raise ValueError(
                "a redis store's dsn names several hosts: that is a cluster, cluster: true"
            )
        self._key = (config.dsn, bool(config.cluster), float(config.timeout))

    @property
    def where(self) -> str:
        """Where the store is, for a message: ``host:port,host:port/db``, never the user or
        the password."""
        at = ",".join(f"[{h}]:{p}" if ":" in h else f"{h}:{p}" for h, p in self.dsn.hosts)
        return f"{at}/{self.dsn.db}"

    def _client(self, aio: bool) -> Any:
        """A new client on the DSN: redis-py's own retries off (operonx's policy decides)."""
        from redis.backoff import NoBackoff

        if aio:
            from redis.asyncio import Redis
            from redis.asyncio.cluster import ClusterNode, RedisCluster
            from redis.asyncio.retry import Retry
        else:
            from redis import Redis
            from redis.cluster import ClusterNode, RedisCluster
            from redis.retry import Retry

        timeout = self.config.timeout
        common = dict(
            username=self.dsn.username,
            password=self.dsn.password,
            ssl=self.dsn.tls,
            decode_responses=True,
            socket_timeout=timeout,
            socket_connect_timeout=timeout,
            retry=Retry(NoBackoff(), 0),
        )
        if self.config.cluster:
            nodes = [ClusterNode(h, p) for h, p in self.dsn.hosts]
            return RedisCluster(startup_nodes=nodes, **common)
        (host, port), *_ = self.dsn.hosts
        return Redis(host=host, port=port, db=self.dsn.db, **common)

    def _sync_client(self) -> Any:
        client = _SYNC.get(self._key)
        if client is None:
            with _SYNC_LOCK:
                client = _SYNC.get(self._key)
                if client is None:
                    client = _SYNC[self._key] = self._client(aio=False)
        return client

    def prepare(self, schemas: Sequence[str]) -> None:
        """Refused: a redis store has no tables to make."""
        raise TypeError(
            "a store on redis takes no schema=: redis has no tables, its keys are what the "
            "operations write; drop schema= from the Store on this resource"
        )

    @contextmanager
    def handle(self, write: bool) -> Iterator[Any]:
        """The handle a plain operation is given: the process's sync client."""
        yield self._sync_client()

    @asynccontextmanager
    async def ahandle(self, write: bool) -> AsyncIterator[Any]:
        """The handle an ``async def`` operation is given: the running loop's client."""
        clients = await _loop_clients()
        client = clients.get(self._key)
        if client is None:
            client = clients[self._key] = self._client(aio=True)
        yield client
