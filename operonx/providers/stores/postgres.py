"""The postgres backend of a ``store:`` resource (psycopg 3)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
from typing import Any, AsyncIterator, Iterator, Sequence

from operonx.providers.stores.config import StoreConfig
from operonx.providers.vector_stores._pg import get_pool, get_sync_pool

__all__ = ["PostgresStore"]


class PostgresStore:
    """A store in a PostgreSQL database, through psycopg 3.

    The handle is a psycopg connection (``psycopg.Connection``, or
    ``psycopg.AsyncConnection`` for an ``async def`` operation), rows as tuples (a cursor
    of its own takes ``row_factory=``). pgvector needs no adapter: a vector is sent as its
    text, ``'[0.1, 0.2]'::vector``.

    - A plain operation takes its connection from one sync pool for the DSN, an ``async
      def`` one from one async pool for the DSN and the running loop
      (``operonx.providers.vector_stores._pg``, shared with pgvector and the doc store).
    - A read runs in a ``READ ONLY`` transaction: a read that writes fails with type
      ``denied``. A write runs in ``conn.transaction()``: committed when the operation
      returns, rolled back when it raises.
    - ``timeout`` is how long an operation waits for a connection; a database that does not
      answer in that time fails with type ``transport``.
    - :meth:`prepare` runs the stores' ``schema=``, each in one transaction. Nothing connects
      before the first handle: a project whose tests never open the store needs no DSN.
    - :attr:`where` is ``host:port/database``, for a message: never the user or the password.
    """

    __slots__ = ("config",)

    def __init__(self, config: StoreConfig):
        if not config.dsn:
            raise ValueError("a postgres store needs dsn: in its resource (the database's DSN)")
        self.config = config

    @property
    def where(self) -> str:
        """Where the store is, for a message: ``host:port/database`` (each host of a DSN that
        names several, by commas), never the user or the password. Read by libpq's own parser,
        so a URL with a query (``?host=...&sslmode=...``) and a ``key=value`` DSN read the same."""
        from psycopg import ProgrammingError
        from psycopg.conninfo import conninfo_to_dict

        try:
            info = conninfo_to_dict(self.config.dsn)
        except ProgrammingError:
            raise ValueError("the store's dsn does not parse as a postgres DSN") from None
        hosts = str(info.get("host") or info.get("hostaddr") or "localhost").split(",")
        ports = str(info.get("port") or "5432").split(",")
        ports += [ports[-1]] * (len(hosts) - len(ports))  # libpq: one port for every host
        at = ",".join(f"[{h}]:{p}" if ":" in h else f"{h}:{p}" for h, p in zip(hosts, ports))
        database = info.get("dbname")
        return f"{at}/{database}" if database else at

    def _sync_pool(self) -> Any:
        pool = get_sync_pool(self.config.dsn)
        if pool.closed:
            pool.open()
        return pool

    def prepare(self, schemas: Sequence[str]) -> None:
        """Run each store's ``schema=`` (DDL safe to run twice), each in one transaction.
        The library calls it once for each backend, before the first handle."""
        with self._sync_pool().connection(timeout=self.config.timeout) as conn:
            for schema in schemas:
                with conn.transaction():
                    conn.execute(schema)  # no parameters: several statements may go at once

    @contextmanager
    def handle(self, write: bool) -> Iterator[Any]:
        """The handle a plain operation is given: ``with store.handle(write=True) as db: ...``."""
        with self._sync_pool().connection(timeout=self.config.timeout) as conn:
            with conn.transaction():
                if not write:
                    conn.execute("SET TRANSACTION READ ONLY")
                yield conn

    @asynccontextmanager
    async def ahandle(self, write: bool) -> AsyncIterator[Any]:
        """The handle an ``async def`` operation is given, from the running loop's pool."""
        pool = get_pool(self.config.dsn, loop=asyncio.get_running_loop())
        if pool.closed:
            await pool.open()
        async with pool.connection(timeout=self.config.timeout) as conn:
            async with conn.transaction():
                if not write:
                    await conn.execute("SET TRANSACTION READ ONLY")
                yield conn
