"""A project's stores and the things it reaches outside itself, declared where their code is.

A store is the project's own data under one name: a group of tables on one
resource (``docs/V2_BLOCK_CONTRACTS.md``, ``store``). It is declared once, in the
module that holds the code touching it, and each function there is one of its
operations, a read or a write::

    # src/ledger/store.py
    from operonx import Store

    LEDGER = Store("ledger", "Every transaction.", resource="store:main",
                   tables=["transactions", "accounts"])

    @LEDGER.reads
    def transactions(db, until: str | None = None) -> list[dict]: ...

    @LEDGER.writes(idempotent=True)
    def change(db, added: list[dict] = ()) -> list[int]: ...

Its first parameter is the backend's handle, given by the library; it is called
with keywords only. ``@LEDGER.writes(replace=True)`` replaces the store's content as a
whole: the store's ``tables=`` are emptied in the write's own transaction before the
function writes the new rows, so a raise anywhere leaves the old content, whole. Called in a ``@graph``, ``change(added=...)`` is a node of
kind ``store`` (:class:`operonx.providers.ops.store.StoreOp`). Called anywhere
else, it runs at once on a handle of its own (a write in one database
transaction), and an operation it calls on the same resource, of this store or
another on it, runs on that handle. A store with no ``resource=`` has no
operations: ``@X.reads`` refuses it.

The resource says where, the ``Store`` says what, the library opens
(``docs/V2_SYSTEM_PLAN.md`` §11.2). The location is only in the resources file;
the backend is looked up when a handle is first opened, and again after the hub
changed (``ResourceHub.revision``), so a test points a store elsewhere by
registering its resource again. ``schema=`` is the store's DDL, safe to run
twice (``create table if not exists``): at the first handle a backend opens, the
library runs the ``schema`` of every store declared on that resource, once, so a
read on a new file finds its tables, empty. An ``async def`` operation gets the
backend's async handle (``ahandle``), a plain one the sync handle.

Something outside the project (another company's API, a service the project
does not own) is declared the same way::

    # src/binance/source.py
    from operonx import Outside

    binance = Outside("binance", "The exchange's API: balances and trades.",
                      resource="http:binance")

``binance.call(method=..., path=...)`` makes an ``http`` block
(:class:`operonx.providers.ops.http.HttpOp`); ``@binance.calls`` marks a
function that calls it.

An op declares nothing. ``operonx extract`` follows the calls from an op's
function to the operations and marked functions it reaches (``touched_by``), and
the studio's project picture draws a thread between a flow and a store, or a
thing outside, from that.

A queue (``ORDERS = Queue("orders", "...", resource="queue:main")``) makes its
nodes with ``ORDERS.publish(message=...)`` and ``ORDERS.consume(max=...)``: a
``queue`` block (:class:`operonx.providers.ops.queue.QueueOp`); a job drains it
with ``JobOp("orders", graph=..., items=ORDERS)``.
"""

from __future__ import annotations

import asyncio
import contextlib
import dis
import functools
import inspect
import sys
import threading
import types
from contextvars import ContextVar
from pathlib import Path
from typing import (
    Any,
    AsyncIterator,
    Callable,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypeVar,
)

from operonx.core.registry.resource_hub import ResourceHub
from operonx.core.utils.auto_name import register_skip

__all__ = ["Outside", "Queue", "Store", "declared", "touched_by"]

F = TypeVar("F", bound=Callable[..., Any])

#: The mark a decorated function carries: ``((kind, name, how), ...)``.
_MARK = "__operonx_touches__"

#: The instructions that put a named value on the stack: a global, a closure's, a module-level name.
_LOADS_A_NAME = frozenset({"LOAD_GLOBAL", "LOAD_NAME", "LOAD_DEREF", "LOAD_CLASSDEREF"})

#: Everything declared in this process, by kind then name.
_DECLARED: Dict[str, Dict[str, "_Declared"]] = {
    "store": {},
    "outside": {},
    "queue": {},
    "session": {},
}


