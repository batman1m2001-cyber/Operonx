"""Rows a store could not take, kept on disk until it can.

A store that refuses writes for twenty minutes must cost a delay, not the
runs of those twenty minutes. :class:`Unsent` is a directory of files, one
per batch that was given up:

* :meth:`~Unsent.keep` writes a batch's rows, blobs included, to a file of
  its own (written aside, synced, then renamed: a reader never sees half);
* :meth:`~Unsent.wake` starts a thread that sends the files again, oldest
  first, a few to one insert, and deletes a file only after its insert
  succeeded. It waits longer after each failure, and ends when the
  directory is empty.

The files outlive the process: the next one that records to the same store
from the same directory sends them. Processes sharing a directory take
turns through a lock file. Sending a file twice is harmless, the store
collapses equal keys.

Files hold what the runs hold, so they are readable by their owner only.
"""

from __future__ import annotations

import base64
import gzip
import itertools
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Sequence, Tuple

from operonx.core.loggings import LOGGER

__all__ = ["Rows", "Unsent"]

#: One insert: ``(table, columns, rows)``.
Rows = Tuple[str, Sequence[str], List[List[Any]]]

_SUFFIX = ".jsonl.gz"


def _pack(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"$b": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, datetime):
        return {"$t": value.isoformat()}
    raise TypeError(f"a row holds a {type(value).__name__}")


def _unpack(d: Dict[str, Any]) -> Any:
    if "$b" in d:
        return base64.b64decode(d["$b"])
    return datetime.fromisoformat(d["$t"])


