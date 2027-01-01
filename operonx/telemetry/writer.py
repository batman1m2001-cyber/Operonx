"""A background writer that a slow or dead backend cannot reach through.

A trace consumer runs once per run, on the run's own path: a voice call
must not wait on a database, and must never fail because one is down.
:class:`BackgroundWriter` sits between the two:

* :meth:`~BackgroundWriter.submit` puts an item on a bounded queue and
  returns. It does no I/O, never blocks, and never raises.
* One daemon thread takes items in batches, by count (or by a ``weight``
  per item, such as rows) up to ``batch_size``, or whatever has arrived
  after ``flush_interval``, and hands each batch to the ``sink``.
* Past ``max_queue`` waiting items, the thread gives what waits to ``keep``
  until the queue is below it again; while a hung sink holds the thread,
  up to ten times ``max_queue`` wait in memory. Past that, and without a
  ``keep`` at ``max_queue`` itself, new items are **dropped and counted**
  (``stats["dropped_full"]``): a backend that is down costs bounded memory.
* A batch the sink raises on is retried ``max_retries`` times with
  backoff, then given to ``keep`` (``stats["kept"]``), which puts it
  somewhere safe and returns ``True``, or the number of items it could
  keep (those it cannot are not counted). Without a ``keep``, or when it
  returns ``False``, the
  batch is dropped and counted (``stats["dropped_failed"]``). While the
  outage lasts, each later batch gets one try.
* What was kept is written back by ``resend``, on the same thread, behind
  the new items: whenever its ``due`` has passed, one ``step()``.
* An outage is logged once: the first drop or failure logs a warning, and
  the first write that succeeds afterwards, or the ``step()`` that leaves
  nothing kept, logs what was written late and what was lost. When new
  items go in but a ``step()`` sends nothing, what still waits is no
  outage any more: that line says how much waits, and the next failure
  is told again. With ``quiet``, all of this goes to the debug log (a
  second writer to the same store, whose outage the first one tells).
  A log line names an error by its type and code; its text may quote an item.
* A ``keep`` that failed is not asked again before the next batch gives up,
  until something kept was written back or the outage is over: then a full
  queue goes to it again.

``flush()`` waits for what was submitted; ``close()`` stops the thread.
An ``atexit`` hook flushes for ``exit_timeout`` seconds so a short
script's last items are written; what the sink has not taken by then goes
to ``keep``. A forked child starts its own queue and
thread on its first submit.
"""

from __future__ import annotations

import atexit
import os
import re
import threading
import time
import weakref
from collections import deque
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from operonx.core.loggings import LOGGER

__all__ = ["BackgroundWriter"]

#: How many times ``max_queue`` may wait in memory for a ``keep``.
_HOLD = 10


def error_code(exc: BaseException) -> Optional[int]:
    """The code a server gave its error, where it gave one."""
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code
    m = re.search(r"\bcode: ?(\d+)", str(exc)[:200], re.IGNORECASE)
    return int(m.group(1)) if m else None


def describe_error(exc: BaseException) -> str:
    """*exc* for a log line: its type and code. Its text only where it
    cannot quote what was being written (the system's and import errors)."""
    name = type(exc).__name__
    if isinstance(exc, (OSError, ImportError)):
        return f"{name}: {exc}"
    code = error_code(exc)
    return name if code is None else f"{name}, code {code}"


class _State:
    """Everything one process's writer thread shares with ``submit``. A
    fork gets a fresh one; the parent's thread keeps the old one."""

    def __init__(self) -> None:
        self.pid = os.getpid()
        self.queue: deque = deque()
        self.cond = threading.Condition(threading.Lock())
        self.pending = 0  # submitted, not yet written or dropped
        self.flushing = 0
        self.thread: Optional[threading.Thread] = None
        self.stop = threading.Event()
        self.batch: Sequence[Any] = ()  # taken by the thread, not settled yet