class _Declared:
    """A named thing a project's code touches. Declared once; its decorators mark the functions that touch it."""

    kind = ""

    __slots__ = ("name", "description", "file")

    def __init__(self, name: str, description: str = "") -> None:
        if not isinstance(name, str) or not name.strip():
            raise TypeError(f"{type(self).__name__} takes a name, got {name!r}")
        if not isinstance(description, str):
            raise TypeError(
                f"{type(self).__name__}({name!r}): the description is text, got {description!r}"
            )
        self.name = name.strip()
        self.description = " ".join(description.split())
        # where it was declared: an extraction lists only its own project's
        self.file = sys._getframe(1).f_code.co_filename
        # A module imported twice (a reload, a test) declares the same thing again: the last one stands.
        _DECLARED[self.kind][self.name] = self

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.name!r})"

    def _mark(self, fn: F, how: str) -> F:
        target = fn.__func__ if isinstance(fn, (staticmethod, classmethod)) else fn
        if not callable(target):
            raise TypeError(f"@{self.name}.{how} marks a function, got {fn!r}")
        touch = (self.kind, self.name, how)
        marks = tuple(getattr(target, _MARK, ()))
        if touch not in marks:
            setattr(target, _MARK, marks + (touch,))
        return fn


def _resource_of(owner: str, resource: Any, category: str) -> Optional[str]:
    """A declaration's ``resource=``: ``"<category>:<name>"``, or None."""
    if resource is None:
        return None
    head, sep, name = resource.partition(":") if isinstance(resource, str) else ("", "", "")
    if head != category or not sep or not name.strip():
        raise TypeError(f'{owner}: resource= is "{category}:<name>", got {resource!r}')
    return resource


#: Where an operation keeps what it is: on the function its mark returned.
_OPERATION = "__operonx_operation__"


class _Operation:
    """An operation as its marks made it: its function, its stores (the top mark's first),
    its verb, whether it is idempotent and whether it replaces its stores' content."""

    __slots__ = ("fn", "stores", "verb", "idempotent", "replace")

    def __init__(
        self, fn: Callable[..., Any], store: Store, verb: str, idempotent: bool, replace: bool
    ) -> None:
        self.fn = fn
        self.stores: Tuple[Store, ...] = (store,)
        self.verb = verb
        self.idempotent = bool(idempotent)
        self.replace = bool(replace)

    @property
    def tables(self) -> Tuple[str, ...]:
        """The tables a replace empties: its stores' together."""
        return tuple(dict.fromkeys(t for s in self.stores for t in s.tables))


