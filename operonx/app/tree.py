"""`@operon`: the project as one tree of entries (``docs/V2_SYSTEM_PLAN.md`` §2).

::

    @operon
    def educa_reminder_agent():
        ServiceOp("call", websocket("/ws/call", workers=env("WS_WORKERS", 4)),
                  graph=ws_callbot_pipeline, trace_id="call_id", max_inflight=4000,
                  on_startup=[configure_thread_pool, warmup_llm_at_boot])
        ServiceOp("call_summary", http("POST", "/api/v1/calls/summary/batch"),
                  graph=call_summary_api, input="request")
        JobOp("backfill_call_logs", graph=backfill_log,
              items=call_log_files, input="file", key="name", concurrency=8)
        reports()                   # an @operon called inside is a zone

Decorating records the function and nothing else. The tree is built when
the project is loaded: ``[project] app = "main:educa_reminder_agent"`` in
``operonx.toml`` names the root as it names an ``Application``, and the
CLI, the server and ``operonx extract`` build it once. Inside, a
``ServiceOp`` or ``JobOp`` (and a ``Service``, ``Job`` or ``Eval``)
registers itself where it is made, as a block does in a ``@graph``; the
call still gives the entry, so ``steps=[preflight, score]`` works. An
entry of another zone may be named by its address, ``"zone/name"``,
looked up when the tree is built. An entry made outside any ``@operon``
belongs to no project and runs directly, as it always has.

The tree is built into an ``Application``, so ``operonx run``, ``--list``
and ``operonx serve`` treat it as one declared by hand.

The build refuses, with the file and line: ``>>``, START or END in an
``@operon``; a block or a ``@graph`` called directly in one; an entry made
inside a graph; two entries with one name, in any zone; an entry with no
graph, steps or asgi app (the entry's own check); an address that names no
entry.
"""

from __future__ import annotations

import functools
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from operonx.core.utils.context import _current_operon, get_current

from .application import Application
from .jobs.job import Job
from .manifest import ManifestError, ServeSpec

__all__ = ["operon", "ServiceOp", "JobOp"]


class _Refused(ManifestError):
    """A refused form, already located at its file and line."""


# ── where a thing was written ─────────────────────────────────────────────


def _user_frame(skip_app: bool = False) -> Any:
    """The first frame outside operonx: where the project wrote the call.
    With *skip_app*, ``None`` when operonx's own declaration code (an
    ``Eval``'s judges, say) is on the way: that is not the project's."""
    frame = sys._getframe(2)
    while frame is not None:
        module = frame.f_globals.get("__name__", "")
        if not module.startswith("operonx"):
            return frame
        if skip_app and module.startswith("operonx.app"):
            return None
        frame = frame.f_back
    return None


def _at(frame: Any) -> str:
    return f"{frame.f_code.co_filename}:{frame.f_lineno}" if frame is not None else "<unknown>"


def _defined_at(fn: Any) -> str:
    code = getattr(fn, "__code__", None)
    return f"{code.co_filename}:{code.co_firstlineno}" if code is not None else "<unknown>"


def _source(fn: Any) -> str:
    return f"{fn.__module__}:{fn.__qualname__}"


# ── the tree ──────────────────────────────────────────────────────────────


@dataclass
class _Entry:
    obj: Any  # a ServeSpec or a Job
    zone: "_Zone"
    where: str

    @property
    def name(self) -> str:
        return self.obj.name

    @property
    def path(self) -> str:
        return f"{self.zone.path}/{self.name}"


@dataclass
class _Zone:
    name: str
    path: str
    source: str
    description: str = ""
    parent: Optional["_Zone"] = None
    zones: List["_Zone"] = field(default_factory=list)


