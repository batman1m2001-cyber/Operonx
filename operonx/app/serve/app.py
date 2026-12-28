"""A manifest, turned into running servers.

This is the hop `operonx.toml` described and nothing performed: uvicorn
calls an ASGI route, the route mints a run. Written once here so that no
project writes it again — the callbot's copy is 437 lines.

Endpoints group onto listeners by ``(host, port)``, so two services
naming the same port share one server without the manifest needing a
second concept for it.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

from operonx.app.declare import ref_name
from operonx.app.doors import RESERVED_QUERY
from operonx.app.manifest import (
    _ENTRY_RE,
    CODEC_KINDS,
    STREAM_KINDS,
    Manifest,
    ManifestError,
    ServeSpec,
    door_codec,
)
from operonx.core.loggings import LOGGER

from .asgi import DoorDecodeError, HttpTransport, WebSocketTransport, decode_payload
from .protocol import RunRequest
from .registry import load_object, resolve_ref, resolve_transport
from .runner import ServeRunner, body_of

__all__ = [
    "build_app",
    "build_apps",
    "compile_graph",
    "engine_for",
    "engines_for",
    "serve_manifest",
]


def compile_graph(
    entry: Any,
    *,
    bind: Optional[Dict[str, Any]] = None,
    trace: Any = None,
    concurrency: Optional[int] = None,
    retry: Any = None,
    durable: Any = None,
    where: str = "graph",
) -> Any:
    """An ``ExecOp`` from a ``module:attr`` entry point, the way anything
    declared in the manifest is compiled.

    Every parameter of the graph factory becomes a runtime input port. A
    graph compiled without declaring them keeps the literal defaults it
    was built with, which is the failure mode where a deep op holds
    ``None`` forever and every call fails on it.

    With ``bind`` — a variant of one door — the named parameters of the
    ``@graph`` are fixed at build time and the rest stay runtime inputs.
    Each bound value that reads as ``module:attr`` is loaded; anything
    else is a literal; the decorator passes a static value into the body
    as-is. A plain function that builds and returns a graph is refused:
    graphs are defined at module level (guide 05).
    """
    from operonx.core import ExecOp
    from operonx.core.ops.graph import GraphOp

    graph_fn = resolve_ref(entry, field=f"{where} graph")
    entry = ref_name(entry)
    if isinstance(graph_fn, (ExecOp, GraphOp)):
        # handed over built (`JobOp(graph=ExecOp(g, params={...}))`): compiled as it is, and
        # given the project's settings it was not given itself, as a job does
        if bind:
            raise TypeError(
                f"{where} graph {entry!r} is built already; variants bind a @graph's own "
                f"parameters {sorted(bind)}: hand over the @graph itself"
            )
        from operonx.core.engine import _ingress_of

        engine = graph_fn if isinstance(graph_fn, ExecOp) else ExecOp(graph_fn)
        live = _ingress_of(engine.graph) is not None  # a door's graph is never resumed
        journal = durable.open() if durable is not None and not live else None
        engine._take_project_settings(
            list(trace) if isinstance(trace, (list, tuple)) else ([str(trace)] if trace else None),
            retry,
            journal,
            durable.durability if durable is not None else "async",
        )
        if concurrency:
            engine.graph.concurrency = int(concurrency)
        return engine
    bound: Dict[str, Any] = {}
    if bind:
        if not getattr(graph_fn, "_operonx_graph", False):
            raise TypeError(
                f"{where} graph {entry!r} is a plain function; variants bind a @graph's own "
                f"parameters {sorted(bind)}. Define the @graph at module level with them as "
                "parameters, not built inside a function (operonx guide 05)."
            )
        bound = _resolve_bind(bind, where)
    # `ExecOp(...)` on something that is not a graph fails as
    # `AttributeError: 'str' object has no attribute 'name'`, which names
    # neither the manifest entry nor what was actually wrong.
    if not hasattr(graph_fn, "name") and not callable(graph_fn):
        raise TypeError(
            f"{where} graph {entry!r} resolved to a "
            f"{type(graph_fn).__name__}, which is not a @graph"
        )
    try:
        signature = inspect.signature(graph_fn).parameters
    except (TypeError, ValueError):
        signature = {}
    params = {name: None for name in signature}
    defaults = {
        name: p.default for name, p in signature.items() if p.default is not inspect.Parameter.empty
    }
    unknown = set(bound) - set(params)
    if unknown:
        raise TypeError(
            f"{where} graph {entry!r} has no parameter {sorted(unknown)}; "
            f"it takes {sorted(params) or 'none'}"
        )
    params.update(bound)
    runtime = tuple(name for name in params if name not in bound)

    kwargs = {}
    if params:
        kwargs["params"] = params
    if trace:
        kwargs["trace"] = list(trace) if isinstance(trace, (list, tuple)) else [str(trace)]
    if retry is not None:
        kwargs["retry"] = retry

    if getattr(graph_fn, "_operonx_graph", False):
        # Named after the graph, explicitly: built inside `ExecOp(...)` it
        # took the name of the local below, and every service run was
        # called `engine`.
        # (`configure`, so a graph with an input called `name` still gets it)
        graph_fn = graph_fn.configure(name=graph_fn.__name__)(**params)
        kwargs.pop("params", None)
    if durable is not None:
        from operonx.core.engine import _ingress_of

        # a graph that reads through a door is served live, never resumed
        # (and a factory's graph is not known until it is built: none)
        if hasattr(graph_fn, "_ops") and _ingress_of(graph_fn) is None:
            kwargs["journal"] = durable.open()
            kwargs["durability"] = durable.durability
    engine = ExecOp(graph_fn, **kwargs)
    if concurrency:
        engine.graph.concurrency = int(concurrency)
    # What a door's run takes: the graph's signature is the door's contract.
    engine.inputs_expected = runtime
    # What a doorless door fills a parameter with when the caller leaves it
    # out: the @graph's own default (`operonx.app.doors.serve_inputs`).
    engine.inputs_defaults = {k: v for k, v in defaults.items() if k in runtime}
    return engine


def _warn_doorless_stream(spec: ServeSpec, engines: Dict[str, Any]) -> None:
    """A stream door's graph should read its items through an ingress door:
    a stream has many items over the run's lifetime, and a graph's
    parameters take one set. Such a graph runs as it always has — once per
    connection, reading nothing — with a warning; refused from 2.0."""
    from operonx.app.doors import has_doors

    for key, engine in engines.items():
        if not has_doors(engine):
            LOGGER.warning(
                f"[serve:{key}] a {spec.kind} listener whose graph {ref_name(spec.graph)} has "
                "no ingress op: it runs once per connection and reads none of its items. "
                "Read them with `ingress()` and answer with `egress()`; a graph without "
                "doors belongs on http, webhook or schedule. Refused from operonx 2.0."
            )


def _resolve_bind(bind: Dict[str, Any], where: str) -> Dict[str, Any]:
    """A variant's values: ``module:attr`` loaded, the rest literal."""
    return {
        name: load_object(value, field=f"{where} bind.{name}")
        if isinstance(value, str) and _ENTRY_RE.match(value)
        else value
        for name, value in bind.items()
    }