class Store(_Declared):
    """The project's own data under one name: ``ledger = Store("ledger", "What we own.")``.

    With ``resource="store:<name>"`` (operonx 2) the functions it marks are its
    operations, ``tables=`` names the tables they touch, for the IR, and ``schema=`` is
    the DDL that makes them, safe to run twice: the library runs it on the resource's
    backend at the first handle it opens, once. A store with no ``schema=`` (its tables
    made by a job with DDL rights) is not touched."""

    kind = "store"
    #: The kind of the nodes its own operations make, and how the IR's store list names it:
    #: ``memory`` for an ``operonx_agents.memory.Memory``.
    block_kind = "store"
    __slots__ = ("resource", "tables", "schema")

    def __init__(
        self,
        name: str,
        description: str = "",
        *,
        resource: Optional[str] = None,
        tables: Sequence[str] = (),
        schema: Optional[str] = None,
    ) -> None:
        global _SCHEMA_REVISION
        owner = f"Store({name!r})"
        self.resource = _resource_of(owner, resource, "store")
        if isinstance(tables, str) or not all(isinstance(t, str) and t for t in tables):
            raise TypeError(f"{owner}: tables= is a list of table names, got {tables!r}")
        if tables and self.resource is None:
            raise TypeError(f'{owner}: tables= goes with resource="store:<name>"')
        self.tables: Tuple[str, ...] = tuple(tables)
        if schema is not None and (not isinstance(schema, str) or not schema.strip()):
            raise TypeError(
                f"{owner}: schema= is the DDL text that makes its tables, safe to run twice "
                f"(create table if not exists ...), got {schema!r}"
            )
        if schema is not None and self.resource is None:
            raise TypeError(f'{owner}: schema= goes with resource="store:<name>"')
        self.schema: Optional[str] = schema
        super().__init__(name, description)  # declared once it is whole
        self.file = sys._getframe(1).f_code.co_filename  # the project's file, not this one
        if schema is not None:
            _SCHEMA_REVISION += 1  # a backend already open runs it at its next handle

    @property
    def where(self) -> str:
        """Where the store is, for a message, with no secret: its backend's ``where``
        (sqlite: the file's path; postgres: ``host:port/database``). Read from the resource's
        config: nothing connects, and no ``schema=`` runs."""
        if self.resource is None:
            raise TypeError(
                f'{self.name}.where: Store({self.name!r}) names no resource="store:<name>", '
                f"so no backend says where it is"
            )
        from operonx.providers.ops._utils import resolve_hub

        return str(resolve_hub().get(self.resource).where)

    def reads(self, fn: F) -> F:
        """The function is an operation that reads this store."""
        self._needs_resource("reads")
        return self._operation(fn, "reads", idempotent=False)

    def writes(
        self, fn: Optional[F] = None, *, idempotent: bool = False, replace: bool = False
    ) -> Any:
        """The function is an operation that writes this store: ``@LEDGER.writes``, or
        ``@LEDGER.writes(idempotent=True)`` when the same call twice is one change (only
        then is it retried).

        ``@LEDGER.writes(replace=True)``: the function writes the store's whole new content.
        Every table in ``tables=`` is emptied first, in the write's own transaction, so a
        raise leaves the old content, whole (all or nothing). It is idempotent.

        Args:
            idempotent: the same call twice is one change, so it may be retried.
            replace: empty the store's ``tables=`` first, in the same transaction.
        """
        self._needs_resource("writes")
        if replace and not self.tables:
            raise TypeError(
                f"@{self.name}.writes(replace=True) empties the store's tables first, and "
                f"Store({self.name!r}, ...) names none: give tables=[...]"
            )
        idempotent = idempotent or replace
        if fn is None:
            return lambda f: self._operation(f, "writes", idempotent=idempotent, replace=replace)
        return self._operation(fn, "writes", idempotent=idempotent, replace=replace)

    def _needs_resource(self, how: str) -> None:
        """An operation runs on the store's backend: a store with no ``resource=`` has none."""
        if self.resource is None:
            raise TypeError(
                f"@{self.name}.{how} needs Store({self.name!r}, ..., "
                f'resource="store:<name>"), and the operation takes the backend\'s handle '
                f"first: def op(db, ...). `operonx migrate` lists each such store"
            )

    def _operation(
        self,
        fn: Callable[..., Any],
        how: str,
        *,
        idempotent: bool,
        replace: bool = False,
        node: Optional[Callable[..., Any]] = None,
    ) -> Callable[..., Any]:
        """The operation ``fn`` is: a node in a graph, a call on a handle of its own elsewhere.
        A mark on an operation already made adds this store to its stores. ``node`` makes its
        node (``StoreOp`` by default): a store the library writes gives its own (``MemoryOp``)."""
        from operonx.core.ops._shortcuts import split_shorthand_kwargs
        from operonx.core.ops.transform.func_op import _snapshot_source

        verb = "read" if how == "reads" else "write"
        made = getattr(fn, _OPERATION, None)
        if isinstance(made, _Operation):
            return self._also(fn, made, how, verb, idempotent, replace)
        if not isinstance(fn, types.FunctionType):
            raise TypeError(f"@{self.name}.{how} takes a function, got {fn!r}")
        params = list(inspect.signature(fn).parameters.values())
        if not params or params[0].kind not in (
            params[0].POSITIONAL_ONLY,
            params[0].POSITIONAL_OR_KEYWORD,
        ):
            raise TypeError(
                f"store operation {fn.__name__}() takes the backend's handle as its first "
                f"parameter: def {fn.__name__}(db, ...)"
            )
        self._mark(fn, how)
        _snapshot_source(fn)
        own = frozenset(
            p.name for p in params[1:] if p.kind not in (p.VAR_KEYWORD, p.VAR_POSITIONAL)
        )
        store, made = self, _Operation(fn, self, verb, idempotent, replace)

        maker = node

        def node(kwargs: Dict[str, Any]) -> Any:
            from operonx.providers.ops.store import StoreOp

            mappings, settings = split_shorthand_kwargs(kwargs, None, own=own)
            if made.replace:
                settings["replace"] = True
            return (maker or StoreOp)(
                code_fn=fn,
                stores=made.stores,
                verb=verb,
                idempotent=idempotent,
                _mappings=mappings or None,
                **settings,
            )

        @functools.wraps(fn)
        def operation(*args: Any, **kwargs: Any) -> Any:
            if args:
                raise TypeError(
                    f"store operation {fn.__name__}() takes keywords only "
                    f"({fn.__name__}(name=value, ...)): the handle is the library's, and an "
                    f"operation called inside another on {store.resource} runs on its handle"
                )
            from operonx.core.ops.graph.graph_op import GraphOp

            if GraphOp.get_current_graph() is not None:
                return node(kwargs)
            return store._run(fn, verb == "write", kwargs, made.tables if made.replace else ())

        setattr(operation, _OPERATION, made)
        register_skip(operation)
        register_skip(node)
        return operation

    def _also(
        self,
        operation: Callable[..., Any],
        made: "_Operation",
        how: str,
        verb: str,
        idempotent: bool,
        replace: bool = False,
    ) -> Callable[..., Any]:
        """A second mark on an operation (``@LEDGER.reads @INBOX.reads def household(db)``):
        one operation of several stores, on one handle. Its stores share one resource and its
        marks one verb (and one ``idempotent=``); anything else is refused here, at its line."""
        fn, first = made.fn, made.stores[0]
        code = fn.__code__
        at = f"{code.co_filename}:{code.co_firstlineno}: store operation {fn.__name__}()"
        theirs = f"@{first.name}.{'reads' if made.verb == 'read' else 'writes'}"
        if self in made.stores:
            raise TypeError(f"{at} is marked @{self.name}.{how} twice")
        if self.resource != first.resource:
            raise TypeError(
                f"{at} is marked {theirs} on {first.resource} and @{self.name}.{how} on "
                f"{self.resource}: an operation runs on one handle, so the stores it marks share "
                f"one resource"
            )
        if verb != made.verb:
            raise TypeError(
                f"{at} is marked {theirs} and @{self.name}.{how}: an operation has one verb; one "
                f"that writes a store and reads another is a write, @<store>.writes on each"
            )
        if bool(idempotent) != made.idempotent:
            raise TypeError(
                f"{at} is marked {theirs} and @{self.name}.{how} with different idempotent=: "
                f"the operation is one change or not, give the same on each mark"
            )
        if bool(replace) != made.replace:
            raise TypeError(
                f"{at} is marked {theirs} and @{self.name}.{how} with different replace=: "
                f"a replace empties every store it marks, give replace=True on each mark"
            )
        made.stores = (self,) + made.stores  # the marks read top-down
        self._mark(fn, how)
        setattr(operation, _MARK, getattr(fn, _MARK))
        return operation

    def _run(
        self,
        fn: Callable[..., Any],
        write: bool,
        kwargs: Dict[str, Any],
        emptied: Sequence[str] = (),
    ) -> Any:
        """Run an operation outside a graph: on the handle open in this context for its
        resource, else on one of its own (a write in one database transaction). *emptied*:
        the tables a replace empties first, on that handle."""
        if inspect.iscoroutinefunction(fn):

            async def run() -> Any:
                async with _ahandle(self.resource, write, fn.__name__) as db:
                    if emptied:
                        await _aempty(self.resource, db, emptied, fn.__name__)
                    return await fn(db, **kwargs)

            return run()
        with _handle(self.resource, write, fn.__name__) as db:
            if emptied:
                _empty(self.resource, db, emptied, fn.__name__)
            return fn(db, **kwargs)


