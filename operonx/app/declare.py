"""Declaring the application in Python: a service is a listener, a graph
and the two door hooks, written where a reader can see all three.

::

    APP = Application(
        "callbot",
        services=[
            Service("call", websocket("/ws/call", port=env("WS_PORT", 9922), workers=4),
                    graph=ws_callbot_pipeline, max_inflight=4000,
                    on_session=open_call, on_close=close_call,
                    on_startup=[startup.warmup]),
            Service("admin", asgi("/", port=9923), app=admin.app),
        ],
    )

    APP.serve()     # every listener, each in the shape it declares

The graph's own parameters are the door's contract — what `on_session`
builds is checked against them at the door — and the door ops say what
they are themselves (`@op(door="ingress")`), so a service names neither.

`operonx.toml` then says only what is not code — the project's name, its
import roots, and ``app = "app.main:APP"`` so ``operonx serve``, the
jobs CLI and the studio find the object. The same declarations in TOML
keep working; :func:`Service` builds the same :class:`ServeSpec` the
manifest parser does, so nothing downstream knows which way it came.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, Union

from operonx.core.loggings import LOGGER
from operonx.core.utils.context import _current_operon

from .doors import body_contract
from .manifest import (
    MANIFEST_FILENAME,
    STREAM_KINDS,
    ManifestError,
    ServeSpec,
    _default_session,
    check_codec,
    check_resume,
)
from .tracing import sink_name

__all__ = ["Listener", "Service", "asgi", "env", "http", "schedule", "webhook", "websocket"]


#: What ``operonx lint --build`` (and ``operonx check``) set a name that
#: ``.env.example`` lists without a value to, while it builds: the wiring is
#: checked, not the credentials.
PLACEHOLDER = "operonx-lint-placeholder"


def env(name: str, default: Any = None) -> Any:
    """``${NAME:default}`` for Python: the variable's value, cast to the
    default's type when the default is a number or a bool. Under the
    offline build's :data:`PLACEHOLDER` such a default is answered as is."""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    if raw == PLACEHOLDER and isinstance(default, (bool, int, float)):
        return default
    if isinstance(default, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(default, int):
        return int(raw)
    if isinstance(default, float):
        return float(raw)
    return raw


@dataclass(frozen=True)
class Listener:
    """Where a service is reached: a transport kind and an address."""

    kind: str
    path: str = "/"
    port: int = 8000
    host: str = "0.0.0.0"
    method: str = "POST"
    #: Worker processes behind this address. More than one needs an
    #: ``operonx.toml`` at the project root: each worker loads the
    #: application from it.
    workers: int = 1
    #: What the transport needs besides an address (a schedule's clock).
    #: Becomes the service's options.
    options: Dict[str, Any] = field(default_factory=dict, hash=False, compare=False)


def _workers(workers: Any) -> int:
    try:
        n = int(workers)
    except (TypeError, ValueError):
        raise ManifestError(f"workers={workers!r} is not a number") from None
    if n < 1:
        raise ManifestError(f"workers={n}; a listener needs at least one")
    return n


def _codec_options(codec: Optional[str], label: str) -> Dict[str, Any]:
    """``codec=`` as listener options: none when unset, so a door declared
    in Python and the same door in ``operonx.toml`` build equal specs."""
    if codec is None:
        return {}
    check_codec(codec, label)
    return {"codec": codec}


def websocket(
    path: str,
    port: int = 8000,
    host: str = "0.0.0.0",
    workers: int = 1,
    codec: Optional[str] = None,
) -> Listener:
    """A websocket door: each text frame is one ingress item, decoded by
    ``codec`` — ``"json"`` (the default) or ``"text"``. Bytes frames are
    bytes. A frame the codec cannot read is answered with an error frame
    and does not reach the graph."""
    options = _codec_options(codec, f"websocket({path!r})")
    return Listener("websocket", path, int(port), host, workers=_workers(workers), options=options)


def http(
    method: str,
    path: str,
    port: int = 8000,
    host: str = "0.0.0.0",
    workers: int = 1,
    codec: Optional[str] = None,
    sse: bool = False,
) -> Listener:
    """An HTTP door: the body is the one ingress item, decoded by ``codec``
    — ``"json"`` (the default), ``"text"``, or ``"bytes"``, the body as it
    came (an upload: give it to one parameter with ``Service(input=...)``).
    An empty body is ``None``; a body the codec cannot read is answered
    ``400`` and starts no run.

    A reply is JSON. An op answers anything else with ``"$body"`` bytes or
    text and its ``"$type"``, or ``"$file"``, a path served as it is;
    ``"$name"`` makes it a download of that name, ``"$headers"`` adds
    headers (``{"$status": 303, "$headers": {"location": "/runs"}}``).

    ``sse=True`` always answers server-sent events, whatever the caller's
    ``Accept``: one event per item the run sends with ``egress`` (a string
    as its text, anything else as JSON), then ``event: done``. For a model's
    text streamed to a browser or ``curl -N``."""
    options = _codec_options(codec, f"http({method!r}, {path!r})")
    if sse:
        options["sse"] = True
    return Listener(
        "http", path, int(port), host, str(method).upper(), _workers(workers), options=options
    )


def asgi(path: str = "/", port: int = 8000, host: str = "0.0.0.0", workers: int = 1) -> Listener:
    return Listener("asgi", path, int(port), host, workers=_workers(workers))


def webhook(
    path: str, port: int = 8000, host: str = "0.0.0.0", codec: Optional[str] = None
) -> Listener:
    """A POST that starts a run and is answered at once.

    The reply is ``202 {"accepted": true, "run_id": ...}`` before the run
    begins; the run goes on in the background, traced like any service run.
    For events nobody waits on: a new email, a Slack message, a CRM change.
    ``max_inflight=N`` on the service answers ``429`` beyond N pending runs.
    The body is read by ``codec`` as for :func:`http`; a body it cannot
    read is answered ``400`` and starts no run.
    """
    options = _codec_options(codec, f"webhook({path!r})")
    return Listener("webhook", path, int(port), host, "POST", options=options)


def schedule(
    every: Any = None, at: Optional[str] = None, port: int = 8000, host: str = "0.0.0.0"
) -> Listener:
    """A clock that starts a run: ``every=`` (``30``, ``"5m"``, ``"1h"``) or
    daily ``at="08:00"`` (local time).

    It has no route of its own: it runs inside the server on ``port``,
    beside that port's other services. A tick that lands while the last run
    is still going is skipped and counted; a failing run does not stop it.
    The graph's ingress item is ``{"tick": n, "at": "<iso time>"}``.
    """
    from .serve.triggers import _parse_at, parse_every

    if (every is None) == (at is None):
        raise ManifestError("schedule() needs exactly one of every= or at=")
    if every is not None:
        parse_every(every)
    else:
        _parse_at(at)
    opts = {"every": every} if every is not None else {"at": at}
    return Listener("schedule", f"/__schedule__/{every or at}", int(port), host, "*", options=opts)


def Service(  # noqa: N802 — reads as a declaration
    name: str,
    listener: Listener,
    *,
    graph: Any = None,
    app: Any = None,
    max_inflight: Optional[int] = None,
    concurrency: Optional[int] = None,
    trace: Optional[Sequence[str]] = None,
    variants: Optional[Mapping[str, Mapping[str, Any]]] = None,
    on_session: Any = None,
    on_close: Any = None,
    on_startup: Sequence[Any] = (),
    resume: Any = None,
    description: str = "",
    key_ops: Optional[Sequence[str]] = None,
    playground: Any = None,
    replay: bool = False,
    input: Optional[str] = None,  # noqa: A002 — the graph parameter's name
    trace_id: Optional[str] = None,
    body: Any = None,
    **options: Any,
) -> ServeSpec:
    """One endpoint, as :class:`ServeSpec` — the record ``operonx serve``,
    the studio and the IR read.

    ``graph`` is a module-level ``@graph`` (``variants`` bind its parameters), ``app`` an
    ASGI app for an ``asgi`` listener. ``on_startup`` hooks run before the
    listener accepts, in each of its worker processes and nowhere else — a
    model warmed for the call workers is not warmed again for an admin
    port. The door's inputs are the graph's own runtime parameters; the
    door ops declare themselves with ``@op(door=...)``.

    ``key_ops`` names the ops whose latency the team watches first (time
    to first audio, the LLM call) — a dashboard pins them above the rest,
    the way ``show_keys`` names the outputs that stand for an op.

    ``playground`` is the codec the studio's playground drives this door
    with (:class:`operonx.app.play.PlayCodec`, or ``"module:attr"``) — needed
    only when the door's protocol is its own; http and websocket doors have
    built-in ones.

    ``resume`` is the graph that continues a run this ``http`` door left
    waiting for a human (an agent's approval): the door also answers
    ``POST <path>/resume`` with it, with the door's own codec, hooks and
    streaming. A websocket door resumes on its connection and takes none.

    ``input="payload"`` hands a graph without doors the whole request body
    as that one parameter, instead of filling parameters by the body's
    fields: for a payload someone else shapes (a mail server's webhook).

    ``trace_id="call_id"`` makes that graph parameter's value the run's
    id, so a run is found by it (the studio's Runs search); it must be a
    parameter without a default.

    The connection fills the graph's parameters (its query string, and a
    one-shot door's body): a ``""`` value is absent, a key the graph does
    not take is ignored, a missing required parameter is refused before
    any run — a websocket before its handshake. ``?variant=`` picks one of
    ``variants`` (the first when absent). ``session=`` is gone (operonx 2:
    a websocket is one run per connection, an http door one per request).
    ``on_session`` and ``on_close`` are deprecated: the graph's parameters
    are the connection's data, its first op opens what a run needs, and
    ``END >> op`` closes it however the run ended.

    ``body=fn`` makes a plain function's signature this route's request
    contract (names, which are required, defaults), in place of the graph's
    parameters: the door refuses a field *fn* does not take, or a required
    one left out, before any run, then fills the graph's parameters from it
    (the rest take the graph's defaults). Several routes then share one
    feature graph — each binding its branch with ``variants`` — and each
    keeps its own contract. *fn* is never called; a route's old handler
    serves. A one-shot door of a graph without doors only.

    ``replay=True`` records what clients send this door — text and JSON as
    they are, audio and bytes only counted — on each run, so a real session
    can be replayed in the playground later. Off by default: a script holds
    what users typed, and lives as long as the run.
    """
    label = f"Service({name!r})"
    _refuse_moved(options, label)
    if "session" in options:
        raise ManifestError(f"{label}: session= is gone in operonx 2.0 — {_HOOK_MOVES['session']}")
    _warn_hooks(label, on_session=on_session, on_close=on_close)
    kind = listener.kind
    if kind == "asgi":
        if app is None:
            raise ManifestError(f"{label} is an asgi listener and needs app=")
        if graph is not None:
            raise ManifestError(f"{label} is an asgi listener and cannot also take a graph")
    elif graph is None:
        raise ManifestError(f"{label} needs graph=")
    elif app is not None:
        raise ManifestError(f"{label} takes a graph or an app, not both")

    session = _default_session(kind)
    if kind in STREAM_KINDS and max_inflight is None:
        raise ManifestError(
            f"{label} is a {kind} listener and must set max_inflight= — "
            f"a stream transport needs a bound to push back against"
        )
    if max_inflight is not None and (not isinstance(max_inflight, int) or max_inflight < 1):
        raise ManifestError(
            f"{label} has max_inflight={max_inflight!r}; expected a positive integer"
        )

    variants_out: Dict[str, Dict[str, Any]] = {}
    for v_name, bind in (variants or {}).items():
        if not isinstance(bind, Mapping):
            raise ManifestError(f"{label} variant {v_name!r} must be a mapping of parameters")
        variants_out[str(v_name)] = dict(bind)
    check_resume(resume, kind, variants_out, label)

    opts: Dict[str, Any] = {**listener.options, **dict(options)}
    if concurrency is not None:
        opts["concurrency"] = int(concurrency)
    # None inherits the application's consumers; [] says "trace nothing"
    if trace is not None:
        opts["trace"] = list(trace)
    if key_ops:
        opts["key_ops"] = [str(k) for k in key_ops]
    if playground is not None:
        opts["playground"] = playground
    if replay:
        opts["replay"] = True
    if input is not None:
        if not (isinstance(input, str) and input):
            raise ManifestError(f"{label}: input= is the name of a graph parameter")
        opts["input"] = input
    if trace_id is not None:
        if not (isinstance(trace_id, str) and trace_id):
            raise ManifestError(f"{label}: trace_id= is the name of a graph parameter")
        opts["trace_id"] = trace_id
    if body is not None:
        if kind in STREAM_KINDS or kind == "asgi":
            raise ManifestError(f"{label}: body= is for a graph's one-shot door, not a {kind}")
        if input is not None:
            raise ManifestError(f"{label}: body= and input= both say what the body is; pick one")
        if on_session is not None:
            raise ManifestError(f"{label}: body= and on_session both build the inputs; pick one")
        if callable(body):
            try:
                body_contract(body, f"{label} body=")
            except TypeError as exc:
                raise ManifestError(str(exc)) from None
        opts["body"] = body

    spec = ServeSpec(
        name=name,
        kind=kind,
        graph=graph if graph is not None else "",
        path=listener.path,
        method=listener.method,
        host=listener.host,
        port=int(listener.port),
        session=session,
        max_inflight=max_inflight,
        on_session=on_session,
        on_close=on_close,
        app=app,
        resume=resume,
        description=description,
        options=opts,
        variants=variants_out,
        workers=listener.workers,
        on_startup=tuple(on_startup),
        trace_own=tuple(trace) if trace is not None else None,
        trace_from="service" if trace is not None else "default",
    )
    if _current_operon.get() is not None:
        # made while an `@operon` is built: an entry of that project
        from .tree import register

        register(spec)
    return spec


_WARNED_HOOKS: set = set()

_HOOK_MOVES = {
    "on_session": "the graph's parameters are the connection's data (its query, bound and "
    "refused by the door), and its first op opens what a run needs",
    "on_close": "`END >> op` in the graph runs once however the run ended",
    "session": "a websocket is one run per connection, an http door one per request",
}


def _warn_hooks(label: str, **given: Any) -> None:
    """``on_session`` and ``on_close``: deprecated, removed in 2.0. Warned
    once per name per process; they still work until then."""
    import warnings

    for name, value in given.items():
        if value is None or name in _WARNED_HOOKS:
            continue
        _WARNED_HOOKS.add(name)
        message = (
            f"{label}: {name}= is deprecated and removed in operonx 2.0 — {_HOOK_MOVES[name]}."
        )
        warnings.warn(message, DeprecationWarning, stacklevel=3)
        LOGGER.warning(message)


def _refuse_moved(options: Mapping[str, Any], label: str) -> None:
    """What moved out of the service, named where it went."""
    if "inputs" in options:
        raise ManifestError(
            f"{label}: inputs= is gone — the graph's own runtime parameters are the "
            "door's contract; on_session's RunRequest.inputs is checked against them"
        )
    doors = [k for k in ("ingress", "egress") if k in options]
    if doors:
        raise ManifestError(
            f"{label}: {'/'.join(doors)}= is gone — a door op says what it is itself: "
            '@op(door="ingress") / @op(door="egress")'
        )


def ref_name(value: Union[str, Any]) -> str:
    """How an object is written down: ``module:qualname`` for a function,
    class or graph; ``Type('name')`` for an instance that has a name (a
    loaded agent record); ``Type`` for any other instance; a string is
    already a reference and a scalar is itself."""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)) or value is None:
        return repr(value)
    qual = getattr(value, "__qualname__", None) or getattr(value, "__name__", None)
    module = getattr(value, "__module__", None)
    if (
        isinstance(qual, str)
        and module
        and not isinstance(getattr(type(value), "__qualname__", None), type(None))
        and (callable(value) or isinstance(value, type))
    ):
        return f"{module}:{qual}"
    name = getattr(value, "name", None)
    if isinstance(name, str) and name:
        return f"{type(value).__name__}({name!r})"
    return type(value).__name__