class _Build:
    """One build of a root ``@operon``: its zones and entries, and what the
    engine reported while the functions ran (``_current_operon``)."""

    def __init__(self) -> None:
        self.root: Optional[_Zone] = None
        self.stack: List[_Zone] = []
        self.codes: set = set()
        self.entries: List[_Entry] = []
        self.by_name: Dict[str, _Entry] = {}
        self.loose: List[tuple] = []

    # -- what runs while the functions run ---------------------------------

    def zone(self, op: "_Operon", args: tuple, kwargs: dict) -> None:
        parent = self.stack[-1] if self.stack else None
        fn = op.__wrapped__
        if parent is not None:
            extra = sorted(
                k for k, v in op._options.items() if k != "description" and v != _DEFAULTS[k]
            )
            if extra:
                raise _Refused(
                    f"{_defined_at(fn)}: the zone {op._name!r} sets {', '.join(extra)}; "
                    "those are the project's, given on the root @operon. A zone takes its "
                    "name and description"
                )
        zone = _Zone(
            name=op._name,
            path=f"{parent.path}/{op._name}" if parent else op._name,
            source=_source(fn),
            description=op._options["description"] or "",
            parent=parent,
        )
        if parent is None:
            self.root = zone
        else:
            parent.zones.append(zone)
        self.stack.append(zone)
        self.codes.add(fn.__code__)
        try:
            fn(*args, **kwargs)
        except _Refused:
            raise
        except Exception as exc:  # noqa: BLE001 — every error of a build names its line
            raise _Refused(f"{_line_in(exc, fn)}: {exc}") from exc
        finally:
            self.stack.pop()

    def register(self, obj: Any) -> None:
        """An entry made while this build runs: kept in the zone it was made in."""
        where = _at(_user_frame())
        label = f"{'ServiceOp' if isinstance(obj, ServeSpec) else 'JobOp'}({obj.name!r})"
        graph = get_current()
        if graph is not None:
            raise _Refused(
                f"{where}: {label} is made inside the graph {graph.name!r}; an entry is made "
                "in an @operon. Hand work over to an entry through a queue"
            )
        other = self.by_name.get(obj.name)
        if other is not None:
            raise _Refused(
                f"{where}: two entries are named {obj.name!r} (the other: {other.where}). A "
                "job's name is its command-line name and its record folder, so a name is "
                "one for the whole project"
            )
        entry = _Entry(obj, self.stack[-1], where)
        self.entries.append(entry)
        self.by_name[obj.name] = entry

    def made(self, op: Any) -> None:
        """A block made outside any graph (the engine says so). Kept when the
        project wrote it in an @operon: it must be given to an entry."""
        frame = _user_frame(skip_app=True)
        if frame is not None and frame.f_code in self.codes:
            self.loose.append((op, _at(frame)))

    # -- once the functions have run ---------------------------------------

    def find(self, address: str, where: str, what: str) -> _Entry:
        """The entry an address names: its whole path, or the end of it
        (``"eval/qc_eval"``, ``"qc_eval"``) when only one entry ends so."""
        parts = [p for p in str(address).split("/") if p]
        hits = [e for e in self.entries if parts and e.path.split("/")[-len(parts) :] == parts]
        if len(hits) == 1:
            return hits[0]
        if hits:
            found = ", ".join(e.path for e in hits)
            raise _Refused(f"{where}: {what} {address!r} names more than one entry: {found}")
        known = ", ".join(e.path for e in self.entries) or "none"
        raise _Refused(f"{where}: {what} {address!r} names no entry of the project (have: {known})")

    def settle(self) -> None:
        """Addresses looked up; every block made in an @operon given to an entry."""
        for entry in self.entries:
            obj = entry.obj
            if isinstance(obj, Job) and obj.steps:
                steps = []
                for step in obj.steps:
                    if isinstance(step, str):
                        found = self.find(step, entry.where, "the step").obj
                        if not isinstance(found, Job):
                            raise _Refused(
                                f"{entry.where}: the step {step!r} is a service; a step is a job"
                            )
                        step = found
                    steps.append(step)
                obj.steps = steps
            if isinstance(obj, ServeSpec) and obj.options.get("uses"):
                obj.options["uses"] = [
                    self.find(u, entry.where, "uses=").obj if isinstance(u, str) else u
                    for u in obj.options["uses"]
                ]
        given = _given(self.entries)
        for op, where in self.loose:
            if id(op) in given:
                continue
            from operonx.core.ops.graph import GraphOp

            what = "a @graph" if isinstance(op, GraphOp) else "a block"
            raise _Refused(
                f"{where}: {what} ({op.name!r}) is called directly in an @operon; give it "
                "to an entry: graph="
            )

    def path_of(self, obj: Any) -> Optional[str]:
        for entry in self.entries:
            if entry.obj is obj:
                return entry.path
        return None


def _line_in(exc: BaseException, fn: Any) -> str:
    """``file:line`` in *fn* where *exc* went through it (its last line there)."""
    tb, where = exc.__traceback__, None
    while tb is not None:
        if tb.tb_frame.f_code is fn.__code__:
            where = f"{tb.tb_frame.f_code.co_filename}:{tb.tb_lineno}"
        tb = tb.tb_next
    return where or _defined_at(fn)