# ── the handles: per resource, sync and async ──────────────────────────────

#: The handles open in this context, by resource key: ``{resource: (db, writes, is_async)}``.
#: An operation called inside another on the same resource runs on its handle, so stores on
#: one resource (one sqlite file) share one transaction. Never changed in place: each open
#: sets a new mapping and resets it when the operation ends.
_OPEN: ContextVar[Mapping[str, Tuple[Any, bool, bool]]] = ContextVar(
    "operonx.stores.open", default=types.MappingProxyType({})
)


class _Backend:
    """A ``store:`` resource's backend as the operations see it: the hub revision it was
    looked up at, and the stores' ``schema=`` already run on it."""

    __slots__ = ("backend", "revision", "ran", "done")

    def __init__(self, backend: Any, revision: int) -> None:
        self.backend = backend
        self.revision = revision
        self.ran = -1  # the _SCHEMA_REVISION its schemas were run at
        self.done: Set[str] = set()


#: The backend of each ``store:`` resource an operation opened, by key.
_BACKENDS: Dict[str, _Backend] = {}
#: Held while a backend is looked up and its schemas run: two threads run them once.
_LOCK = threading.Lock()
#: Goes up when a ``Store`` with ``schema=`` is declared.
_SCHEMA_REVISION = 0


def _backend(resource: str) -> Any:
    """The backend of *resource*: a dict lookup and two numbers on the hot path; looked up
    in the hub again when the hub changed (``ResourceHub.revision``), so a resource
    registered again reaches operations that already ran."""
    entry = _BACKENDS.get(resource)
    if (
        entry is not None
        and entry.revision == ResourceHub.revision
        and entry.ran == _SCHEMA_REVISION
    ):
        return entry.backend
    return _look_up(resource)