# ── what `Application(...)` delegates to ────────────────────────────────

#: What a project sets beside its entries, and its default: the options of an
#: ``Application`` and of the root ``@operon``, listed here only.
#:
#: - ``on_startup``: hooks run in every worker process before it accepts;
#: - ``middleware``: ASGI middleware around each listener, outermost first;
#: - ``root``: the project folder (the nearest ``operonx.toml`` when absent);
#: - ``src``: the folders put on ``sys.path``;
#: - ``resources``: the resources overlay, under the root;
#: - ``description``: one sentence;
#: - ``trace``: the consumers a run traces to (``[]``: none).
_OPTIONS: Dict[str, Any] = {
    "on_startup": (),
    "middleware": (),
    "root": None,
    "src": ("src", "."),
    "resources": "resources.yaml",
    "description": "",
    "trace": None,
}


def options_of(given: Dict[str, Any], label: str) -> Dict[str, Any]:
    """*given* checked against :data:`_OPTIONS`, with the defaults of the rest."""
    unknown = sorted(set(given) - set(_OPTIONS))
    if unknown:
        raise TypeError(
            f"{label}: {', '.join(unknown)} is not an option of the project; the options are "
            f"{', '.join(_OPTIONS)}"
        )
    return {**_OPTIONS, **given}


