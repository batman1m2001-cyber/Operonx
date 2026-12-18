"""The ``memory`` and ``sqlite`` backends of a ``queue:`` resource: one table of messages.

``memory`` is the same table in an in-memory database of this process; ``sqlite`` is a file
every process of the host may open, so a graph in a service can publish what a job run by
``operonx run`` takes.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Iterator, List, Optional

from operonx.providers.queue.config import QueueConfig

__all__ = ["SqliteMessages"]

_SCHEMA = """
create table if not exists queue_messages (
    seq     integer primary key autoincrement,
    topic   text not null,
    key     text,
    message text not null,
    at      real not null,
    taken   real,
    unique (topic, key)
);
create index if not exists queue_messages_waiting on queue_messages (topic, taken, seq);
"""

#: How often a ``consume`` with a ``wait`` looks again, in seconds.
_POLL_S = 0.05


class SqliteMessages:
    """Messages by topic, taken oldest first, each by one taker.

    ``publish`` adds one; a ``key`` makes it the only message of its topic with that key, for
    ever (a second one fails with ``sqlite3.IntegrityError``, type ``conflict``). ``take``
    marks the oldest waiting ones taken and gives them, in one ``BEGIN IMMEDIATE``
    transaction, so two processes never take the same message. A taken message is not put
    back. Messages are kept as JSON. Every call runs in a worker thread.
    """

    def __init__(self, config: QueueConfig, path: str):
        self.config = config
        self.memory = path == ":memory:"
        self.path = path
        self._lock = threading.Lock()
        self._shared: Optional[sqlite3.Connection] = None
        if self.memory:
            # one connection, used under the lock: the lock is what makes a take atomic
            self._shared = sqlite3.connect(
                ":memory:", check_same_thread=False, isolation_level=None
            )
            self._shared.executescript(_SCHEMA)
        else:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            con = self._connect()
            try:
                con.execute("pragma journal_mode=wal")
                con.executescript(_SCHEMA)
            finally:
                con.close()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=self.config.timeout, isolation_level=None)

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        if self.memory:
            with self._lock:
                yield self._shared
            return
        con = self._connect()
        try:
            con.execute("begin immediate")
            try:
                yield con
                con.execute("commit")
            except BaseException:
                con.execute("rollback")
                raise
        finally:
            con.close()

    # -- in a worker thread ----------------------------------------------

    def _publish(self, topic: str, message: Any, key: Optional[str]) -> int:
        text = json.dumps(message, ensure_ascii=False)
        with self._tx() as con:
            cur = con.execute(
                "insert into queue_messages (topic, key, message, at) values (?, ?, ?, ?)",
                (topic, None if key is None else str(key), text, time.time()),
            )
            return int(cur.lastrowid)

    def _take(self, topic: str, most: int, upto: Optional[int] = None) -> List[Any]:
        with self._tx() as con:
            rows = con.execute(
                "select seq, message from queue_messages where topic = ? and taken is null "
                "and seq <= ? order by seq limit ?",
                (topic, upto if upto is not None else 2**62, int(most)),
            ).fetchall()
            if rows:
                con.executemany(
                    "update queue_messages set taken = ? where seq = ?",
                    [(time.time(), seq) for seq, _ in rows],
                )
        return [json.loads(text) for _, text in rows]

    def _last(self, topic: str) -> int:
        with self._tx() as con:
            row = con.execute(
                "select max(seq) from queue_messages where topic = ? and taken is null", (topic,)
            ).fetchone()
        return int(row[0] or 0)

    # -- what the blocks and a job call ----------------------------------

    async def publish(self, topic: str, message: Any, key: Optional[str] = None) -> int:
        """Add ``message`` to ``topic``; its id."""
        return await asyncio.to_thread(self._publish, topic, message, key)

    async def consume(self, topic: str, most: int = 1, wait: float = 0.0) -> List[Any]:
        """Take up to ``most`` waiting messages, oldest first; with ``wait``, wait that many
        seconds at most for the first one. ``[]`` when none came."""
        until = time.monotonic() + max(0.0, float(wait or 0))
        while True:
            got = await asyncio.to_thread(self._take, topic, most)
            left = until - time.monotonic()
            if got or left <= 0:
                return got
            await asyncio.sleep(min(_POLL_S, left))

    async def drain(self, topic: str) -> AsyncIterator[Any]:
        """Each message waiting in ``topic`` when the drain starts, taken one at a time;
        what is published meanwhile waits for the next drain."""
        upto = await asyncio.to_thread(self._last, topic)
        while True:
            got = await asyncio.to_thread(self._take, topic, 1, upto)
            if not got:
                return
            yield got[0]