def _look_up(resource: str) -> Any:
    """The backend, from the hub, with the ``schema=`` of every store declared on
    *resource* run on it, once for each backend (a write connection, under the lock)."""
    from operonx.providers.ops._utils import resolve_hub

    with _LOCK:
        revision, ran = ResourceHub.revision, _SCHEMA_REVISION
        entry = _BACKENDS.get(resource)
        if entry is None or entry.revision != revision:
            backend = resolve_hub().get(resource)
            if entry is None or entry.backend is not backend:
                entry = _Backend(backend, revision)
            entry.revision = revision
            _BACKENDS[resource] = entry
        if entry.ran != ran:
            todo = [
                s.schema
                for s in list(_DECLARED["store"].values())
                if s.resource == resource and s.schema and s.schema not in entry.done
            ]
            if todo:
                entry.backend.prepare(todo)  # a raise leaves them to run at the next handle
                entry.done.update(todo)
            entry.ran = ran
        return entry.backend


async def _abackend(resource: str) -> Any:
    """:func:`_backend` for an async operation: a lookup that goes to the hub, or runs the
    schemas, runs in a worker thread, never on the loop."""
    entry = _BACKENDS.get(resource)
    if (
        entry is not None
        and entry.revision == ResourceHub.revision
        and entry.ran == _SCHEMA_REVISION
    ):
        return entry.backend
    return await asyncio.to_thread(_look_up, resource)