def project_root(start: Path) -> Path:
    """The nearest directory at or above *start* holding ``operonx.toml``,
    else *start* itself: where relative paths of a Python-declared
    application resolve."""
    for candidate in (start, *start.parents):
        if (candidate / "operonx.toml").is_file():
            return candidate
    return start


def manifest_from(
    name: str,
    *,
    services: Sequence[ServeSpec],
    root: Path,
    on_startup: Sequence[Any] = (),
    src: Sequence[str] = ("src", "."),
    resources: Optional[str] = "resources.yaml",
    description: str = "",
    trace: Optional[Sequence[Any]] = None,
    jobs: Sequence[Any] = (),
    middleware: Sequence[Any] = (),
) -> Any:
    """The :class:`Manifest` a Python declaration amounts to — the same
    record ``operonx.toml`` parses to, so nothing downstream knows which
    way the application came. A scheduled job adds its clock
    (:func:`job_clock`), served beside the services on its port."""
    from .manifest import Manifest, _reject_duplicates, with_default_trace

    specs = tuple(services)
    for spec in specs:
        if not isinstance(spec, ServeSpec):
            raise ManifestError(f"services= takes Service(...) entries, got {type(spec).__name__}")
    specs += tuple(job_clock(j) for j in jobs if getattr(j, "schedule", None) is not None)
    _reject_duplicates(specs, f"Application({name!r})")
    overlay = resources if resources and (root / resources).is_file() else None
    project: Dict[str, Any] = {"name": name, "description": description}
    if trace is not None:
        project["trace"] = list(trace)
        specs = with_default_trace(specs, project["trace"])
    # The project's `[tracing]` is the file's, however the application is
    # started: declared here, `Application.load`, or `operonx serve` — so a
    # run traces to one place, not to whichever way it came in.
    tracing = _file_tracing(root)
    if tracing is not None:
        from .tracing import check_names, settle_serves

        where = str(root / MANIFEST_FILENAME)
        check_names(tracing, where, specs, _job_names(jobs))
        specs = settle_serves(specs, project.get("trace"), tracing)
    return Manifest(
        project=project,
        serves=specs,
        graphs=(),
        fixtures={},
        resources_overlay=overlay,
        source=None,
        on_startup=tuple(on_startup),
        middleware=tuple(middleware),
        src=tuple(src),
        base=root,
        tracing=tracing,
    )


