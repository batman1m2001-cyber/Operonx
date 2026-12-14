"""The sqlite backend of a ``store:`` resource."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from operonx.providers.stores.config import StoreConfig

__all__ = ["SqliteStore"]


class SqliteStore:
    """A store kept in one SQLite file.

    Each operation gets its own connection, the handle (``sqlite3.Connection``, rows as
    ``sqlite3.Row``), and it is closed when the operation returns. A write runs in one
    database transaction: committed when the operation returns, rolled back when it raises.
    A read's connection is ``query_only``: a read that tries to write fails with type
    ``denied``. Opening a connection per operation lets an operation run in any thread.
    """

    __slots__ = ("config", "path")

    def __init__(self, config: StoreConfig):
        if not config.path:
            raise ValueError("a sqlite store needs path: in its resource (the database file)")
        self.config = config
        self.path = Path(config.path)

    @contextmanager
    def handle(self, write: bool) -> Iterator[sqlite3.Connection]:
        """The handle an operation is given: ``with store.handle(write=True) as db: ...``."""
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=self.config.timeout)
        try:
            con.row_factory = sqlite3.Row
            if not write:
                con.execute("pragma query_only = on")
            yield con
            if write:
                con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()