def _held(resource: str, write: bool, is_async: bool, name: str) -> Optional[Any]:
    """The handle already open on *resource* in this context, or None. Refused: a write
    inside a read (its handle reads only), and a plain operation inside an async one or the
    reverse (the handle is the other kind)."""
    held = _OPEN.get().get(resource)
    if held is None:
        return None
    db, writable, held_async = held
    if held_async != is_async:
        mine, theirs = ("async def", "plain def") if is_async else ("plain def", "async def")
        raise TypeError(
            f"store operation {name}() is {mine} and is called inside {theirs} operation on "
            f"{resource}, whose handle is {'async' if held_async else 'sync'}: an operation "
            f"called inside another on the same resource is the same kind ({theirs})"
        )
    if write and not writable:
        raise TypeError(
            f"store operation {name}() writes {resource} and is called inside a read of it, "
            f"whose handle reads only: call it from a write"
        )
    return db


@contextlib.contextmanager
def _handle(resource: str, write: bool, name: str) -> Iterator[Any]:
    """The sync handle a plain operation *name* runs on: the one already open on *resource*
    in this context, else a new one from the backend, kept open until the operation ends (a
    write commits then, or rolls back on a raise)."""
    db = _held(resource, write, False, name)
    if db is not None:
        yield db
        return
    with _backend(resource).handle(write) as db:
        token = _OPEN.set({**_OPEN.get(), resource: (db, write, False)})
        try:
            yield db
        finally:
            _OPEN.reset(token)


@contextlib.asynccontextmanager
async def _ahandle(resource: str, write: bool, name: str) -> AsyncIterator[Any]:
    """:func:`_handle` for an ``async def`` operation: the backend's async handle."""
    db = _held(resource, write, True, name)
    if db is not None:
        yield db
        return
    backend = await _abackend(resource)
    async with backend.ahandle(write) as db:
        token = _OPEN.set({**_OPEN.get(), resource: (db, write, True)})
        try:
            yield db
        finally:
            _OPEN.reset(token)


def _emptier(backend: Any, resource: str, name: str, attr: str) -> Callable[..., Any]:
    found = getattr(backend, attr, None)
    if found is None:
        raise TypeError(
            f"store operation {name}() replaces its store's content on {resource}, whose "
            f"backend ({type(backend).__name__}) has no transaction to do it in: replace=True "
            f"is for sqlite and postgres"
        )
    return found


def _empty(resource: str, db: Any, tables: Sequence[str], name: str) -> None:
    """Empty *tables* on the write handle *db*: a replace's first step, in its transaction."""
    _emptier(_backend(resource), resource, name, "empty")(db, tables)


async def _aempty(resource: str, db: Any, tables: Sequence[str], name: str) -> None:
    """:func:`_empty` on an async handle."""
    await _emptier(await _abackend(resource), resource, name, "aempty")(db, tables)


class Outside(_Declared):
    """Something the project reaches and does not own: ``binance = Outside("binance", "The exchange's API.")``.

    With ``resource="http:<name>"`` (operonx 2), ``binance.call(method=..., path=...)`` makes an
    ``http`` block on that resource."""

    kind = "outside"
    __slots__ = ("resource",)

    def __init__(self, name: str, description: str = "", *, resource: Optional[str] = None) -> None:
        super().__init__(name, description)
        self.file = sys._getframe(1).f_code.co_filename  # the project's file, not this one
        self.resource = _resource_of(f"Outside({self.name!r})", resource, "http")

    def calls(self, fn: F) -> F:
        """Mark a function that calls this thing."""
        return self._mark(fn, "calls")

    def call(self, **kwargs: Any) -> Any:
        """An ``http`` block on this thing's resource: ``binance.call(method="GET",
        path="/api/v3/account", query=...)``. Takes what ``HttpOp.of`` takes but ``resource``."""
        if self.resource is None:
            raise TypeError(
                f'{self.name}.call(...) needs Outside({self.name!r}, ..., resource="http:<name>")'
            )
        if "resource" in kwargs:
            raise TypeError(
                f"{self.name}.call(...): the resource is the Outside's, {self.resource!r}"
            )
        from operonx.providers.ops.http import HttpOp

        node = HttpOp.of(resource=self.resource, **kwargs)
        node._raises_when_called = True  # `binance.call(...)()` in plain code raises its failure
        return node