def _file_tracing(root: Path) -> Any:
    """The ``[tracing]`` of the ``operonx.toml`` at *root*, or ``None``
    when there is no file or it has no such table."""
    from .manifest import _toml
    from .tracing import parse_tracing

    path = root / MANIFEST_FILENAME
    if not path.is_file():
        return None
    try:
        raw = _toml.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ManifestError(f"{path}: not valid TOML — {exc}") from exc
    return parse_tracing(raw.get("tracing"), str(path))


def _doors_of(s: ServeSpec) -> Optional[bool]:
    """Whether the service's graph has an ingress door; ``None`` for an
    asgi app, or a graph named as ``module:attr`` (describing imports
    nothing)."""
    if not s.graph or isinstance(s.graph, str):
        return None
    from operonx.app.doors import has_doors

    try:
        return has_doors(s.graph)
    except Exception:  # noqa: BLE001 — a description never fails on its graph
        return None


def describe_service(s: ServeSpec) -> Dict[str, Any]:
    return {
        "name": s.name,
        "kind": s.kind,
        "path": s.path,
        "host": s.host,
        "port": s.port,
        "session": s.session,
        "graph": ref_name(s.graph) if s.graph else None,
        # a scheduled job's clock: the job its ticks run
        "job": s.options["job"].name if s.options.get("job") is not None else None,
        # with doors, items come through `ingress` and `egress` answers;
        # without, the caller's data fills the graph's parameters
        "doors": _doors_of(s),
        "variants": list(s.variants),
        "workers": s.workers,
        "on_startup": [ref_name(h) for h in s.on_startup],
        "on_session": ref_name(s.on_session) if s.on_session else None,
        "on_close": ref_name(s.on_close) if s.on_close else None,
        "app": ref_name(s.app) if s.app else None,
        "resume": ref_name(s.resume) if s.resume else None,
        "description": s.description,
        "key_ops": list(s.options.get("key_ops") or []),
        "playground": ref_name(s.options["playground"]) if s.options.get("playground") else None,
        "replay": bool(s.options.get("replay")),
        "input": s.options.get("input"),
        # what its runs are traced to, and which level of the precedence
        # said so (`operonx.app.tracing`): what an operator checks first
        "sinks": [sink_name(x) for x in s.options.get("trace") or []],
        "sinks_from": None if s.kind == "asgi" else s.trace_from,
    }