def engine_for(spec: ServeSpec, variant: Optional[str] = None) -> Any:
    """Compile the graph a service names — one of its variants,
    when it declares them.

    `trace`, `concurrency` and `retry` (the project's ``[retry]``, see
    `manifest.settle_retry`) ride in the spec's free-form options. They
    are engine settings rather than transport settings, but they have to
    be declarable: a manifest that boots the graph and silently drops its
    trace consumers would take a project's observability away as the
    price of adopting the serve layer.
    """
    where = f"service {spec.name!r}"
    bind = None
    if variant is not None:
        bind = spec.variants[variant]
        where = f"{where} variant {variant!r}"
    return compile_graph(
        spec.graph,
        bind=bind,
        trace=spec.options.get("trace"),
        concurrency=spec.options.get("concurrency"),
        retry=spec.options.get("retry"),
        durable=spec.options.get("durable"),
        where=where,
    )


def engines_for(spec: ServeSpec, have: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Every engine a door needs, keyed the way `build_app` keeps them:
    the spec's name, or ``name/variant`` for each declared variant.
    Engines already in ``have`` are reused. Checked as they are built:
    no parameter takes a name the door reads itself, and ``key_ops``
    names ops the graph has."""
    have = have or {}
    if not spec.variants:
        key = spec.name
        out = {key: have.get(key) or engine_for(spec)}
    else:
        out = {}
        for variant in spec.variants:
            key = f"{spec.name}/{variant}"
            out[key] = have.get(key) or engine_for(spec, variant)
    for key, engine in out.items():
        _check_served_engine(spec, key, engine)
    return out


#: Names a door reads from the query itself, so no served graph's
#: parameter may take one: it would silently never bind on some door.
RESERVED_PARAMS = (*RESERVED_QUERY, "variant")


def _check_served_engine(spec: ServeSpec, key: str, engine: Any) -> None:
    params = list(getattr(engine, "inputs_expected", None) or ())
    taken = [p for p in params if p in RESERVED_PARAMS]
    if taken:
        raise ManifestError(
            f"[serve:{key}] graph {ref_name(spec.graph)} has a parameter named "
            f"{taken[0]!r}, which a door reads itself ({', '.join(RESERVED_PARAMS)}). "
            "Rename the parameter."
        )
    field = spec.options.get("trace_id")
    if field and field not in params:
        raise ManifestError(
            f"[serve:{key}] trace_id={field!r}, but graph {ref_name(spec.graph)} takes "
            f"{params or 'no parameters'}"
        )
    if field and field in (getattr(engine, "inputs_defaults", None) or {}):
        raise ManifestError(
            f"[serve:{key}] trace_id={field!r} names a parameter with a default; a run id "
            "comes from every caller, so the parameter must be required"
        )
    _check_body(spec, key, engine, params)
    key_ops = list(spec.options.get("key_ops") or ())
    if key_ops:
        names = _op_names(engine.graph)
        unknown = [k for k in key_ops if k not in names]
        if unknown:
            raise ManifestError(
                f"[serve:{key}] key_ops names {unknown}, which graph "
                f"{ref_name(spec.graph)} has no op called; its ops are {sorted(names)}"
            )


def _check_body(spec: ServeSpec, key: str, engine: Any, params: list) -> None:
    """``body=`` fits the graph: each field it takes is a parameter this route
    leaves free (not one its variant binds), and each parameter it leaves out
    has a default — at build, not on the first request."""
    contract = body_of(spec)
    if contract is None:
        return
    from operonx.app.doors import has_doors

    names, defaults = contract
    graph = ref_name(spec.graph)
    if has_doors(engine):
        raise ManifestError(
            f"[serve:{key}] body= is for a graph without doors; {graph} reads through one"
        )
    unknown = [n for n in names if n not in params]
    if unknown:
        raise ManifestError(
            f"[serve:{key}] body= takes {unknown[0]!r}, which graph {graph} leaves no "
            f"parameter for (it takes {params or 'nothing'} here)"
        )
    have = getattr(engine, "inputs_defaults", None) or {}
    unfilled = [p for p in params if p not in names and p not in have]
    if unfilled:
        raise ManifestError(
            f"[serve:{key}] graph {graph} needs {unfilled[0]!r}, which body= does not take "
            "and which has no default; add it to body= or give the graph a default"
        )
    field = spec.options.get("trace_id")
    if field and (field not in names or field in defaults):
        raise ManifestError(f"[serve:{key}] trace_id={field!r} must be a required field of body=")


def _op_names(graph: Any) -> set:
    """Every op name in *graph*, nested graphs and loops included."""
    names: set = set()
    stack = [graph]
    while stack:
        g = stack.pop()
        for name, child in (getattr(g, "_ops", None) or {}).items():
            names.add(name)
            if getattr(child, "_ops", None):
                stack.append(child)
    return names


def _meta_from_request(request: Any) -> Dict[str, Any]:
    return {
        "query": dict(request.query_params),
        "headers": dict(request.headers),
        "path": str(request.url.path),
        "client": getattr(request.client, "host", None),
    }


def build_app(
    specs: Tuple[ServeSpec, ...],
    engines: Optional[Dict[str, Any]] = None,
    on_startup: Tuple[Any, ...] = (),
    startup: bool = True,
    middleware: Tuple[Any, ...] = (),
) -> Any:
    """One ASGI app carrying every endpoint bound to a single listener.

    `on_startup` hooks run once, before any endpoint accepts, because
    warming a model after the first caller has arrived is the same as not
    warming it. `middleware` wraps the whole listener, outermost first —
    the services' routes, a mounted app and `/healthz` alike — each entry
    called ``entry(app=app)`` (Starlette's convention).
    """
    try:
        from starlette.applications import Starlette
        from starlette.middleware import Middleware
        from starlette.responses import JSONResponse
        from starlette.routing import Mount, Route, WebSocketRoute
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "the built-in http/websocket transports need the serve extra: "
            'pip install "operonx[serve]"'
        ) from exc

    from operonx.app.manifest import check_transient
    from operonx.app.tracing import check_sinks

    # A door's resume route is a door of its own (`ServeSpec.resume_spec`):
    # its own engine, runner and runs, filed under `<name>.resume`.
    specs = tuple(x for spec in specs for x in (spec, spec.resume_spec()) if x is not None)
    # before any engine is compiled: a missing sink named with the level
    # that chose it, not a KeyError from inside the first `ExecOp(...)`
    check_sinks("serve", specs)
    check_transient()
    engines = dict(engines or {})
    routes: List[Any] = []
    runners: List[Any] = []  # a ServeRunner per door, a JobClock per scheduled job

    for spec in specs:
        if spec.kind == "asgi":
            # Health, CRUD, admin — not a graph, and operonx must never
            # pretend it is one. The manifest still describes it, so the
            # whole product is in one file.
            routes.append(
                Mount(spec.path, app=resolve_ref(spec.app, field=f"service {spec.name!r} app"))
            )
            LOGGER.info(f"[serve:{spec.name}] mounted {ref_name(spec.app)} at {spec.path}")
            continue

        if spec.options.get("job") is not None:
            # a scheduled job: its ticks run the job, not a graph
            from .triggers import JobClock

            runners.append(JobClock(spec))
            continue

        if spec.kind in CODEC_KINDS:
            door_codec(spec)  # an unknown codec fails the build, not the first request
        built = engines_for(spec, engines)
        engines.update(built)
        if spec.variants:
            engine = None
            variants = {k.partition("/")[2]: e for k, e in built.items()}
        else:
            engine = built[spec.name]
            variants = None

        if spec.kind == "http":
            transport = HttpTransport(spec)
            routes.append(
                Route(
                    spec.path, _http_endpoint(spec, transport, JSONResponse), methods=[spec.method]
                )
            )
        elif spec.kind == "websocket":
            transport = WebSocketTransport(spec)
            routes.append(WebSocketRoute(spec.path, _ws_endpoint(spec, transport)))
        elif spec.kind == "webhook":
            from .triggers import WebhookTransport

            transport = WebhookTransport(spec)
            routes.append(
                Route(spec.path, _webhook_endpoint(spec, transport, JSONResponse), methods=["POST"])
            )
        else:
            # A project's own transport. It does not get an ASGI route —
            # it accepts its own connections — so the runner drives it and
            # this app simply carries the lifespan.
            transport = resolve_transport(spec.kind)(spec)

        if spec.kind in STREAM_KINDS:
            _warn_doorless_stream(spec, built)
        runner = ServeRunner(engine, spec, transport=transport, variants=variants)
        transport.precheck = runner.precheck
        # The websocket route needs to ask the same question the runner
        # would, one step earlier — before the handshake is answered.
        transport.gate = runner._request_for
        runners.append(runner)

    # The application's hooks, then each service's own — once each, in
    # declaration order. A service's hooks run only where it is served.
    hooks: List[Any] = []
    declared = (*on_startup, *(h for spec in specs for h in spec.on_startup)) if startup else ()
    for hook in declared:
        if not any(hook is h or hook == h for h in hooks):
            hooks.append(hook)

    # Lifespan rather than `on_event`: Starlette 1.0 removed the latter.
    # The runners start when the server does and are drained on the way
    # out, so a shutdown lets in-flight runs finish rather than killing
    # them — the same reason a disconnect does not cancel a run.
    @asynccontextmanager
    async def lifespan(_app):
        for hook_ref in hooks:
            hook = resolve_ref(hook_ref, field="on_startup")
            result = hook()
            if inspect.isawaitable(result):
                await result
            LOGGER.info(f"[serve] startup hook done: {ref_name(hook_ref)}")
        tasks = [asyncio.ensure_future(r.run()) for r in runners]
        try:
            yield
        finally:
            for r in runners:
                await r.close()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    # A health route for a load balancer, unless the listener's own code
    # answers it: a service on that path, or a mounted app (its own routes).
    if not any(spec.path == HEALTH_PATH or spec.kind == "asgi" for spec in specs):
        names = [spec.name for spec in specs]

        async def healthz(_request):
            return JSONResponse({"ok": True, "services": names})

        routes.insert(0, Route(HEALTH_PATH, healthz, methods=["GET"]))

    wrap = [Middleware(resolve_ref(m, field="middleware")) for m in middleware]
    app = Starlette(routes=routes, lifespan=lifespan, middleware=wrap)
    app.state.operonx_runners = runners
    app.state.operonx_engines = engines
    return app


#: The route every listener answers ``GET`` on with ``{"ok": true, ...}``.
HEALTH_PATH = "/healthz"

#: The response header naming the run an HTTP reply came from.
TRACE_HEADER = "x-operonx-trace-id"


def _trace_headers(trace_id: Optional[str]) -> Dict[str, str]:
    return {TRACE_HEADER: trace_id} if trace_id else {}


async def _read_body(request: Any, spec: ServeSpec, JSONResponse) -> Tuple[Any, Any]:
    """``(payload, None)``, or ``(None, a 400 response)`` when the door's
    codec cannot read the body — answered before any run is minted."""
    try:
        return decode_payload(await request.body(), door_codec(spec)), None
    except DoorDecodeError as exc:
        LOGGER.info(f"[serve:{spec.name}] refused a request: {exc}")
        return None, JSONResponse({"error": str(exc), "endpoint": spec.name}, status_code=400)


#: The media type a caller accepts to read an http door's run as it happens.
EVENT_STREAM = "text/event-stream"


def wants_stream(request: Any) -> bool:
    """The caller accepts ``text/event-stream``: it reads the run's items as
    server-sent events, one per item, as they are sent."""
    return EVENT_STREAM in request.headers.get("accept", "")


def sse_frame(item: Any, seq: Optional[int] = None) -> str:
    """One item as one server-sent event: its JSON on a ``data:`` line —
    the same encoding a JSON reply gives it — and its number on an ``id:``
    line, which a reader that dropped sends back (``after_seq`` or
    ``Last-Event-ID``) to read on from there."""
    head = f"id: {seq}\n" if seq is not None else ""
    return f"{head}data: {json.dumps(item, ensure_ascii=False, default=str)}\n\n"


def sse_text_frame(item: Any, seq: Optional[int] = None) -> str:
    """One item of an ``sse=True`` door: a string as its text (a line per
    ``data:``, which a reader joins back with newlines), anything else as
    :func:`sse_frame` writes it."""
    if not isinstance(item, str):
        return sse_frame(item, seq)
    if not item:  # a model's last chunk is often empty: no event for it
        return ""
    head = f"id: {seq}\n" if seq is not None else ""
    return head + "".join(f"data: {line}\n" for line in item.split("\n")) + "\n"


#: The last event of an ``sse=True`` door's stream: the run has ended.
SSE_DONE = "event: done\ndata: \n\n"


def _frames_of(spec: ServeSpec):
    """How *spec*'s stream writes an item, and what it writes at the end."""
    if spec.options.get("sse"):
        return sse_text_frame, SSE_DONE
    return sse_frame, ""


def _no_output(spec: ServeSpec, trace_id: Optional[str], JSONResponse):
    # The plan's requirement, and the reason this branch exists: a run
    # that fails must not answer 200 with an empty body. An op exception
    # is recorded on the run (`handle.errors`) and logged rather than
    # raised, so "produced nothing" is what a failure looks like from out
    # here — and for one caller waiting on one request, nothing is a
    # failure. The error text stays in the log and the trace: it is a
    # traceback, and it goes nowhere near a client. The run's id does: it
    # is how the client's report finds the trace (also in
    # `x-operonx-trace-id`, for a client that keeps only the body).
    LOGGER.error(f"[serve:{spec.name}] run produced no output; answering 500")
    body = {"error": "the graph produced no output", "endpoint": spec.name}
    if trace_id:
        body["trace_id"] = trace_id
    return JSONResponse(body, status_code=500, headers=_trace_headers(trace_id))


async def _stream_reply(
    spec: ServeSpec, transport: HttpTransport, payload: Any, meta, JSONResponse
):
    """The run's items as server-sent events, each written as it is sent.

    The response starts with the run's first item, so a run that sends
    nothing is still the 500 a JSON caller gets — never a stream that
    opens and ends empty. A caller that leaves mid-stream does not stop
    the run (a disconnect never does, `operonx.app.serve.protocol`); what
    the run sends after that is dropped and reported as not delivered.
    """
    from starlette.responses import StreamingResponse

    session = transport.open_stream(payload, meta=meta)
    frames = session.follow(0)
    try:
        first = await frames.__anext__()
    except StopAsyncIteration:
        if session.refusal is not None:
            return JSONResponse(
                session.refusal[1],
                status_code=session.refusal[0],
                headers=_trace_headers(session.trace_id),
            )
        return _no_output(spec, session.trace_id, JSONResponse)

    frame, done = _frames_of(spec)

    async def body():
        try:
            yield frame(first[1], first[0])
            async for seq, item in frames:
                yield frame(item, seq)
            if done:
                yield done
        finally:
            await frames.aclose()

    headers = {**_trace_headers(session.trace_id), "cache-control": "no-cache"}
    return StreamingResponse(body(), media_type=EVENT_STREAM, headers=headers)


def _reconnect(spec: ServeSpec, transport: HttpTransport, request: Any, JSONResponse):
    """A stream read again: ``?run_id=R`` with ``after_seq=N`` (or a
    ``Last-Event-ID: N`` header) gives the run's items after the N-th —
    those sent while the reader was away, then the rest as they come."""
    from starlette.responses import StreamingResponse

    run_id = request.query_params["run_id"]
    raw = request.query_params.get("after_seq") or request.headers.get("last-event-id") or "0"
    try:
        after = int(raw)
    except ValueError:
        return JSONResponse({"error": f"after_seq={raw!r} is not a number"}, status_code=400)
    session = transport.stream_of(run_id)
    if session is None:
        return JSONResponse(
            {
                "error": f"no stream of run {run_id!r} here: it ended more than "
                "15 minutes ago, never streamed, or ran on another replica",
                "endpoint": spec.name,
            },
            status_code=404,
        )

    frame, done = _frames_of(spec)

    async def body():
        frames = session.follow(after)
        try:
            async for seq, item in frames:
                yield frame(item, seq)
            if done:
                yield done
        finally:
            await frames.aclose()

    headers = {**_trace_headers(run_id), "cache-control": "no-cache"}
    return StreamingResponse(body(), media_type=EVENT_STREAM, headers=headers)


#: The output an http door's run sets its reply's status code with.
STATUS_KEY = "$status"
#: The output that is the whole body of the reply: a list, a string, any JSON
#: — or bytes, or text with a ``$type``, answered as they are.
BODY_KEY = "$body"
#: A reply that is not JSON: a file served from its path (``"$file"``), the
#: media type of the body or file (``"$type"``), the name it downloads as
#: (``"$name"``), and headers added to the reply (``"$headers"``: a redirect's
#: ``location``).
FILE_KEY, TYPE_KEY, NAME_KEY, HEADERS_KEY = "$file", "$type", "$name", "$headers"
_RAW_KEYS = (FILE_KEY, TYPE_KEY, NAME_KEY, HEADERS_KEY)


def _with_path_params(payload: Any, request: Any, spec: ServeSpec, JSONResponse) -> Tuple[Any, Any]:
    """``http("GET", "/tickets/{id}")``: the path's parameters are inputs of
    the run, beside the body's fields; a name in both is refused."""
    params = dict(request.path_params)
    if not params:
        return payload, None
    if payload is None:
        return params, None
    body: Dict[str, Any] = {"endpoint": spec.name}
    if not isinstance(payload, dict):
        body["error"] = (
            f"a path with parameters takes a JSON object body, not {type(payload).__name__}"
        )
    else:
        both = sorted(set(payload) & set(params))
        if not both:
            return {**payload, **params}, None
        body.update(error=f"{both[0]!r} is in both the path and the body", field=both[0])
    return None, JSONResponse(body, status_code=400)


def _path_params_given(
    meta: Dict[str, Any], request: Any, spec: ServeSpec, JSONResponse
) -> Tuple[Any, Any]:
    """With ``input=``, the body goes whole to that one parameter, so the
    path's parameters cannot ride in it: they fill their own parameters
    beside the query's (``POST /hotfix/{hid}`` with ``input="edit"`` gives
    ``hid`` and ``edit``). A name in both the path and the query is refused."""
    params = dict(request.path_params)
    if not params:
        return meta, None
    query = dict(meta.get("query") or {})
    both = sorted(set(query) & set(params))
    if both:
        body = {
            "endpoint": spec.name,
            "field": both[0],
            "error": f"{both[0]!r} is in both the path and the query",
        }
        return None, JSONResponse(body, status_code=400)
    return {**meta, "query": {**query, **params}}, None


def _reply_status(reply: Any) -> Tuple[Any, int]:
    """A reply carrying ``"$status": 404`` (an op's output) is answered with
    that code, without the key; any other reply is a ``200``. A reply
    carrying ``"$body"`` answers that value alone, any JSON (``GET /tickets``
    → an array), with its ``$status``."""
    if not (isinstance(reply, dict) and (STATUS_KEY in reply or BODY_KEY in reply)):
        return reply, 200
    reply = dict(reply)
    status = reply.pop(STATUS_KEY, 200)
    if BODY_KEY in reply:
        reply = reply[BODY_KEY]
    if isinstance(status, int) and not isinstance(status, bool) and 200 <= status <= 599:
        return reply, status
    LOGGER.error(f"[serve] {STATUS_KEY}={status!r} is not an HTTP status; answering 500")
    return {"error": f"{STATUS_KEY}={status!r} is not an HTTP status"}, 500


def _raw_reply_error(media: Any, name: Any, extra: Any, file: Any) -> Optional[str]:
    if not isinstance(extra, Mapping):
        return f"{HEADERS_KEY} is not a mapping"
    if media is not None and not isinstance(media, str):
        return f"{TYPE_KEY}={media!r} is not a media type"
    if name is not None and not isinstance(name, str):
        return f"{NAME_KEY}={name!r} is not a file name"
    if file is not None and not (isinstance(file, (str, Path)) and Path(file).is_file()):
        return f"{FILE_KEY}={str(file)!r} is not a file"
    return None


def _http_reply(reply: Any, headers: Dict[str, str], JSONResponse) -> Any:
    """The response for a run's reply: JSON, unless it says otherwise —
    ``"$body"`` bytes, or text with a ``"$type"``, answered as they are; a
    ``"$file"`` path served as the file; ``"$name"`` the download's name;
    ``"$headers"`` added. A reply that cannot be answered is a ``500``."""
    raw = isinstance(reply, dict) and (
        any(k in reply for k in _RAW_KEYS) or isinstance(reply.get(BODY_KEY), (bytes, bytearray))
    )
    if not raw:
        body, status = _reply_status(reply)
        return JSONResponse(body, status_code=status, headers=headers)
    from starlette.responses import FileResponse, Response

    reply = dict(reply)
    media, name = reply.pop(TYPE_KEY, None), reply.pop(NAME_KEY, None)
    extra, file = reply.pop(HEADERS_KEY, None) or {}, reply.pop(FILE_KEY, None)
    body, status = _reply_status(reply)
    wrong = _raw_reply_error(media, name, extra, file)
    if wrong is not None:
        LOGGER.error(f"[serve] {wrong}; answering 500")
        return JSONResponse({"error": wrong}, status_code=500, headers=headers)
    headers = {**headers, **{str(k): str(v) for k, v in extra.items()}}
    if file is not None:
        return FileResponse(
            Path(file), status_code=status, media_type=media, filename=name, headers=headers
        )
    if name is not None:
        headers["content-disposition"] = "attachment; filename*=utf-8''" + quote(name)
    if isinstance(body, (bytes, bytearray)):
        return Response(
            bytes(body),
            status_code=status,
            media_type=media or "application/octet-stream",
            headers=headers,
        )
    if isinstance(body, str) and media is not None:
        return Response(body, status_code=status, media_type=media, headers=headers)
    return JSONResponse(body, status_code=status, headers=headers)


def _http_endpoint(spec: ServeSpec, transport: HttpTransport, JSONResponse):
    async def endpoint(request):
        stream = bool(spec.options.get("sse")) or wants_stream(request)
        if stream and "run_id" in request.query_params:
            return _reconnect(spec, transport, request, JSONResponse)
        payload, refusal = await _read_body(request, spec, JSONResponse)
        whole = spec.options.get("input") is not None  # the body is one parameter's, as it came
        if refusal is None and not whole:
            payload, refusal = _with_path_params(payload, request, spec, JSONResponse)
        if refusal is not None:
            return refusal
        meta = _meta_from_request(request)
        if whole:
            meta, refusal = _path_params_given(meta, request, spec, JSONResponse)
            if refusal is not None:
                return refusal
        if stream:
            return await _stream_reply(spec, transport, payload, meta, JSONResponse)

        session = await transport.handle(payload, meta=meta)
        headers = _trace_headers(session.trace_id)

        if session.refusal is not None:
            return JSONResponse(session.refusal[1], status_code=session.refusal[0], headers=headers)
        if not session.replies:
            return _no_output(spec, session.trace_id, JSONResponse)
        return _http_reply(session.reply, headers, JSONResponse)

    return endpoint


def _webhook_endpoint(spec: ServeSpec, transport: Any, JSONResponse):
    async def endpoint(request):
        payload, refusal = await _read_body(request, spec, JSONResponse)
        if refusal is not None:
            return refusal
        from .triggers import Refused

        meta = _meta_from_request(request)
        declared = spec.options.get("trace_id")
        if declared:
            # the run id comes from the declared field, over any ?trace_id=
            query = {k: v for k, v in meta["query"].items() if k != "trace_id"}
            value = payload.get(declared) if isinstance(payload, Mapping) else None
            value = value if value not in (None, "") else query.get(declared)
            meta = {**meta, "query": query}
            if value not in (None, ""):
                meta["trace_id"] = str(value)
        # a doorless graph refuses a body that does not fit before the 202
        precheck = getattr(transport, "precheck", None)
        problem = precheck(payload, meta) if precheck is not None else None
        if problem is not None:
            LOGGER.info(f"[serve:{spec.name}] refused a request: {problem}")
            return JSONResponse(
                {"error": str(problem), "endpoint": spec.name, "field": problem.field},
                status_code=400,
            )
        try:
            run_id = await transport.submit(payload, meta=meta)
        except Refused as no:
            return JSONResponse(no.body, status_code=no.status)
        if run_id is None:
            # Stopping, or full: the sender retries. Queueing without bound
            # behind a slow flow is how a burst becomes an outage.
            return JSONResponse({"accepted": False, "service": spec.name}, status_code=429)
        return JSONResponse(
            {"accepted": True, "service": spec.name, "run_id": run_id},
            status_code=202,
            headers=_trace_headers(run_id),
        )

    return endpoint


def _ws_endpoint(spec: ServeSpec, transport: WebSocketTransport):
    from .asgi import WebSocketConnection

    async def endpoint(websocket):
        meta = {
            "query": dict(websocket.query_params),
            "headers": dict(websocket.headers),
            "path": str(websocket.url.path),
        }
        session = WebSocketConnection(
            websocket, meta=meta, max_inflight=spec.max_inflight, codec=door_codec(spec)
        )

        # The gate (the query bound to the graph's parameters, or refused)
        # decides before the handshake completes. Accepting and
        # then closing is not the same thing as refusing: the peer sees a
        # successful upgrade followed by silence, where a refusal is a 403
        # it can act on. Closing an un-accepted socket is how Starlette
        # sends that.
        gate = getattr(transport, "gate", None)
        if gate is not None:
            request = gate(session)
            if request is None:
                LOGGER.info(f"[serve:{spec.name}] refused a connection at the door")
                await websocket.close(code=4403)
                return
            session.run_request = request

        await websocket.accept()
        transport.offer(session)
        await session.pump_inbound()

    return endpoint


def build_apps(manifest: Manifest) -> Dict[Tuple[str, int], Any]:
    """One app per listener the manifest declares."""
    return {
        addr: build_app(specs, on_startup=manifest.on_startup, middleware=manifest.middleware)
        for addr, specs in manifest.listeners().items()
    }


#: What a worker process reads to load its listener (see `worker_app`).
_ROOT_ENV = "OPERONX_SERVE_ROOT"
_LISTENER_ENV = "OPERONX_SERVE_LISTENER"
_ONLY_ENV = "OPERONX_SERVE_ONLY"


def plan(
    manifest: Manifest, only: Optional[List[str]] = None
) -> List[Tuple[Tuple[str, int], Tuple[ServeSpec, ...], int]]:
    """What `serve_manifest` will start: each listener, its services and
    its worker count, in declaration order."""
    specs = manifest.serves
    if only:
        wanted = set(only)
        specs = tuple(s for s in specs if s.name in wanted)
        missing = wanted - {s.name for s in specs}
        if missing:
            raise ManifestError(f"no serve entry named: {', '.join(sorted(missing))}")
    if not specs:
        raise ManifestError("nothing to serve — the application declares no services")
    grouped: Dict[Tuple[str, int], List[ServeSpec]] = {}
    for spec in specs:
        grouped.setdefault(spec.listener, []).append(spec)
    return [(addr, tuple(group), group[0].workers) for addr, group in grouped.items()]


def serve_manifest(
    manifest: Manifest,
    only: Optional[List[str]] = None,
    host: Optional[str] = None,
    port: Optional[int] = None,
) -> None:
    """Boot every listener the manifest declares, and block.

    A listener with one worker runs in this process — several of them as
    several uvicorn servers gathered on one loop. A listener with
    ``workers=N`` runs in a child process as uvicorn with N workers; each
    worker loads the application again from ``operonx.toml``
    (`worker_app`), so it compiles its own engines and runs its own
    service's startup hooks. When this process ends, the children do.

    ``host`` / ``port`` bind somewhere else than the manifest says (the
    CLI's ``--host`` / ``--port``); ``port`` only when one listener runs.
    """
    try:
        import uvicorn
    except ImportError as exc:  # pragma: no cover
        raise ImportError('serving needs the extra: pip install "operonx[serve]"') from exc

    from operonx.app.tracing import check_sinks

    listeners = plan(manifest, only)
    if port is not None and len(listeners) > 1:
        raise ManifestError(
            f"--port binds one listener; this would serve {len(listeners)} "
            f"({', '.join(f'{h}:{p}' for (h, p), _, _ in listeners)}) — choose with --only"
        )

    def bind(h: str, p: int) -> Tuple[str, int]:
        return host or h, port or p

    # here too, before a pooled listener's workers fail one by one in
    # processes of their own
    check_sinks(manifest.name, [s for _, group, _ in listeners for s in group])
    pooled = [entry for entry in listeners if entry[2] > 1]
    here = [entry for entry in listeners if entry[2] == 1]
    root = manifest.root
    if pooled and not (root / "operonx.toml").is_file():
        names = ", ".join(s.name for _, group, _ in pooled for s in group)
        raise ManifestError(
            f"{names}: workers > 1 needs an operonx.toml at {root} — each worker "
            "process loads the application from it (`[project] app` for one declared in Python)"
        )

    import multiprocessing
    import signal
    import threading

    if pooled and threading.current_thread() is threading.main_thread():
        # SIGTERM (a container stop, a supervisor) ends Python without
        # running `finally`, which would leave the worker processes
        # serving. As an exception, it unwinds through the cleanup below.
        def _stop(signum, frame):  # noqa: ARG001
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, _stop)

    children = []
    for (lhost, lport), group, workers in pooled:
        bhost, bport = bind(lhost, lport)
        proc = multiprocessing.Process(
            target=_run_pooled,
            args=(str(root), lhost, lport, [s.name for s in group], workers, bhost, bport),
            name=f"operonx-serve-{bport}",
        )
        proc.start()
        children.append(proc)
        LOGGER.info(
            f"[serve] {bhost}:{bport} x{workers} workers -> "
            + ", ".join(f"{s.name}({s.kind}){s.path}" for s in group)
        )

    async def run_here() -> None:
        servers = []
        for (lhost, lport), group, _ in here:
            bhost, bport = bind(lhost, lport)
            app = build_app(group, on_startup=manifest.on_startup, middleware=manifest.middleware)
            config = uvicorn.Config(app, host=bhost, port=bport, log_level="info")
            servers.append(uvicorn.Server(config).serve())
            LOGGER.info(
                f"[serve] {bhost}:{bport} -> "
                + ", ".join(f"{s.name}({s.kind}){s.path}" for s in group)
            )
        await asyncio.gather(*servers)

    try:
        if here:
            asyncio.run(run_here())
        else:
            for proc in children:
                proc.join()
    finally:
        for proc in children:
            if proc.is_alive():
                _stop_tree(proc)
                proc.join(timeout=5)


def _stop_tree(proc: Any) -> None:
    """Stop a pooled listener's process and the worker processes under it.

    On POSIX ``terminate()`` sends SIGTERM, which uvicorn's supervisor
    handles by stopping its workers. On Windows it is ``TerminateProcess``
    on that one process: the supervisor dies and its workers keep serving
    with no parent, so the whole tree is ended (``taskkill /T``)."""
    import sys

    if sys.platform != "win32":
        proc.terminate()
        return
    import subprocess

    subprocess.run(
        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if proc.is_alive():
        proc.terminate()


#: How long an orphaned pooled listener's workers get to finish (POSIX).
_ORPHAN_GRACE_S = 3.0


def _end_with_parent() -> None:
    """End this process and its workers once the process that started it is gone.

    Killed at once, that process runs no cleanup, and uvicorn's supervisor
    would stay and go on starting workers. On POSIX the supervisor is first
    asked to stop as usual; what is left after `_ORPHAN_GRACE_S` is killed.
    On Windows the workers are killed at once, as `_stop_tree` does."""
    import multiprocessing
    import os
    import signal
    import sys
    import threading
    import time

    parent = multiprocessing.parent_process()
    if parent is None:
        return

    def watch() -> None:
        parent.join()
        if sys.platform != "win32":
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(_ORPHAN_GRACE_S)
        for worker in multiprocessing.active_children():
            worker.kill()
        os._exit(1)

    threading.Thread(target=watch, name="operonx-parent-watch", daemon=True).start()


def _run_pooled(
    root: str,
    host: str,
    port: int,
    names: List[str],
    workers: int,
    bind_host: Optional[str] = None,
    bind_port: Optional[int] = None,
) -> None:
    """A child process: uvicorn, `workers` processes, each loading the app.
    *host*:*port* name the listener; *bind_host*/*bind_port* where it binds."""
    import os

    import uvicorn

    os.environ[_ROOT_ENV] = root
    os.environ[_LISTENER_ENV] = f"{host}:{port}"
    os.environ[_ONLY_ENV] = ",".join(names)
    from .balance import balanced, run_balanced

    _end_with_parent()
    if balanced():
        # the workers take turns by load, not by who wakes first
        run_balanced(
            uvicorn.Config(
                "operonx.app.serve.app:worker_app",
                factory=True,
                host=bind_host or host,
                port=bind_port or port,
                workers=workers,
                log_level="info",
            )
        )
        return
    uvicorn.run(
        "operonx.app.serve.app:worker_app",
        factory=True,
        host=bind_host or host,
        port=bind_port or port,
        workers=workers,
        log_level="info",
    )


def worker_app() -> Any:
    """The ASGI app one worker serves — what uvicorn's factory calls in
    each worker process `serve_manifest` starts for a pooled listener.
    It loads the application from the project root it was handed, builds
    its listener, and runs the application's and those services' startup
    hooks there."""
    import os

    from ..application import Application

    root = os.environ.get(_ROOT_ENV)
    if not root:
        raise RuntimeError(
            f"worker_app() runs in a worker `serve_manifest` started ({_ROOT_ENV} unset)"
        )
    host, _, port = os.environ[_LISTENER_ENV].rpartition(":")
    only = [n for n in os.environ.get(_ONLY_ENV, "").split(",") if n]
    app = Application.find(root)
    return app.asgi(port=int(port), only=only or None)