# `account = binance.call(...)` is named `account`: the call's own frame is not the line
register_skip(Outside.call)


class Queue(_Declared):
    """Messages handed from one graph to another: ``ORDERS = Queue("orders", "...",
    resource="queue:main")`` (``docs/V2_BLOCK_CONTRACTS.md``, ``queue``).

    Its name is its topic on the resource. ``ORDERS.publish(message=..., key=...)`` and
    ``ORDERS.consume(max=..., wait=...)`` make its nodes in a ``@graph``;
    ``JobOp("orders", graph=..., items=ORDERS)`` drains what is waiting, one message for
    each item, and ends."""

    kind = "queue"
    __slots__ = ("resource",)

    def __init__(self, name: str, description: str = "", *, resource: str) -> None:
        super().__init__(name, description)
        self.file = sys._getframe(1).f_code.co_filename  # the project's file, not this one
        self.resource = _resource_of(f"Queue({self.name!r})", resource, "queue")

    def publish(self, **kwargs: Any) -> Any:
        """A ``queue`` block that publishes to this queue: ``ORDERS.publish(message=order,
        key=order_id)``; it gives ``id``. Takes the block's settings too (``retry=``...)."""
        from operonx.providers.ops.queue import QueueOp

        return QueueOp.of(self, "publish", **kwargs)

    def consume(self, **kwargs: Any) -> Any:
        """A ``queue`` block that takes from this queue inside a run:
        ``ORDERS.consume(max=10, wait=1.0)``; it gives ``messages``."""
        from operonx.providers.ops.queue import QueueOp

        return QueueOp.of(self, "consume", **kwargs)

    async def _drain(self) -> Any:
        """What a job whose items are this queue loops over (``operonx.app.jobs.items``)."""
        from operonx.providers.ops._utils import resolve_hub

        async for message in resolve_hub().get(self.resource).drain(self.name):
            yield message


# `sent = ORDERS.publish(...)` is named `sent`
register_skip(Queue.publish)
register_skip(Queue.consume)


def declared(root: Optional[Path] = None) -> Dict[str, List[Dict[str, Any]]]:
    """Every store and outside thing declared so far, by name: ``{"stores": [...], "outside": [...]}``.

    Each has its ``name`` and ``description``; one declared with ``resource=`` also its
    ``resource`` (and a store its ``tables``). With ``root``, only what was declared in a
    file under it."""
    root = Path(root).resolve() if root is not None else None

    def entry(d: _Declared) -> Dict[str, Any]:
        out: Dict[str, Any] = {"name": d.name, "description": d.description}
        if getattr(d, "resource", None) is not None:
            out["resource"] = d.resource
            if isinstance(d, Store):
                out["tables"] = list(d.tables)
                if d.block_kind != "store":
                    out["kind"] = d.block_kind
        return out

    return {
        key: [entry(d) for _, d in sorted(_DECLARED[kind].items()) if _within(d.file, root)]
        for key, kind in (("stores", "store"), ("outside", "outside"))
    }


def _codes(code: types.CodeType) -> List[types.CodeType]:
    """A code object and every one nested in it (inner functions, lambdas, comprehensions)."""
    out, stack = [], [code]
    while stack:
        c = stack.pop()
        out.append(c)
        stack.extend(k for k in c.co_consts if isinstance(k, types.CodeType))
    return out


def _within(path: Optional[str], root: Optional[Path]) -> bool:
    if root is None:
        return True
    if not path:
        return False
    try:
        Path(path).resolve().relative_to(root)
        return True
    except (OSError, ValueError):
        return False


def _function_of(obj: Any) -> Optional[Callable[..., Any]]:
    """The plain function behind a callable, when it has one."""
    for _ in range(8):
        if isinstance(obj, (staticmethod, classmethod)):
            obj = obj.__func__
        elif isinstance(obj, functools.partial):
            obj = obj.func
        elif isinstance(obj, types.MethodType):
            obj = obj.__func__
        else:
            break
    return obj if isinstance(obj, types.FunctionType) else None