def describe_job(job: Any, manifest: Any = None) -> Dict[str, Any]:
    """A `Job` (or `Eval`) as plain data, for ``--list`` and the studio;
    with the application's *manifest*, the sinks it will use as
    ``[tracing]`` and the application's default decide."""
    trace, tracing = _app_tracing(manifest)
    d = job.describe()
    if job.steps is not None:
        sinks, source = _job_sinks(job.name, None, trace, tracing)
    else:
        sinks, source = _job_sinks(job.name, _declared_trace(job), trace, tracing)
    return {
        **(
            {k: d.get(k) for k in ("dataset", "evaluators", "threshold")}
            if d.get("kind") == "eval"
            else {}
        ),
        "name": job.name,
        "kind": d.get("kind") or "job",
        "graph": d.get("graph"),
        "steps": d.get("steps"),
        "items": d.get("items"),
        "key": d.get("key"),
        "reduce": d.get("reduce"),
        "description": d.get("description") or "",
        "sinks": sinks,
        "sinks_from": source,
        **({"schedule": d["schedule"]} if d.get("schedule") else {}),
    }


def job_clock(job: Any) -> ServeSpec:
    """A scheduled job as the endpoint that runs its clock: a ``schedule``
    door named after the job, on the schedule's port, whose ticks run the
    job instead of a graph (``options["job"]``). Served, listed and grouped
    onto its port like any other door."""
    listener = job.schedule
    return ServeSpec(
        name=job.name,
        kind="schedule",
        # no route; named per job so two jobs on one clock time do not collide
        path=f"/__schedule__/job/{job.name}",
        method=listener.method,
        host=listener.host,
        port=int(listener.port),
        session="per_request",
        description=job.description or f"runs job {job.name!r} on its schedule",
        options={**listener.options, "job": job},
        workers=listener.workers,
    )