class BackgroundWriter:
    """See the module docstring."""

    def __init__(
        self,
        sink: Callable[[List[Any]], Any],
        *,
        name: str = "writer",
        max_queue: int = 1000,
        batch_size: int = 1000,
        flush_interval: float = 1.0,
        weight: Optional[Callable[[Any], int]] = None,
        max_retries: int = 3,
        retry_backoff: Tuple[float, float] = (0.5, 30.0),
        exit_timeout: float = 5.0,
        keep: Optional[Callable[[List[Any]], Union[bool, int]]] = None,
        resend: Any = None,
        quiet: bool = False,
    ):
        if int(max_queue) < 1:
            raise ValueError(f"max_queue must be >= 1, got {max_queue}")
        if int(batch_size) < 1:
            raise ValueError(f"batch_size must be >= 1, got {batch_size}")
        self.sink = sink
        self.name = name
        self.max_queue = int(max_queue)
        self.batch_size = int(batch_size)
        self.flush_interval = max(0.0, float(flush_interval))
        self.weight = weight
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff = (float(retry_backoff[0]), float(retry_backoff[1]))
        self.exit_timeout = float(exit_timeout)
        self.keep = keep
        #: ``.due`` (on the monotonic clock) and ``.step() -> (written, more)``
        self.resend = resend
        self._say = LOGGER.debug if quiet else LOGGER.warning
        self.stats: Dict[str, int] = {
            "submitted": 0,
            "written": 0,
            "kept": 0,
            "dropped_full": 0,
            "dropped_failed": 0,
            "failed_batches": 0,
            "failed_tries": 0,
        }
        self._closed = False
        self._outage = False  # a drop or a failure since the last good write
        self._given_up = False  # a batch ran out of retries since then too
        self._can_keep = keep is not None  # the last batch given to it was taken
        self._waiting = False  # something kept is not written back yet
        self._resent = 0  # written back since the last word about it
        self._lost_mark = 0
        self._kept_mark = 0
        self._st = _State()
        ref = weakref.ref(self)
        atexit.register(lambda: (lambda w: w and w._at_exit())(ref()))

    # -- the caller's side -------------------------------------------------

    @property
    def _thread(self) -> Optional[threading.Thread]:
        return self._st.thread

    @property
    def queued(self) -> int:
        """Items waiting, not counting a batch being written."""
        return len(self._st.queue)

    def _state(self) -> _State:
        if self._st.pid != os.getpid():
            self._st = _State()
        return self._st

    def start(self) -> None:
        """Start the thread before the first item, for what an earlier
        process kept."""
        if not self._closed:
            self._start(self._state())

    def submit(self, item: Any) -> bool:
        """Queue *item*; ``False`` when it was dropped (full, or closed)."""
        try:
            st = self._state()
            if self._closed:
                return False
            with st.cond:
                bound = self.max_queue * (_HOLD if self._can_keep else 1)
                if len(st.queue) >= bound:
                    self.stats["dropped_full"] += 1
                    first, self._outage = not self._outage, True
                else:
                    st.queue.append(item)
                    st.pending += 1
                    self.stats["submitted"] += 1
                    st.cond.notify()
                    first = None
            if first is None:
                if st.thread is None:
                    self._start(st)
                return True
            if first:
                self._say(
                    "%s: queue full (%d waiting); runs are being dropped until the "
                    "backend keeps up — counted in .stats",
                    self.name,
                    bound,
                )
            return False
        except Exception:  # noqa: BLE001 — the caller's run must never see this
            return False

    def flush(self, timeout: Optional[float] = None) -> bool:
        """Wait until everything submitted so far is written or dropped.
        ``False`` if *timeout* (seconds) ran out first."""
        st = self._st
        if st.pid != os.getpid():
            return True
        with st.cond:
            if st.pending == 0:
                return True
            st.flushing += 1
            st.cond.notify_all()
            try:
                end = None if timeout is None else time.monotonic() + timeout
                while st.pending > 0:
                    left = None if end is None else end - time.monotonic()
                    if left is not None and left <= 0:
                        return False
                    st.cond.wait(left)
                return True
            finally:
                st.flushing -= 1

    def close(self, timeout: float = 5.0) -> None:
        """Write what is queued (up to *timeout*), then stop the thread;
        what is left goes to ``keep``.
        Nothing is accepted afterwards. Idempotent."""
        if self._closed:
            return
        self._closed = True
        st = self._st
        done = self.flush(timeout)
        st.stop.set()
        if not done:
            self._keep_rest(st)
        with st.cond:
            st.cond.notify_all()
        if st.thread is not None and st.thread is not threading.current_thread():
            st.thread.join(min(timeout, 1.0))

    def _at_exit(self) -> None:
        if not self._closed and self._st.pending:
            if not self.flush(self.exit_timeout):
                self._keep_rest(self._st)

    def _keep_rest(self, st: _State) -> None:
        """The process is going and the sink has not taken everything: keep
        the queue, and the batch the thread is still trying (it may land
        after all; writing it twice is ``keep``'s to allow for)."""
        if self.keep is None:
            return
        with st.cond:
            left = list(st.queue)
            st.queue.clear()
            st.pending -= len(left)
            trying = list(st.batch)
            st.cond.notify_all()
        if trying or left:
            self._give_up(trying + left)

    def _give_up(self, batch: Sequence[Any]) -> None:
        """No more tries for *batch*: keep it, or count it lost."""
        self._given_up = True
        self.stats["failed_batches"] += 1
        if not self._try_keep(batch):
            self.stats["dropped_failed"] += len(batch)

    def _try_keep(self, batch: Sequence[Any]) -> bool:
        kept, count = False, 0
        if self.keep is not None:
            try:
                got = self.keep(list(batch))
                # True: all of it; a number: as many as it could keep (an
                # item it could not turn into what it keeps is not counted)
                kept = got is not None and got is not False
                count = len(batch) if got is True else int(got or 0)
            except Exception as exc:  # noqa: BLE001 — never kills the thread
                LOGGER.warning("%s: keep failed (%s)", self.name, describe_error(exc))
                kept = False
        self._can_keep = kept
        if kept:
            self.stats["kept"] += count
            self._waiting = self.resend is not None
        return kept

    # -- the thread's side -------------------------------------------------

    def _start(self, st: _State) -> None:
        with st.cond:
            if st.thread is not None:
                return
            st.thread = threading.Thread(
                target=self._run, args=(st,), name=f"operonx-{self.name}", daemon=True
            )
        st.thread.start()

    def _weigh(self, item: Any) -> int:
        if self.weight is None:
            return 1
        try:
            return max(1, int(self.weight(item)))
        except Exception:  # noqa: BLE001
            return 1

    def _take(self, st: _State) -> Optional[List[Any]]:
        """The next batch, ``[]`` when it is time to write back instead, or
        ``None`` when stopped with nothing left."""
        with st.cond:
            while not st.queue and not st.stop.is_set():
                left = None if self.resend is None else self.resend.due - time.monotonic()
                if left is not None and left <= 0:
                    return []
                st.cond.wait(left)
            if not st.queue:
                return None
            deadline = time.monotonic() + self.flush_interval
            batch: List[Any] = []
            weight = 0
            while True:
                while st.queue and weight < self.batch_size:
                    item = st.queue.popleft()
                    batch.append(item)
                    weight += self._weigh(item)
                if weight >= self.batch_size or st.flushing or st.stop.is_set():
                    return batch
                left = deadline - time.monotonic()
                if left <= 0:
                    return batch
                st.cond.wait(left)

    def _run(self, st: _State) -> None:
        while True:
            batch = self._take(st)
            if batch is None:
                return
            if batch:
                st.batch = batch
                try:
                    if not self._spill(batch, st):
                        self._write(batch, st)
                finally:
                    with st.cond:
                        st.batch = ()
                        st.pending -= len(batch)
                        st.cond.notify_all()
            self._write_back(st)

    def _spill(self, batch: Sequence[Any], st: _State) -> bool:
        """The queue is full even without *batch*: keep it, untried."""
        if not self._can_keep or len(st.queue) < self.max_queue:
            return False
        if not self._try_keep(batch):
            return False
        first, self._outage = not self._outage, True
        if first:
            self._say(
                "%s: queue full (%d waiting); runs go to disk until the backend keeps up",
                self.name,
                self.max_queue,
            )
        return True

    def _write_back(self, st: _State) -> None:
        """One step of ``resend``, if it is due and the new items allow it."""
        if self.resend is None or st.stop.is_set() or time.monotonic() < self.resend.due:
            return
        if st.queue and (st.flushing or len(st.queue) >= self.max_queue // 2):
            return
        sent, self._waiting = self.resend.step()
        if sent:
            self._resent += sent
            self._given_up = False
            self._can_keep = self.keep is not None  # there is room again
        if not self._waiting and not self._given_up:
            self._over()
        elif not sent and not self._given_up and self._outage:
            self._over()  # new items go in; what waits is no outage any more

    def _over(self) -> None:
        """Nothing fails and nothing waits any more: say so, once."""
        kept = self.stats["kept"]
        lost = self.stats["dropped_full"] + self.stats["dropped_failed"]
        if self._outage or self._resent:
            self._say(
                "%s: recovered; %d runs kept on disk, %d written from there since, "
                "%d lost during the outage (so far %d at the bound, %d unwritable)%s",
                self.name,
                kept - self._kept_mark,
                self._resent,
                lost - self._lost_mark,
                self.stats["dropped_full"],
                self.stats["dropped_failed"],
                self._still(),
            )
        self._outage = False
        self._can_keep = self.keep is not None
        self._resent = 0
        self._lost_mark, self._kept_mark = lost, kept

    def _still(self) -> str:
        """``"; N still waiting on disk"`` while something kept is not
        written back, else ``""``."""
        if not self._waiting:
            return ""
        try:
            runs = int(self.resend.waiting[0])
        except Exception:  # noqa: BLE001 — a resend without a count
            return "; some still waiting on disk"
        return f"; {runs} still waiting on disk"

    def _write(self, batch: Sequence[Any], st: _State) -> None:
        attempt = 0
        while True:
            try:
                self.sink(list(batch))
            except Exception as exc:  # noqa: BLE001
                self.stats["failed_tries"] += 1
                if not self._outage:
                    self._outage = True
                    self._say(
                        "%s: write failed (%s); retrying, then %s — logged once until it recovers",
                        self.name,
                        describe_error(exc),
                        "dropping" if self.keep is None else "keeping for later",
                    )
                attempt += 1
                tries = 0 if self._can_keep and self._given_up else self.max_retries
                full = self._can_keep and len(st.queue) >= self.max_queue
                if attempt > tries or full or st.stop.is_set():
                    self._give_up(batch)
                    return
                lo, hi = self.retry_backoff
                st.stop.wait(min(hi, lo * (2 ** (attempt - 1))))
                continue
            self.stats["written"] += len(batch)
            self._given_up = False
            if not self._waiting:
                self._over()
            return