def touched_by(fn: Any, root: Optional[Path] = None) -> List[Tuple[str, str, str]]:
    """What a function touches: ``[(kind, name, how), ...]``, sorted, once each.

    Follows the calls the function can make, by name: the functions its module
    holds, the functions of the project's modules and classes it names, and on
    through those. Only code under ``root`` is followed (a library is not read;
    without a root, the folder of the function's own file), and nothing is run. A call made through a value the function is handed (a
    callback, a method of an object passed in) is not seen: the function that
    touches a store is the one to mark.
    """
    if root is None:
        first = _function_of(fn)
        root = Path(first.__code__.co_filename).parent if first is not None else None
    root = Path(root).resolve() if root is not None else None
    found: Dict[Tuple[str, str, str], None] = {}
    seen: set = set()
    stack: List[Any] = [fn]
    while stack:
        raw = stack.pop()
        for mark in getattr(raw, _MARK, ()) or ():
            found[tuple(mark)] = None
        f = _function_of(raw)
        if f is None:
            continue
        for mark in getattr(f, _MARK, ()) or ():
            found[tuple(mark)] = None
        # the function a decorator wrapped is the one whose body says what is called
        inner = getattr(f, "__wrapped__", None)
        if inner is not None:
            stack.append(inner)
        code = f.__code__
        if id(code) in seen:
            continue
        seen.add(id(code))
        if not _within(code.co_filename, root):
            continue
        names: Dict[str, None] = {}
        attrs: Dict[str, Dict[str, None]] = {}  # a name → the attributes read straight off it
        loaded: Dict[
            str, None
        ] = {}  # the names read as values: `add(x)`, never the `add` of `seen.add(x)`
        for c in _codes(code):
            names.update(dict.fromkeys(c.co_names))
            before: Optional[str] = None
            for ins in dis.get_instructions(c):
                if ins.opname in ("LOAD_ATTR", "LOAD_METHOD") and before is not None:
                    attrs.setdefault(before, {})[str(ins.argval)] = None
                before = str(ins.argval) if ins.opname in _LOADS_A_NAME else None
                if before is not None:
                    loaded[before] = None
        scope = dict(f.__globals__)
        for cell_name, cell in zip(code.co_freevars, f.__closure__ or ()):
            try:
                scope[cell_name] = cell.cell_contents
                loaded[cell_name] = None
            except ValueError:  # an empty cell
                pass
        for name in loaded:
            obj = scope.get(name)
            if obj is None:
                continue
            if isinstance(obj, types.ModuleType):
                if not _within(getattr(obj, "__file__", None), root):
                    continue
                # `store.balance(...)`: only the attributes read off this very name, so a
                # `seen.add(x)` beside `memory.items()` is not taken for `memory.add`
                stack.extend(
                    getattr(obj, other)
                    for other in attrs.get(name, ())
                    if callable(getattr(obj, other, None))
                )
            elif isinstance(obj, Store):
                # `MEMORY.recall(...)`: an operation the library wrote on a store it declares
                stack.extend(
                    getattr(obj, other)
                    for other in attrs.get(name, ())
                    if callable(getattr(obj, other, None))
                    and isinstance(getattr(getattr(obj, other), _OPERATION, None), _Operation)
                )
            elif isinstance(obj, type):
                module = sys.modules.get(getattr(obj, "__module__", "") or "")
                if not _within(getattr(module, "__file__", None), root):
                    continue
                for klass in obj.__mro__[:-1]:
                    stack.extend(
                        v
                        for k, v in vars(klass).items()
                        if k in names or k in ("__init__", "__call__")
                    )
            elif callable(obj):
                stack.append(obj)
    return sorted(found)


def _reset_for_tests() -> None:
    for table in _DECLARED.values():
        table.clear()