def _given(entries: Sequence[_Entry]) -> set:
    """``id`` of every op reachable from what the entries were given."""
    from operonx.core.engine import ExecOp
    from operonx.core.ops.graph import GraphOp

    seen: set = set()

    def walk(value: Any) -> None:
        if isinstance(value, ExecOp):
            value = value.graph
        if id(value) in seen or not hasattr(value, "name"):
            return
        seen.add(id(value))
        if isinstance(value, GraphOp):
            for child in (getattr(value, "_ops", None) or {}).values():
                walk(child)

    for entry in entries:
        obj = entry.obj
        if isinstance(obj, ServeSpec):
            for value in (obj.graph, obj.resume):
                walk(value)
        else:
            for value in (getattr(obj, "graph", None), getattr(obj, "reduce", None)):
                walk(value)
    return seen


def register(obj: Any) -> None:
    """Called by ``Service()`` and ``Job.__init__``: an entry made while an
    ``@operon`` is built belongs to it. Outside a build: nothing."""
    build = _current_operon.get()
    if build is not None:
        build.register(obj)


# ── @operon ───────────────────────────────────────────────────────────────

#: What ``@operon(...)`` takes: what ``Application`` takes, except
#: ``services=`` and ``jobs=`` (the entries register themselves).
_DEFAULTS: Dict[str, Any] = {
    "on_startup": (),
    "middleware": (),
    "root": None,
    "src": ("src", "."),
    "resources": "resources.yaml",
    "description": "",
    "trace": None,
}


class _Operon:
    """What ``@operon`` returns: the function, recorded. Not a public name."""

    def __init__(self, fn: Any, name: Optional[str], options: Dict[str, Any]) -> None:
        if not callable(fn):
            raise TypeError(f"@operon decorates a function, not {type(fn).__name__}")
        functools.update_wrapper(self, fn)
        self._name = name or fn.__name__
        self._options = options
        self._app: Any = None

    def __call__(self, *args: Any, **kwargs: Any) -> None:
        if _current_operon.get() is None:
            raise TypeError(
                f"@operon {self._name!r} is built when the project is loaded: name it in "
                f'operonx.toml, [project] app = "{_source(self.__wrapped__)}", and run '
                "operonx run / serve. Called inside another @operon, it is a zone"
            )
        _current_operon.get().zone(self, args, kwargs)

    def _application(self) -> Any:
        """The ``Application`` this tree is: built the first time, then kept."""
        if self._app is None:
            self._app = _build(self)
        return self._app

    def __repr__(self) -> str:
        return f"<@operon {self._name!r} {_source(self.__wrapped__)}>"


class _Built(Application):
    """The ``Application`` a tree is built into. The same object, except that
    a job or a service may also be named by its address (§2.4):
    ``operonx run reports/weekly``, ``operonx serve --only shop/web``."""

    _tree: _Build

    def _named(self, name: str) -> str:
        if "/" not in name:
            return name
        return self._tree.find(name, "operonx", "the name").name

    def job(self, name: str) -> Any:
        return super().job(self._named(name))

    def serve(self, only: Optional[Sequence[str]] = None, **bind: Any) -> None:
        super().serve([self._named(n) for n in only] if only else None, **bind)

    def asgi(
        self,
        *,
        port: Optional[int] = None,
        only: Optional[Sequence[str]] = None,
        startup: bool = True,
    ) -> Any:
        named = [self._named(n) for n in only] if only else None
        return super().asgi(port=port, only=named, startup=startup)


def _build(op: _Operon) -> Any:
    from .declare import project_root

    build = _Build()
    token = _current_operon.set(build)
    try:
        build.zone(op, (), {})
    finally:
        _current_operon.reset(token)
    build.settle()
    opts = op._options
    root = opts["root"]
    if root is None:
        root = project_root(Path(op.__wrapped__.__code__.co_filename).resolve().parent)
    app = _Built(
        op._name,
        services=[e.obj for e in build.entries if isinstance(e.obj, ServeSpec)],
        jobs=[e.obj for e in build.entries if isinstance(e.obj, Job)],
        on_startup=opts["on_startup"],
        middleware=opts["middleware"],
        root=root,
        src=opts["src"],
        resources=opts["resources"],
        description=opts["description"],
        trace=opts["trace"],
    )
    app._tree = build
    return app


