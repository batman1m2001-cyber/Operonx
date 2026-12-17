"""The sqlite backend of a ``store:`` resource."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import AsyncIterator, Iterator, Sequence

from operonx.providers.stores.config import StoreConfig

__all__ = ["SqliteStore"]


def _quoted(table: str) -> str:
    """A declared table name (``t`` or ``schema.t``) as a quoted SQL identifier."""
    return ".".join('"' + part.replace('"', '""') + '"' for part in table.split("."))


class SqliteStore:
    """A store kept in one SQLite file.

    The handle is a ``sqlite3.Connection`` with rows as ``sqlite3.Row``, one for each
    outermost operation, closed when it returns: an operation can run in any thread.

    - A read opens the file ``mode=ro`` and ``query_only``: a read that tries to write fails
      with type ``denied``, and a file that is not there with type ``transport``.
    - A write makes the folder, starts ``BEGIN IMMEDIATE`` (it waits ``timeout`` seconds for
      another writer, then fails with type ``timeout``), commits when the operation returns
      and rolls back when it raises. ``executescript`` commits first (Python's ``sqlite3``),
      so a write that calls it is no longer one transaction: tables are the store's
      ``schema=``.
    - The async handle is the same connection, opened and committed in a worker thread.
    - :meth:`prepare` runs the stores' ``schema=`` on a write connection, each in one
      transaction.
    - :meth:`empty` deletes every row of the tables a ``replace=True`` write names, on its
      handle, in its transaction: another connection reads the old rows until it commits.
    - :attr:`where` is the file's path, for a message.
    """

    __slots__ = ("config", "path")

    def __init__(self, config: StoreConfig):
        if not config.path:
            raise ValueError("a sqlite store needs path: in its resource (the database file)")
        self.config = config
        self.path = Path(config.path)

    @property
    def where(self) -> str:
        """Where the store is, for a message: the file's path."""
        return str(self.path)

    def _open(self, write: bool, threads: bool = False) -> sqlite3.Connection:
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            target, uri = str(self.path), False
        else:
            target, uri = self.path.resolve().as_uri() + "?mode=ro", True
        con = sqlite3.connect(
            target,
            timeout=self.config.timeout,
            isolation_level=None,  # the transaction is begun and ended here, not by sqlite3
            uri=uri,
            check_same_thread=not threads,
        )
        try:
            con.row_factory = sqlite3.Row
            con.execute("begin immediate" if write else "pragma query_only = on")
        except BaseException:
            con.close()
            raise
        return con

    @staticmethod
    def _close(con: sqlite3.Connection, commit: bool) -> None:
        try:
            if con.in_transaction:
                if commit:
                    con.execute("commit")
                else:
                    with contextlib.suppress(sqlite3.Error):  # the operation's own error is raised
                        con.execute("rollback")
        finally:
            con.close()

    def prepare(self, schemas: Sequence[str]) -> None:
        """Run each store's ``schema=`` (DDL safe to run twice), each in one transaction.
        The library calls it once for each backend, before the first handle."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.path), timeout=self.config.timeout, isolation_level=None)
        try:
            for schema in schemas:
                try:
                    con.executescript(f"begin immediate;\n{schema}\n;\ncommit;")
                except BaseException:
                    if con.in_transaction:
                        con.execute("rollback")
                    raise
        finally:
            con.close()

    def empty(self, db: sqlite3.Connection, tables: Sequence[str]) -> None:
        """Delete every row of each of *tables* that the file has, on the write handle *db*."""
        for table in tables:
            name = table.rpartition(".")[2]
            if db.execute(
                "select 1 from sqlite_master where type = 'table' and name = ?", (name,)
            ).fetchone():
                db.execute(f"delete from {_quoted(table)}")

    async def aempty(self, db: sqlite3.Connection, tables: Sequence[str]) -> None:
        """:meth:`empty` on the async handle (the same connection)."""
        self.empty(db, tables)

    @contextmanager
    def handle(self, write: bool) -> Iterator[sqlite3.Connection]:
        """The handle a plain operation is given: ``with store.handle(write=True) as db: ...``."""
        con = self._open(write)
        try:
            yield con
        except BaseException:
            self._close(con, commit=False)
            raise
        self._close(con, commit=True)

    @asynccontextmanager
    async def ahandle(self, write: bool) -> AsyncIterator[sqlite3.Connection]:
        """The handle an ``async def`` operation is given: opened (a wait for the write lock
        included) and committed in a worker thread, so the loop never waits on the file."""
        con = await asyncio.to_thread(self._open, write, True)
        try:
            yield con
        except BaseException:
            self._close(con, commit=False)
            raise
        await asyncio.to_thread(self._close, con, True)