def _app_tracing(manifest: Any) -> tuple:
    """The application's default consumers and its ``[tracing]``."""
    if manifest is None:
        return None, None
    return manifest.project.get("trace"), getattr(manifest, "tracing", None)


def _declared_trace(job: Any) -> Optional[Sequence[Any]]:
    """What the job itself said, before any application default reached it."""
    return job._trace_own if hasattr(job, "_trace_own") else getattr(job, "trace", None)


def _job_sinks(
    name: str,
    own: Optional[Sequence[Any]],
    trace: Optional[Sequence[Any]],
    tracing: Any,
    runbook: Optional[str] = None,
) -> tuple:
    """``(names, level)`` of the sinks a job uses — the built-in default
    being the local consumer, so a job is never untraced by omission."""
    from .tracing import LOCAL, job_override, pick

    sinks, source = pick(
        overrides=job_override(tracing, name, runbook),
        own=own,
        own_label="job",
        tracing=tracing,
        app=trace,
    )
    return ([LOCAL] if sinks is None else [sink_name(x) for x in sinks]), source


def load_declared(manifest: Any) -> Any:
    """The `Application` an ``operonx.toml`` points at with ``[project]
    app = "module:APP"``, carrying the file's own root, import roots and
    resources overlay. The file is where the project is found; the object
    is what it declares. An ``@operon`` function is built into one here,
    once (``operonx.app.tree``)."""
    from dataclasses import replace

    from .serve.registry import load_object

    obj = load_object(manifest.app_entry, field="[project] app")
    from .application import Application
    from .tree import _Operon

    if isinstance(obj, _Operon):
        obj = obj._application()
    if not isinstance(obj, Application):
        raise ManifestError(
            f"[project] app {manifest.app_entry!r} is a {type(obj).__name__}, not an Application"
        )
    # The object's values win, except an empty one — its default description
    # must not blank the file's. `trace` is there only when the object gave
    # one, and then `[]` is a choice ("trace nothing"), not an empty default.
    mine = {k: v for k, v in obj.manifest.project.items() if v or k == "trace"}
    project = {**manifest.project, **mine}
    from .manifest import settle_durable, settle_retry
    from .tracing import check_names, settle_serves

    # `[tracing]` lives only in the file. Its names are checked against
    # what the object declares; the steps of a job of steps count as jobs.
    where = str(manifest.source) if manifest.source else "<manifest>"
    tracing = manifest.tracing
    check_names(tracing, where, obj.manifest.serves, _job_names((obj._jobs or {}).values()))

    obj.manifest = replace(
        obj.manifest,
        project=project,
        # `[project] trace` and `[tracing]` in the file reach services the
        # object left without their own; recomputed from what each service
        # declared, so the object's default does not pass for its own
        serves=settle_durable(
            settle_retry(
                settle_serves(obj.manifest.serves, project.get("trace"), tracing), manifest.retry
            ),
            manifest.durable,
        ),
        tracing=tracing,
        retry=manifest.retry,
        durable=manifest.durable,
        source=manifest.source,
        src=manifest.src,
        graphs=obj.manifest.graphs or manifest.graphs,
        fixtures={**manifest.fixtures, **obj.manifest.fixtures},
        resources_overlay=obj.manifest.resources_overlay or manifest.resources_overlay,
        # `[project] middleware` / `on_startup` in the file reach the object's
        # services when the object declares none (a service is declared in
        # Python only since operonx 2, so the file's keys apply here)
        middleware=obj.manifest.middleware or manifest.middleware,
        on_startup=obj.manifest.on_startup or manifest.on_startup,
        jobs_dir=manifest.jobs_dir,
        reviews=manifest.reviews,
    )
    obj._bootstrapped = False  # the file's roots may differ from the object's guess
    return obj