def operon(
    name: Any = None,
    *,
    on_startup: Sequence[Any] = (),
    middleware: Sequence[Any] = (),
    root: Any = None,
    src: Sequence[str] = ("src", "."),
    resources: Optional[str] = "resources.yaml",
    description: str = "",
    trace: Optional[Sequence[Any]] = None,
) -> Any:
    """The project, or a zone of it: ``@operon`` or ``@operon("name", ...)``.

    Takes what ``Application`` takes, except ``services=`` and ``jobs=``:
    the entries made in the function register themselves. The name is the
    function's unless given. Only the root's options apply; a zone takes
    its name and description."""
    options = {
        "on_startup": tuple(on_startup),
        "middleware": tuple(middleware),
        "root": root,
        "src": tuple(src),
        "resources": resources,
        "description": description,
        "trace": trace,
    }
    if callable(name) and not isinstance(name, str):
        return _Operon(name, None, options)
    if name is not None and not (isinstance(name, str) and name):
        raise TypeError(f"@operon(name) takes a name, not {name!r}")
    return lambda fn: _Operon(fn, name, options)


# ── the two entries ───────────────────────────────────────────────────────


def _not_in_a_graph(label: str) -> None:
    graph = get_current()
    if graph is not None:
        raise _Refused(
            f"{_at(_user_frame())}: {label} is made inside the graph {graph.name!r}; an entry is made in an "
            "@operon. Hand work over to an entry through a queue"
        )


def ServiceOp(  # noqa: N802 — reads as a declaration, as Service does
    name: str,
    listener: Any,
    *,
    uses: Optional[Sequence[Any]] = None,
    **options: Any,
) -> ServeSpec:
    """An entry that waits for callers, up while ``operonx serve`` runs.

    Takes what :func:`operonx.app.Service` takes (``graph=``, ``app=``,
    ``max_inflight=``, ``on_startup=``, ``variants=`` …) and gives the same
    :class:`ServeSpec`, except ``session=``, ``on_session=`` and
    ``on_close=``, removed in 2.0. ``uses=[…]`` names what the service
    reaches outside its graph — the store operations, graphs or entries an
    ``asgi`` app or a middleware calls (an entry of another zone by its
    address) — so the picture can show it. It is kept and exported, never
    run."""
    from .declare import _HOOK_MOVES, Service

    label = f"ServiceOp({name!r})"
    _not_in_a_graph(label)
    if getattr(listener, "kind", None) == "schedule":
        raise ManifestError(
            f"{label}: a clock is on a JobOp, not a service: "
            f"JobOp({name!r}, graph=..., schedule=schedule(...))"
        )
    gone = [k for k in ("session", "on_session", "on_close") if k in options]
    if gone:
        raise ManifestError(f"{label}: {gone[0]}= is gone in operonx 2.0 — {_HOOK_MOVES[gone[0]]}")
    if uses is not None:
        if isinstance(uses, (str, bytes)) or not isinstance(uses, (list, tuple)):
            raise ManifestError(f"{label}: uses= is a list, not {type(uses).__name__}")
        options["uses"] = list(uses)
    return Service(name, listener, **options)


class JobOp(Job):
    """An entry that runs when it is started: by hand (``operonx run``) or by
    its clock (``schedule=``). Takes what :class:`operonx.app.Job` takes;
    in an ``@operon`` a step may also be named by its address
    (``steps=["eval/qc_eval", report]``)."""

    def __init__(self, name: str, *, steps: Optional[Sequence[Any]] = None, **kwargs: Any):
        _not_in_a_graph(f"JobOp({name!r})")
        named = [s for s in steps or () if isinstance(s, str)]
        if named and _current_operon.get() is None:
            raise ValueError(
                f"job {name!r}: the step {named[0]!r} is named by its address, which is "
                "looked up when the @operon is built; outside one, pass the job itself"
            )
        super().__init__(name, steps=steps, **kwargs)

    @staticmethod
    def _check_steps(steps: Any, **given: Any) -> None:
        steps = list(steps)
        jobs = [s for s in steps if not isinstance(s, str)]
        if steps and not jobs:  # every step named by its address: looked up at the build
            extra = [k for k, v in given.items() if v is not None]
            if extra:
                raise ValueError(
                    f"a job of steps runs other jobs; it takes no {', '.join(extra)} of its own"
                )
            return
        Job._check_steps(jobs, **given)
