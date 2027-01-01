"""Rows a store could not take, kept on disk until it can.

A store that refuses writes for a day must cost a delay, not the runs of
that day. :class:`Unsent` is a directory of files, one per batch that was
given up:

* :meth:`~Unsent.keep` writes a batch's rows, blobs included, to a file of
  its own (written aside, synced, then renamed: a reader never sees half);
* :meth:`~Unsent.step` sends the oldest files again, about one insert's
  worth, and deletes a file only after the store has taken all of it. The
  store's writer thread calls it between new batches, whenever
  :attr:`~Unsent.due` has passed. It waits longer after each failure.

The files outlive the process: the next one that records to the same store
from the same directory sends them, and of a file a killed process was
still writing, every complete run. Processes sharing a directory take
turns through a lock file, and a file being written is locked. Sending a
file twice is harmless, the store collapses equal keys.

Rows the store refuses for their content (*is_refusal*) go to a
``.refused`` file of their own and are not tried again: rename it to
``.jsonl.gz`` to send it once more. A damaged file is renamed ``.bad``
once what can be read of it is safe. Nothing kept is ever deleted unsent,
so at :attr:`~Unsent.max_bytes` it is the new batch that is refused.

Files hold what the runs hold: only their owner can read them, and no log
line quotes them.
"""

from __future__ import annotations

import base64
import errno
import gzip
import itertools
import json
import os
import re
import threading
import time
import zlib
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from operonx.core.loggings import LOGGER
from operonx.telemetry.writer import describe_error

__all__ = ["Rows", "Unsent"]

#: One insert: ``(table, columns, rows)``.
Rows = Tuple[str, Sequence[str], List[List[Any]]]

_SUFFIX = ".jsonl.gz"
#: The order that lists a run only once its blobs and executions are there.
_ORDER = {"media": 0, "nodes": 1, "op_rollups": 2, "runs": 3}
#: A ``.tmp`` untouched this long, and not locked, has lost its process.
_ORPHAN_S = 60.0
#: Inserts one group may cost while its refused rows are looked for.
_SIFT_TRIES = 200
#: Refusals of a file sent alone, while other rows went in, before it is
#: put aside whole.
_STRIKES = 10

#: What this machine cannot do at the moment: no room, too many open files,
#: no right to a file. It says nothing against the file.
_NOT_NOW = (OSError, MemoryError)

#: Files this process holds a lock on. A forked child closes its copies: a
#: lock lives as long as any copy does.
_HELD: Set[int] = set()


def _after_fork() -> None:
    for fd in _HELD:
        try:
            os.close(fd)
        except OSError:
            pass
    _HELD.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


def _lock(fd: int, at: int = 0) -> bool:
    """Take the lock on *fd* without waiting; ``False`` when another has
    it. A file system without locks counts as taken: sending a file twice
    is harmless, never sending it is not."""
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, at, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return False
    _HELD.add(fd)
    return True


def _unlock(fd: int, at: int = 0) -> None:
    """Let go at once, whatever copies of *fd* a child still has."""
    if fd not in _HELD:
        return
    _HELD.discard(fd)
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, at, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


#: Bytes packed in one go (unpacked: 16 times that).
_PIECE = 64 << 10

#: Where a file being written is locked: past any data, as Windows keeps
#: others from the locked bytes themselves.
_FAR = 1 << 40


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


class Stopped(Exception):
    """What ``send`` raises when :meth:`Unsent.close` came between its
    pieces: the file stays, and this is no failure of it."""


class _Unsure(Exception):
    """The refused rows of a group could not be told apart: *table*
    refused all of them, or too many to sift."""

    def __init__(self, table: str):
        super().__init__(table)
        self.table = table