def graph_refs(manifest: Any, jobs: Any = ()) -> list:
    """Every graph the manifest names, once each, as
    ``(name, entry, used_by, bind, graph_object)`` — the ``[[graph]]``
    blocks, then whatever services and *jobs* point at (a door's ``resume``
    graph too, a job's steps'); a door with variants contributes one per
    variant, and a job running that graph adds nothing beside them."""
    by_entry: Dict[str, Any] = {}
    variants: list = []
    for g in manifest.graphs:
        by_entry.setdefault(g.entry, [g.name, [], None])
    for s in manifest.serves:
        if not s.graph:
            continue
        entry = ref_name(s.graph)
        base = entry.rpartition(":")[2]
        if s.variants:
            for v, bind in s.variants.items():
                variants.append((f"{base}[{v}]", entry, (f"serve:{s.name}",), dict(bind), s.graph))
        else:
            by_entry.setdefault(entry, [base, [], s.graph])[1].append(f"serve:{s.name}")
        if s.resume:
            # the door's resume route runs a graph of its own (or the same one)
            entry = ref_name(s.resume)
            by_entry.setdefault(entry, [entry.rpartition(":")[2], [], s.resume])[1].append(
                f"serve:{s.name}.resume"
            )
    varied = {entry for _name, entry, *_ in variants}
    todo = list(jobs)
    while todo:
        job = todo.pop(0)
        todo += list(getattr(job, "steps", None) or [])
        graph = getattr(job, "graph", None)
        if graph is None or ref_name(graph) in varied:
            continue
        entry = ref_name(graph)
        obj = None if isinstance(graph, str) else graph
        by_entry.setdefault(entry, [entry.rpartition(":")[2], [], obj])[1].append(f"job:{job.name}")
    plain = [(n, e, tuple(u), {}, obj) for e, (n, u, obj) in by_entry.items()]
    return plain + variants


