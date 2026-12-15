"""What a transport is, and how an op reaches the connection that minted it.

The interface, not an implementation. WebSocket and HTTP are shipped
built-ins that register through the same call any project uses for its own
transport, and they hold no privileged position: a SIP trunk, a Kafka
consumer, a serial port or an in-house RPC is two methods and a
registration, and is then a first-class part of a run — traced, bounded,
swept and ended like everything else.

The unit is a **session**, not a channel of items. That distinction is the
whole design. A channel pair describes `POST /predict`, a file, and a queue
worker perfectly well; it does not describe a phone call, where one socket
mints one long-lived run, carries items both ways for its lifetime, and
holds state — the VAD's buffers, an end-of-call event — belonging to the
connection rather than to any item on it. Design for the session and
request/response falls out as the degenerate case with one item in and one
out. The reverse does not.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, Mapping, Optional, Protocol, runtime_checkable

__all__ = [
    "Connection",
    "json_object",
    "Transport",
    "RunRequest",
    "BoundedConnection",
    "current_connection",
    "CONNECTION_KEY",
]

#: The 1.x names of the transport's "session", renamed "connection" in
#: operonx 2 (``V2_SYSTEM_PLAN.md`` §9.9): ``session`` is a kind of block now.
#: Only the names changed. Each old name still resolves, through 2.x, and
#: warns once per process; ``operonx migrate`` rewrites it.
_RENAMED = {
    "Session": "Connection",
    "BoundedSession": "BoundedConnection",
    "HttpSession": "HttpConnection",
    "WebSocketSession": "WebSocketConnection",
    "MemorySession": "MemoryConnection",
    "QueuedSession": "QueuedConnection",
    "JobSession": "JobConnection",
    "PlaySession": "PlayConnection",
    "current_session": "current_connection",
    "serve_session": "serve_connection",
    "SESSION_KEY": "CONNECTION_KEY",
}
_WARNED: set = set()


def _renamed(module: str, namespace: Mapping[str, Any], name: str) -> Any:
    """A module's ``__getattr__``: an old name for what it now holds."""
    new = _RENAMED.get(name)
    if new is None or new not in namespace:
        raise AttributeError(f"module {module!r} has no attribute {name!r}")
    if name not in _WARNED:
        _WARNED.add(name)
        import warnings

        warnings.warn(
            f"`{name}` is `{new}` in operonx 2: the transport's session is a connection",
            DeprecationWarning,
            stacklevel=3,
        )
    return namespace[new]


def __getattr__(name: str) -> Any:
    return _renamed(__name__, globals(), name)


#: Where the serve layer parks the session on the run's scratch. Reserved
#: and internal: ops reach it through :func:`current_connection`, so the
#: binding is typed and greppable instead of a string literal spread
#: through project code.
CONNECTION_KEY = "__operonx_session__"


@dataclass
class RunRequest:
    """A connection, turned into the arguments for one run.

    Returned by a project's ``on_session`` hook. Turning
    ``?call_id=&customer_info=`` into real inputs, refusing an unknown
    agent, hitting a customer store — that is project logic, and no amount
    of TOML will express it. One declared hook is the honest answer;
    frameworks that pretended config was enough grew a plugin system
    instead.

    Returning ``None`` from the hook refuses the connection.

    ``variant`` names one of the door's variants (``ServiceOp(variants=...)``) — the compiled
    graph this session runs. Required when the door declares variants,
    refused when it names one the door does not have.
    """

    inputs: Dict[str, Any] = field(default_factory=dict)
    scratch: Dict[str, Any] = field(default_factory=dict)
    trace_id: Optional[str] = None
    request_id: Optional[str] = None
    user_id: Optional[str] = None
    session_id: Optional[str] = None
    variant: Optional[str] = None


def json_object(
    text: Any, default: Optional[Dict[str, Any]] = None, on_reject=None
) -> Dict[str, Any]:
    """Parse untrusted JSON and guarantee a dict comes back.

    A connection's query string and body are written by whoever dialled
    in, and the obvious guard is the wrong one. Catching `JSONDecodeError`
    catches only malformed input — but `[1,2,3]`, `"hello"`, `42`, `true`
    and `null` all parse *cleanly* and are not objects, and each one goes
    on to raise the first time anything treats the result as a mapping.
    ``null`` is the worst of them: `json.loads` returns ``None``, which
    slips past an ``is None`` check written before the parse.

    A callbot shipped exactly that bug on all five values, and every one of
    them killed the call at accept. What matters is the *type* that comes
    back, never whether the parse threw — so this returns the default for
    anything that is not an object, and tells `on_reject` what it saw.
    """
    import json as _json

    try:
        parsed = _json.loads(text) if isinstance(text, (str, bytes, bytearray)) else text
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        return parsed
    if on_reject is not None:
        on_reject(parsed)
    return dict(default or {})


@runtime_checkable
class Connection(Protocol):
    """One connection, for as long as it lives.

    ``recv`` ending is the **only** end-of-input signal, and a transport
    never cancels the run it minted. That is not a new rule — it is what
    the callbot already relies on: `terminal_events` writes the CRM record
    *after* the caller has hung up, so a framework that killed the run on
    disconnect would silently lose the record for every completed call.
    A transport wanting cancellation cancels the run explicitly.
    """

    meta: Mapping[str, Any]

    def recv(self) -> AsyncIterator[Any]: ...

    async def send(self, item: Any) -> bool: ...

    async def close(self) -> None: ...


@runtime_checkable
class Transport(Protocol):
    """A source of sessions.

    ``sessions()`` yields for as long as the transport is up — one per
    connection, per request, or per file, depending on what it is.
    """

    def sessions(self) -> AsyncIterator[Connection]: ...

    async def close(self) -> None: ...