class Unsent:
    """See the module docstring. *send* inserts one group of :data:`Rows`
    and raises when the store refuses. *is_refusal* says of such an error
    whether the rows themselves are at fault (``True``), the store is
    (``False``), or nobody knows (``None``)."""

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
        is_refusal: Callable[[BaseException], Optional[bool]] = lambda exc: None,
    ):
        self.root = Path(root)
        self.send = send
        self.name = name
        self.max_bytes = int(max_bytes)
        self.group_rows = int(group_rows)
        self.group_bytes = int(group_bytes)
        self.wait = (float(wait[0]), float(wait[1]))
        self.is_refusal = is_refusal
        self.stats: Dict[str, int] = {"kept": 0, "sent": 0}
        #: Sends that failed, and rows put aside for good.
        self.failed = 0
        self.set_aside = 0
        #: When :meth:`step` wants to run next, on the monotonic clock.
        self.due = 0.0
        self._pause: Optional[float] = None  # after a failure; None: wait[0]
        self._more = True  # something may wait: files from before, at the start
        self._ids = itertools.count()
        self._stop = threading.Event()
        self._accepted = 0  # batches the store took, from here or directly
        self._fails: Dict[str, int] = {}  # file: failures that were its own
        self._strikes: Dict[str, int] = {}
        self._failed_at: Dict[str, int] = {}  # file: _accepted at its last failure
        self._took: Dict[str, int] = {}  # table: _accepted when it last took rows
        self._said: Set[str] = set()
        self._aside_said: Optional[float] = None
        self._unwell = False  # the store takes new rows, and fails on its side on kept ones

    # -- files -----------------------------------------------------------------

    def _scan(self) -> List[Tuple[str, int]]:
        """Every file's name and size, whatever became of it."""
        try:
            with os.scandir(self.root) as it:
                return [(e.name, e.stat().st_size) for e in it if e.name != ".lock"]
        except OSError:
            return []

    def files(self) -> List[Path]:
        """What waits, oldest first."""
        return sorted(self.root / n for n, _ in self._scan() if n.endswith(_SUFFIX))

    @property
    def waiting(self) -> Tuple[int, int, Optional[float]]:
        """``(runs, bytes, since)`` of what waits; *since* is when the
        oldest of it was kept, ``None`` with nothing there."""
        found = [(n, size) for n, size in self._scan() if n.endswith(_SUFFIX)]
        since = [int(m.group()) / 1e9 for m in (re.match(r"\d+", n) for n, _ in found) if m]
        return sum(_runs(n) for n, _ in found), sum(s for _, s in found), min(since, default=None)

    def keep(self, blocks: Iterable[Rows], runs: Optional[int] = None) -> bool:
        """Write *blocks* (*runs* runs; ``None``: as many as the ``runs``
        rows in them) to one file. ``False``, with a warning, when the disk
        or :attr:`max_bytes` does not allow it."""
        return self.keep_runs(blocks, runs) is not None

    def keep_runs(self, blocks: Iterable[Rows], runs: Optional[int] = None) -> Optional[int]:
        """:meth:`keep`, answering how many runs the file holds, or ``None``."""
        try:
            held = sum(size for _, size in self._scan())
            if held >= self.max_bytes:
                raise OSError(f"{self.root} holds its limit of {self.max_bytes >> 20} MB")
            size, held_runs = self._write(blocks, runs)
            held += size
        except Exception as exc:  # noqa: BLE001 — a full disk must not reach the caller
            if self._first("lost"):
                LOGGER.warning(
                    "%s: could not keep %s runs on disk (%s); they are lost, and so are "
                    "later ones until there is room: counted in .stats, said once",
                    self.name, "the" if runs is None else runs, describe_error(exc),
                )  # fmt: skip
            return None
        if held * 2 >= self.max_bytes and self._first("half"):
            LOGGER.warning(
                "%s: runs waiting on disk fill half of their %d MB in %s; past the "
                "limit new ones cannot be kept",
                self.name, self.max_bytes >> 20, self.root,
            )  # fmt: skip
        self.stats["kept"] += held_runs
        self._more = True
        self._sooner()
        return held_runs

    def _first(self, what: str) -> bool:
        """Whether *what* is still to be said about this outage."""
        new = what not in self._said
        self._said.add(what)
        return new

    def _write(
        self,
        blocks: Iterable[Rows],
        runs: Optional[int] = None,
        suffix: str = _SUFFIX,
        since: Optional[str] = None,
    ) -> Tuple[int, int]:
        """One new file, whole or not at all: ``(its size, its runs)``,
        *runs* or, with ``None``, its ``runs`` rows. Its name starts with
        *since*, when its runs were first kept, or now, and ends with that
        count."""
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        now = f"{time.time_ns():020d}"
        # a file written again keeps its time and gets a name of its own: the
        # pid and the counter alone repeat, in a container or a new process
        stem = f"{since}-{now}" if since else now
        stem = f"{stem}-{os.getpid()}-{next(self._ids)}"
        counted = 0
        tmp = self.root / f"{stem}.tmp"
        fd = os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        try:
            with os.fdopen(fd, "wb") as raw:
                _lock(fd, _FAR)
                try:
                    with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=1) as f:
                        # in large pieces: every write lets go of the GIL, and a
                        # busy process gives it back 5 ms later
                        part = bytearray()
                        for table, columns, rows in blocks:
                            head = json.dumps({"table": table, "columns": list(columns)})
                            part += head.encode() + b"\n"
                            for row in rows:
                                counted += table == "runs"
                                part += json.dumps(row, default=_pack).encode() + b"\n"
                                if len(part) >= _PIECE:
                                    f.write(part)
                                    part = bytearray()
                            if table == "runs" and part:  # a kill after this leaves the run whole
                                f.write(part)
                                f.flush()
                                part = bytearray()
                        f.write(part)
                    raw.flush()
                    os.fsync(fd)
                    size = os.fstat(fd).st_size
                finally:
                    _unlock(fd, _FAR)
            runs = counted if runs is None else int(runs)
            os.replace(tmp, self.root / f"{stem}-{runs}{suffix}")
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return size, runs

    @staticmethod
    def read(path: Path) -> List[Rows]:
        """The blocks of one file."""
        blocks, error = _read(path)
        if error is not None:
            raise error
        return blocks

    def _rescue(self, name: str) -> None:
        """A ``.tmp`` whose process is gone: its complete runs to a file."""
        path = self.root / name
        try:
            if time.time() - path.stat().st_mtime < _ORPHAN_S:
                return
            fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
        except OSError:
            return
        try:
            if not _lock(fd, _FAR):
                return
            blocks, _ = _read(path)
            while blocks and not (blocks[-1][0] == "runs" and blocks[-1][2]):
                blocks.pop()
            if blocks:
                self._write(blocks, since=_since(name))
        finally:
            _unlock(fd, _FAR)
            try:
                os.close(fd)
            except OSError:
                pass
        if blocks:
            os.unlink(path)
        else:
            os.replace(path, path.with_name(f"{name}.bad"))

    # -- sending ---------------------------------------------------------------

    def _sooner(self) -> None:
        """Something waits: look at it after the pause, or before."""
        at = time.monotonic() + (self.wait[0] if self._pause is None else self._pause)
        self.due = min(self.due or at, at)

    def accepted(self, tables: Iterable[str] = ()) -> None:
        """The store took a batch, with rows of *tables* (none named: not
        known): what waits need not wait long."""
        self._accepted += 1
        for table in tables:
            self._took[table] = self._accepted
        if self._unwell:  # it fails on its side on what waits: ask it less often
            return
        self._pause = None
        if self.due and self._more:
            self._sooner()
        if self._said and not self.files():
            self._said.clear()

    def close(self) -> None:
        """Stop sending. What waits stays on disk."""
        self._stop.set()

    @property
    def closed(self) -> bool:
        """:meth:`close` was called: a ``send`` in pieces raises
        :class:`Stopped` before its next piece."""
        return self._stop.is_set()

    def step(self) -> Tuple[int, bool]:
        """Send about one insert's worth: ``(runs sent, more waits)``. Sets
        :attr:`due`, and never raises."""
        sent, clean = 0, False
        try:
            sent, clean = self.send_waiting(slow=True)
        except Exception as exc:  # noqa: BLE001 — try again later, whatever it was
            LOGGER.debug("%s: sending kept runs: %s", self.name, describe_error(exc))
        more = self._more = bool(self.files())
        now = time.monotonic()
        if not more:
            self._pause, self._unwell = None, False
            self.due = now + self.wait[1]  # another process may leave some
        elif clean or sent:
            self._pause, self._unwell = None, False
            self.due = now + self.wait[0]
        else:
            pause = self.wait[0] if self._pause is None else self._pause
            self.due = now + pause
            self._pause = min(self.wait[1], pause * 2)
        return sent, more

    def send_waiting(self, slow: bool = False) -> Tuple[int, bool]:
        """Send what waits, with *slow* only the first group of it: ``(runs
        sent, nothing failed)``. Stops at the first failure; a file that
        failed before goes after the others, alone, so one bad file never
        holds up the rest."""
        sent = 0
        if not any(n.endswith((_SUFFIX, ".tmp")) for n, _ in self._scan()):
            return 0, True
        with self._turn() as mine:
            if not mine:
                return 0, False
            for name, _ in self._scan():
                if name.endswith(".tmp"):
                    try:
                        self._rescue(name)
                    except _NOT_NOW:  # a full disk: the others go, and make room
                        pass
            names = [p.name for p in self.files()]
            for known in (self._fails, self._strikes, self._failed_at):
                for gone in set(known) - set(names):
                    del known[gone]
            todo = sorted(names, key=lambda n: (self._fails.get(n, 0), n))
            while todo:
                if self._stop.is_set():
                    return sent, False
                group, blocks = self._group(todo)
                whole, refused = False, 0
                try:
                    if blocks:
                        whole, refused = self._send(blocks)
                        self.accepted({table for table, _, _ in blocks})
                except Exception as exc:  # noqa: BLE001
                    if self._stop.is_set():
                        return sent, False  # closed: the file waits for a next start
                    self.failed += 1
                    LOGGER.debug(
                        "%s: %d kept files refused: %s", self.name, len(group), describe_error(exc)
                    )
                    if not self._blame(group, exc):
                        return sent, False
                else:
                    went = -refused  # runs the store refused are not sent
                    for n in group:
                        path = self.root / n
                        if not path.exists():
                            continue  # set aside
                        went += _runs(n)
                        if whole:  # its refused rows could not be written apart
                            os.replace(path, path.with_name(f"{n}.refused"))
                        else:
                            os.unlink(path)
                    went = max(0, went)
                    sent += went
                    self.stats["sent"] += went
                del todo[: len(group)]
                if slow:
                    break
        return sent, True

    def _send(self, blocks: List[Rows]) -> Tuple[bool, int]:
        """*blocks* to the store, without the rows it refuses for their
        content: those are safe in a file of their own afterwards.
        ``(whole, refused runs)``: *whole* when that file could not be
        written, and the caller puts the files of *blocks* aside whole (the
        rows that went in are in them too)."""
        try:
            self.send(blocks)
            return False, 0
        except Exception as exc:  # noqa: BLE001
            if self.is_refusal(exc) is not True:
                raise
            error = exc
        tries = 0
        refused: List[Rows] = []

        def sift(table: str, columns: Sequence[str], rows: List[List[Any]]) -> List[List[Any]]:
            nonlocal tries
            tries += 1
            if tries > _SIFT_TRIES or self._stop.is_set():
                raise _Unsure(table) from error
            try:
                self.send([(table, columns, rows)])
                return []
            except Exception as exc:  # noqa: BLE001
                if self.is_refusal(exc) is not True:
                    raise
            if len(rows) == 1:
                return rows
            half = len(rows) // 2
            return sift(table, columns, rows[:half]) + sift(table, columns, rows[half:])

        for table, columns, rows in blocks:
            bad = sift(table, columns, rows)
            if len(bad) == len(rows):
                # all of them, be it one: the table may refuse everything.
                # Put aside only once it takes other rows (see _blame)
                raise _Unsure(table) from error
            if bad:
                refused.append((table, columns, bad))
        count = sum(len(rows) for _, _, rows in refused)
        if not refused:
            return False, 0
        whole = False
        try:
            self._write(refused, suffix=f"{_SUFFIX}.refused")
        except OSError:
            whole = True
        self._say_aside(count, error)
        return whole, _count(refused)

    def _blame(self, group: List[str], exc: BaseException) -> bool:
        """Remember a failure against the files it may be the fault of;
        ``True`` when that put the file aside for good."""
        unsure = isinstance(exc, _Unsure)
        stores = not unsure and (isinstance(exc, OSError) or self.is_refusal(exc) is False)
        went = False
        for n in group:
            since, self._failed_at[n] = self._failed_at.get(n), self._accepted
            others_went = since is not None and self._accepted > since
            if unsure:  # its table refused all its rows: did that table take others?
                others_went = since is not None and self._took.get(exc.table, -1) > since
            went = went or others_went
            if not stores or others_went:
                self._fails[n] = self._fails.get(n, 0) + 1
            # the store's side (slow, loaded, read-only) passes: such a file
            # stays in line, however long it takes
            if others_went and len(group) == 1 and not stores:
                self._strikes[n] = self._strikes.get(n, 0) + 3
        if stores and went:
            self._unwell = True
            if self._first("unwell"):
                LOGGER.warning(
                    "%s: the store takes new runs but fails on its side on kept ones (%s); "
                    "%d runs wait on disk in %s and are tried again, less often (said once)",
                    self.name, describe_error(exc), self.waiting[0], self.root,
                )  # fmt: skip
        if self._strikes.get(group[0], 0) < 3 * _STRIKES or len(group) != 1:
            return False
        path = self.root / group[0]
        rows = sum(len(block) for _, _, block in _read(path)[0])
        os.replace(path, path.with_name(f"{path.name}.refused"))
        self._say_aside(rows, exc.__cause__ if isinstance(exc, _Unsure) else exc)
        return True

    def _say_aside(self, rows: int, exc: BaseException) -> None:
        self.set_aside += rows
        now = time.monotonic()
        if self._aside_said is not None and now - self._aside_said < 3600:
            return
        self._aside_said = now
        LOGGER.warning(
            "%s: the store refuses %d rows for what they hold (%s); put aside in %s as "
            "*%s.refused, not tried again (%d so far, said once an hour)",
            self.name, rows, describe_error(exc), self.root, _SUFFIX, self.set_aside,
        )  # fmt: skip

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
            group.append(name)
            try:
                blocks, error = _read(path)
            except _NOT_NOW:
                self._later(name)
                raise
            if error is not None:  # a damaged disk; never deleted
                LOGGER.warning(
                    "%s: %s is damaged (%s); set aside as .bad, %d runs of it still go",
                    self.name, path, describe_error(error), _count(blocks),
                )  # fmt: skip
                if any(block for _, _, block in blocks):
                    try:
                        self._write(blocks, since=_since(name))
                    except _NOT_NOW:
                        self._later(name)
                        raise
                os.replace(path, path.with_name(f"{name}.bad"))
                continue
            for table, columns, block in blocks:
                merged.setdefault((table, tuple(columns)), []).extend(block)
                rows += len(block)
            if alone or rows >= self.group_rows:
                break
        found = [(t, c, block) for (t, c), block in merged.items() if block]
        return group, sorted(found, key=lambda b: _ORDER.get(b[0], 1))

    def _later(self, name: str) -> None:
        """This process cannot read or rewrite the file now: next time it
        goes after the others."""
        self.failed += 1
        self._fails[name] = self._fails.get(name, 0) + 1

    @contextmanager
    def _turn(self) -> Iterator[bool]:
        """One process at a time; ``False`` when another has it. The system
        lets go of the lock when its process dies."""
        fd = os.open(self.root / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        mine = _lock(fd)
        try:
            yield mine
        finally:
            if not mine or fd in _HELD:  # else a fork closed it
                _unlock(fd)
                os.close(fd)


def _lines(path: Path) -> Iterator[bytes]:
    """The complete lines of a gzip file, unpacked in large pieces; raises
    where it is damaged, after what came before."""
    unzip = zlib.decompressobj(31)
    rest = b""
    with open(path, "rb") as f:
        while not unzip.eof:
            piece = f.read(_PIECE << 4)
            if not piece:
                raise EOFError("cut short")
            *lines, rest = (rest + unzip.decompress(piece)).split(b"\n")
            yield from lines


def _read(path: Path) -> Tuple[List[Rows], Optional[Exception]]:
    """The blocks of a file up to where it is damaged, and the damage.
    Raises when it cannot be read now, which says nothing of what it holds."""
    out: List[Rows] = []
    try:
        for line in _lines(path):
            value = json.loads(line, object_hook=lambda d: d if "table" in d else _unpack(d))
            if isinstance(value, dict):
                out.append((value["table"], tuple(value["columns"]), []))
            else:
                out[-1][2].append(value)
    except _NOT_NOW:
        raise
    except Exception as exc:  # noqa: BLE001 — cut short, or not ours
        return out, exc
    return out, None


def _count(blocks: Iterable[Rows]) -> int:
    return sum(len(rows) for table, _, rows in blocks if table == "runs")


def _since(name: str) -> Optional[str]:
    """The time a file's name starts with."""
    m = re.match(r"\d+(?=-)", name)
    return m.group() if m else None


def _runs(name: str) -> int:
    """The run count a file's name carries."""
    m = re.search(r"-(\d+)\.jsonl\.gz$", name)
    return int(m.group(1)) if m else 0