def settle_jobs(jobs: Dict[str, Any], manifest: Any, root: Path) -> Dict[str, Any]:
    """An application's jobs, each tracing where `operonx.app.tracing`
    says: ``[tracing.jobs.<name>]``, its own consumers, ``[tracing] sinks``,
    the application's (``trace=`` / ``[project] trace``), else locally —
    and recording under the project unless it names its own folder, which
    is the resource ``runs:<name>`` from then on.
    Idempotent: each job's own choice is kept aside the first time."""
    tracing = getattr(manifest, "tracing", None)
    if tracing is not None:
        from .tracing import check_names

        where = str(manifest.source) if manifest.source else "<manifest>"
        check_names(tracing, where, None, _job_names(jobs.values()))
    trace = manifest.project.get("trace")
    retry = getattr(manifest, "retry", None)
    durable = getattr(manifest, "durable", None)
    journal = durable.open(root) if durable is not None else None
    for job in jobs.values():
        inherit_trace(job, trace, tracing)
        _place(job, root, getattr(manifest, "jobs_dir", None))
        _op_retry(job, retry)
        _journal(job, journal, durable)
    from .jobs.runs import register_records

    register_records(jobs.values())  # `runs:<job>`: each one's record folder
    return jobs


def _journal(job: Any, journal: Any, durable: Any) -> None:
    """``[durable]``: the journal a job (and each step) runs its items in."""
    job.journal = journal
    job.durability = durable.durability if durable is not None else "async"
    for step in job.steps or ():
        _journal(step, journal, durable)


def _op_retry(job: Any, retry: Any) -> None:
    """``[retry]``: the default retry of the ops a job (and each step) runs.
    Not the job's own ``retry=``, which runs a failed item again."""
    job.op_retry = retry
    for step in job.steps or ():
        _op_retry(step, retry)


def _place(job: Any, root: Path, jobs_dir: Optional[str]) -> None:
    """A job (and each step) with no ``record_dir`` records under the
    project: its kind's folder (``.operonx/jobs``, ``evals``, ``online``),
    a plain job's being ``[jobs] dir`` when the file sets one."""
    if job.record_dir is None:
        plain = type(job).folder == ".operonx/jobs"
        job.record_dir = root / (jobs_dir if plain and jobs_dir else job.folder)
    for step in job.steps or ():
        _place(step, root, jobs_dir)


def _job_names(jobs: Any) -> list:
    """Every job a ``[tracing.jobs.<name>]`` may name: the application's,
    and the steps of each job of steps."""
    out = []
    for job in jobs:
        out.append(job.name)
        if job.steps is not None:
            out.extend(_job_names(job.steps))
    return out


def inherit_trace(
    job: Any,
    trace: Optional[Sequence[Any]],
    tracing: Any = None,
    parent: Optional[str] = None,
) -> None:
    """A job that names no consumers takes ``[tracing] sinks``, else the
    application's; with none there either, it records locally
    (``.operonx/runs``). A job's item records point at traces — a job
    that silently recorded none left every one of those links pointing
    nowhere — so a job is never untraced by omission. ``trace=[]`` on the
    job is the explicit way to trace nothing; ``[tracing.jobs.<name>]``
    overrides it. A job of steps passes all of this to each step, its own
    ``[tracing.jobs.<name>]`` included."""
    from .tracing import job_override, pick

    if job.steps is not None:
        for step in job.steps:
            inherit_trace(step, trace, tracing, parent=job.name)
        return
    if not hasattr(job, "_trace_own"):
        # what the job declared, kept before an inherited list
        # replaces `trace` and could pass for its own next time
        job._trace_own = getattr(job, "trace", None)
    sinks, source = pick(
        overrides=job_override(tracing, job.name, parent),
        own=job._trace_own,
        own_label="job",
        tracing=tracing,
        app=trace,
    )
    job.trace = default_consumers() if sinks is None else sinks
    job._trace_from = source


def default_consumers() -> list:
    """What a job traces to when nothing says otherwise: the local
    consumer, filed by origin under ``<project>/.operonx/runs``."""
    from operonx.telemetry.consumers.local import LocalConsumer

    return [LocalConsumer()]