class BoundedConnection:
    """A `Connection` whose inbound side has a ceiling.

    The bound lives here rather than in the ingress op, because this is
    where items enter. When the buffer is full the transport stops reading
    its socket, and for TCP that is the connection's own flow control —
    correct, free, and applied before anything is allocated inside the
    graph.

    It is mandatory for stream transports rather than defaulted, because
    operonx guards concurrency and — since transient ports — retention,
    but it has never guarded *volume*. An unbounded queue behind a network
    socket is precisely how this project's Channels came to exist, and a
    ceiling nobody chose is how one gets shipped again.

    Subclasses implement :meth:`_send`. Anything that overflows is counted
    and reported, never dropped in silence.
    """

    #: Whether the peer reads what the run sends as a stream, item by item
    #: (a websocket, an HTTP caller accepting ``text/event-stream``), or
    #: waits for one reply (a JSON HTTP caller, a job's sink: one row per
    #: item). A graph that can answer either way — every event of an agent
    #: run, or only its result — reads it from :func:`current_connection`.
    stream: bool = True

    def __init__(
        self, meta: Optional[Mapping[str, Any]] = None, max_inflight: Optional[int] = None
    ):
        self.meta: Mapping[str, Any] = dict(meta or {})
        self.max_inflight = max_inflight
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=max_inflight or 0)
        self._closed = asyncio.Event()
        self.overflowed = 0
        #: Items the peer sent after the run was over, dropped (see `feed`).
        self.after_close = 0
        self._finished = False
        #: The trace id of the run this session minted, set by the serve
        #: runner as the run starts — so a transport can hand it to its
        #: peer (an HTTP reply's ``x-operonx-trace-id`` header).
        self.trace_id: Optional[str] = None

    async def feed(self, item: Any) -> None:
        """Push one inbound item, waiting when the bound is reached.

        Once the run is over (`close`) nothing reads the queue again: an
        item is dropped and counted (``after_close``) instead of waiting
        forever — a peer that kept sending after the run used to park the
        socket's reader on a full queue for good."""
        if self._finished:
            self.after_close += 1
            return
        await self._queue.put(item)

    def feed_nowait(self, item: Any) -> bool:
        """Push without waiting. ``False`` means the bound was hit.

        Counted rather than silent — a transport that drops has to be able
        to say how much.
        """
        try:
            self._queue.put_nowait(item)
            return True
        except asyncio.QueueFull:
            self.overflowed += 1
            return False

    def end_input(self) -> None:
        """No more inbound items. `recv` drains what is left, then stops."""
        self._closed.set()
        try:
            self._queue.put_nowait(_EOF)
        except asyncio.QueueFull:
            # The sentinel only exists to wake a reader parked in `get()`,
            # and nothing is parked there while the queue is full. `recv`
            # sees the closed flag once it has drained what is there. Found
            # by a stream job whose source outran its graph: the same shape
            # as a peer hanging up while its packets are still queued.
            pass

    async def recv(self) -> AsyncIterator[Any]:
        while True:
            # Ended and drained means ended, for every reader — not just
            # the one that happened to take the sentinel. `end_input`
            # queues a single EOF, so a second pass over a finished
            # session used to park on an empty queue forever: a transport
            # that offered the same session twice hung a task with no
            # diagnostic at all, which is the worst way to fail.
            if self._closed.is_set() and self._queue.empty():
                return
            item = await self._queue.get()
            if item is _EOF:
                return
            yield item

    async def send(self, item: Any) -> bool:
        """Write one item out. ``False`` means it did not reach the peer.

        A bool rather than ``None`` because a caller that paces audio has
        to report what actually landed: the callbot's `play_frame` sends
        forty-odd chunks per spoken frame and its audit line — chunks, ok,
        fail, the indices that failed — is the row you read when audio
        sounds wrong. Swallowing per-item failure here would have forced
        that op to keep talking to the socket directly, which is the one
        coupling the transport interface exists to remove.

        Failure is reported, never raised: a peer that goes away mid-reply
        is ordinary, and one lost frame must not tear down a run that still
        has a record to write.
        """
        return await self._send(item)

    async def _send(self, item: Any) -> bool:
        raise NotImplementedError

    async def run_failed(self) -> None:
        """The run this session minted ended with an error.

        Called by the serve runner after the run, before ``on_close``. A
        transport whose peer would otherwise wait in silence tells it
        here; the default does nothing, because a transport such as HTTP
        answers from its own endpoint (a ``500``). Never pass the error
        text on: it is a traceback, and it stays in the log and the trace.
        """

    async def close(self) -> None:
        """The run is over: no more input, and what is still queued will
        never be read — dropped, so a reader parked on a full queue wakes."""
        if not self._closed.is_set():
            self.end_input()
        self._finished = True
        while not self._queue.empty():
            item = self._queue.get_nowait()
            if item is not _EOF:
                self.after_close += 1


class _Eof:
    __slots__ = ()

    def __repr__(self) -> str:
        return "<eof>"


_EOF = _Eof()


def current_connection() -> Optional[Connection]:
    """The session that minted the run this op is running inside.

    Reads the run's state through the same ContextVar `SCRATCH` uses, so
    it is bound inside an op body and unbound everywhere else. Returns
    ``None`` when the graph was started directly rather than served —
    which is what makes an `ingress`-bearing graph still testable by
    calling ``engine.start()`` with ordinary inputs.
    """
    from operonx.core.ops._edges import _current_state_var

    try:
        state = _current_state_var.get()
    except LookupError:
        return None
    return state._scratch.get(CONNECTION_KEY)