class Unsent:
    """See the module docstring. *send* inserts one group of
    :data:`Rows` and raises when the store refuses."""

    def __init__(
        self,
        root: Any,
        send: Callable[[List[Rows]], None],
        *,
        name: str = "store",
        max_bytes: int = 4 << 30,
        group_rows: int = 10000,
        group_bytes: int = 32 << 20,
        wait: Tuple[float, float] = (5.0, 60.0),
    ):
        self.root = Path(root)
        self.send = send
        self.name = name
        self.max_bytes = int(max_bytes)
        self.group_rows = int(group_rows)
        self.group_bytes = int(group_bytes)
        self.wait = (float(wait[0]), float(wait[1]))
        self.stats: Dict[str, int] = {"kept": 0, "sent": 0}
        self._ids = itertools.count()
        self._lock = threading.Lock()
        self._thread: Any = None
        self._pid = os.getpid()
        self._stop = threading.Event()
        self._fails: Dict[str, int] = {}

    # -- files -----------------------------------------------------------------

    def files(self) -> List[Path]:
        """What waits, oldest first."""
        try:
            return sorted(p for p in self.root.iterdir() if p.name.endswith(_SUFFIX))
        except OSError:
            return []

    def keep(self, blocks: Sequence[Rows], runs: int = 0) -> bool:
        """Write *blocks* (*runs* runs) to one file. ``False``, with a
        warning, when the disk or :attr:`max_bytes` does not allow it."""
        tmp = None
        try:
            if sum(p.stat().st_size for p in self.files()) >= self.max_bytes:
                raise OSError(f"{self.root} holds its limit of {self.max_bytes >> 20} MB")
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            stem = f"{time.time_ns():020d}-{os.getpid()}-{next(self._ids)}-{int(runs)}"
            tmp = self.root / f"{stem}.tmp"
            fd = os.open(
                tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600
            )
            with os.fdopen(fd, "wb") as raw:
                with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=1) as f:
                    for table, columns, rows in blocks:
                        head = json.dumps({"table": table, "columns": list(columns)})
                        f.write(head.encode() + b"\n")
                        for row in rows:
                            f.write(json.dumps(row, default=_pack).encode() + b"\n")
                raw.flush()
                os.fsync(raw.fileno())
            os.replace(tmp, self.root / f"{stem}{_SUFFIX}")
        except Exception as exc:  # noqa: BLE001 — a full disk must not reach the caller
            LOGGER.warning(
                "%s: could not keep %d runs on disk (%s: %s); they are lost",
                self.name, runs, type(exc).__name__, exc,
            )  # fmt: skip
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            return False
        self.stats["kept"] += int(runs)
        return True

    @staticmethod
    def read(path: Path) -> List[Rows]:
        """The blocks of one file."""
        out: List[Rows] = []
        with gzip.open(path, "rb") as f:
            for line in f:
                value = json.loads(line, object_hook=lambda d: d if "table" in d else _unpack(d))
                if isinstance(value, dict):
                    out.append((value["table"], tuple(value["columns"]), []))
                else:
                    out[-1][2].append(value)
        return out

    # -- sending ---------------------------------------------------------------

    def wake(self) -> None:
        """Start sending, if something waits and nothing sends yet."""
        if self._stop.is_set():
            return
        if self._pid != os.getpid():  # a fork has no threads of its parent's
            self._pid, self._thread, self._lock = os.getpid(), None, threading.Lock()
        if self._thread is not None or not self.files():
            return
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name=f"operonx-unsent-{self.name}", daemon=True
                )
                self._thread.start()

    def close(self) -> None:
        """Stop sending. What waits stays on disk."""
        self._stop.set()

    def _run(self) -> None:
        pause = self.wait[0]
        sent = 0
        while not self._stop.wait(pause):
            try:
                n, clean = self.send_waiting()
            except Exception as exc:  # noqa: BLE001 — try again later, whatever it was
                LOGGER.debug("%s: sending kept runs: %s", self.name, exc)
                n, clean = 0, False
            sent += n
            if clean and not self.files():
                if sent:
                    LOGGER.warning("%s: sent %d runs that were kept on disk", self.name, sent)
                with self._lock:
                    self._thread = None
                return self.wake()  # one kept between the look and the line above
            pause = self.wait[0] if n else min(self.wait[1], pause * 2)

    def send_waiting(self) -> Tuple[int, bool]:
        """Send what waits: ``(runs sent, all went)``. Stops at the first
        refusal; a file refused before goes after the others, alone, so
        one bad file never holds up the rest."""
        sent = 0
        with self._turn() as mine:
            if not mine:
                return 0, False
            names = [p.name for p in self.files()]
            self._fails = {n: c for n, c in self._fails.items() if n in names}
            todo = sorted(names, key=lambda n: (self._fails.get(n, 0), n))
            while todo:
                if self._stop.is_set():
                    return sent, False
                group, blocks = self._group(todo)
                try:
                    self.send(blocks)
                except Exception as exc:  # noqa: BLE001
                    for n in group:
                        self._fails[n] = self._fails.get(n, 0) + 1
                    LOGGER.debug("%s: %d kept files refused: %s", self.name, len(group), exc)
                    return sent, False
                for n in group:
                    if not (self.root / n).exists():
                        continue  # set aside
                    os.unlink(self.root / n)
                    sent += _runs(n)
                    self.stats["sent"] += _runs(n)
                del todo[: len(group)]
        return sent, True

    def _group(self, names: List[str]) -> Tuple[List[str], List[Rows]]:
        """The first files of *names* that make one insert per table: many
        small inserts are what makes a store refuse."""
        merged: Dict[Tuple[str, Tuple[str, ...]], List[List[Any]]] = {}
        group: List[str] = []
        rows = size = 0
        for name in names:
            alone = self._fails.get(name, 0) > 0
            path = self.root / name
            if group and (alone or size + path.stat().st_size > self.group_bytes):
                break
            size += path.stat().st_size
            try:
                blocks = self.read(path)
            except Exception as exc:  # noqa: BLE001 — a damaged disk; never deleted
                LOGGER.warning("%s: %s cannot be read (%s); set aside", self.name, path, exc)
                os.replace(path, path.with_name(f"{name}.bad"))
                group.append(name)
                continue
            for table, columns, block in blocks:
                merged.setdefault((table, tuple(columns)), []).extend(block)
                rows += len(block)
            group.append(name)
            if alone or rows >= self.group_rows:
                break
        return group, [(t, c, block) for (t, c), block in merged.items()]

    @contextmanager
    def _turn(self) -> Iterator[bool]:
        """One process at a time; ``False`` when another has it. The system
        lets go of the lock when its process dies."""
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.root / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                yield False
                return
            yield True
        finally:
            os.close(fd)


def _runs(name: str) -> int:
    """The run count a file's name carries."""
    m = re.search(r"-(\d+)\.jsonl\.gz$", name)
    return int(m.group(1)) if m else 0
