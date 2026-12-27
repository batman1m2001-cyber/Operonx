"""BaseOp — base class for all ops in a workflow."""

import asyncio
import inspect
import os
import traceback
import uuid
from abc import ABC
from datetime import datetime, timezone
from logging import ERROR, INFO, WARNING
from time import perf_counter
from typing import (
    TYPE_CHECKING,
    Any,
    AsyncGenerator,
    Callable,
    Dict,
    List,
    Optional,
    Sequence,
    Tuple,
    Union,
)

from operonx.core.loggings import LOGGER, format_event, format_log_data
from operonx.core.media import Media
from operonx.core.ops import _cache
from operonx.core.ops._events import Failure, HandOff, Interrupt
from operonx.core.ops._params import (
    Packed,
    merge_params,
    normalize_params,
    parts_of,
    resolve_value,
)
from operonx.core.policy import (
    _Deadline,
    _FailFast,
    _handed_off,
    backoff,
    fail_fast,
    failed_of,
    op_policy,
)
from operonx.core.runtime import (
    TaskFailed,
    TaskFinished,
    TaskStarted,
    _current_frame,
    _Frame,
    _with_retries,
)
from operonx.core.states.cell import DEFAULT_CONTEXT


def spent_outputs(error: BaseException) -> Dict[str, Any]:
    """What an op that failed had spent, kept as its trace row's outputs: the
    ``op_outputs`` its error carries (an llm block's ``usage`` and
    ``cost_usd`` after its re-asks ran out). Empty for any other error."""
    spent = getattr(error, "op_outputs", None)
    return dict(spent) if isinstance(spent, dict) else {}


def _attrs_of(op: Any, frame: Any) -> Dict[str, Any]:
    """What a run row says of this execution beyond its inputs and outputs:
    what the op declared of itself when it was built (``_record_attrs`` —
    an LLM op's prompts, by name and version), what this execution noted
    on its frame (``frame.attrs``) and the frame's retries."""
    declared = getattr(op, "_record_attrs", None)
    attrs = dict(declared) if declared else {}
    noted = getattr(frame, "attrs", None) if frame is not None else None
    if noted:
        for key, value in noted.items():
            # a list adds to what the op declared (its named prompts, then
            # the ones this execution's inputs were rendered from)
            if isinstance(value, list) and isinstance(attrs.get(key), list):
                attrs[key] = attrs[key] + [v for v in value if v not in attrs[key]]
            else:
                attrs[key] = value
    return _with_retries(attrs, frame) if frame is not None and frame.retries else attrs


#: Output name for an op whose function returns a bare value rather than
#: a dict. One fixed name because nothing should have to spell it: `if_`
#: resolves an op-condition to its only output, whatever it is called.
SCALAR_OUTPUT = "value"
from operonx.core.states.ref import Ref
from operonx.core.states.run_ref import RunRef, is_board
from operonx.core.utils.auto_name import auto_name, register_skip, unique_name
from operonx.core.utils.common import Param
from operonx.core.utils.context import _current_operon, get_current
from operonx.core.workflow_trace import (
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_OK,
    STATUS_RETRIED,
    OpExecution,
    UpstreamRef,
    _current_trace,
    make_op_id,
)

if TYPE_CHECKING:
    from operonx.core.states import MemoryState


# Not "backward compatibility", whatever the old comment claimed: five
# modules import `shorthand` and `split_shorthand_kwargs` from here,
# `func_op` among them, and `_set_wildcard_outputs` is used below. This is
# a live import surface.
from operonx.core.ops._shortcuts import (  # noqa: F401, E402
    _BASE_INIT_KEYS,
    shorthand,
    split_shorthand_kwargs,
)
from operonx.core.ops._utils import _set_wildcard_outputs  # noqa: F401, E402

_OBS_KEY_WILDCARD = "*"

# "Not set yet" for a local that may legitimately hold None.
_MISSING = object()
_OBS_VALID_CHANNELS = frozenset({"trace", "checkpoint", _OBS_KEY_WILDCARD})


def _normalise_show(value) -> Tuple[str, ...]:
    """``show_keys=`` accepts one key or a sequence of keys; stored as a tuple."""
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    try:
        keys = tuple(value)
    except TypeError:
        raise TypeError(f"show_keys must be a str or a sequence of str, got {type(value).__name__}")
    for k in keys:
        if not isinstance(k, str):
            raise TypeError(f"show_keys entries must be str, got {type(k).__name__}: {k!r}")
    return keys


def _normalise_observability(exclude, include):
    """Validate + normalise ``@op(exclude=..., include=...)`` config.

    Both args accept ``list[str]`` (apply to both observers) or ``dict``
    with channel-keyed lists (``{"trace": [...], "checkpoint": [...]}``).
    List form is normalised to ``{"*": [...]}``.

    Returns ``(exclude_dict, include_dict)`` where each is either an empty
    dict (no filter) or a dict of channel → tuple-of-vars.

    Raises:
        TypeError: shape wrong or non-string vars
        ValueError: unknown channel keys, or both ``exclude`` and ``include`` set
    """
    if exclude is not None and include is not None:
        raise ValueError("@op() cannot mix exclude= and include= — pick one filter mode")

    def _norm(val, name):
        if val is None:
            return {}
        if isinstance(val, (list, tuple)):
            if not all(isinstance(v, str) for v in val):
                raise TypeError(f"@op({name}=...): list entries must be str")
            return {_OBS_KEY_WILDCARD: tuple(val)}
        if isinstance(val, dict):
            unknown = set(val) - _OBS_VALID_CHANNELS
            if unknown:
                raise ValueError(
                    f"@op({name}={{...}}): unknown channels {sorted(unknown)}; "
                    f"valid: {sorted(_OBS_VALID_CHANNELS)}"
                )
            out = {}
            for ch, vars_ in val.items():
                if not isinstance(vars_, (list, tuple)) or not all(
                    isinstance(v, str) for v in vars_
                ):
                    raise TypeError(f"@op({name}={{{ch!r}: ...}}): value must be list[str]")
                out[ch] = tuple(vars_)
            return out
        raise TypeError(f"@op({name}=...): must be list[str] or dict, got {type(val).__name__}")

    return _norm(exclude, "exclude"), _norm(include, "include")


def should_emit_for_channel(op, var: str, channel: str) -> bool:
    """Return True iff an event for ``op.var`` should be emitted on ``channel``.

    Resolves the per-op ``exclude``/``include`` config (both list form and
    dict-per-channel form). Fast path when the op has no filter set at all
    (bare ``@op`` decoration).

    Lives in core rather than in ``operonx.checkpoint.bridge`` because the
    V3 tracer needs it too and core cannot import the checkpoint package.
    ``bridge`` re-exports this name — it was the original home, and
    ``@op(exclude={"trace": [...]})`` was silently checkpoint-only for as
    long as that was the only caller.

    Args:
        op: an op instance with ``_obs_exclude`` / ``_obs_include`` attrs, or
            ``None`` (treated as no filter)
        var: variable name being written
        channel: ``"trace"`` or ``"checkpoint"``

    Returns:
        True → emit event; False → filter out.
    """
    if op is None:
        return True

    include = getattr(op, "_obs_include", None) or {}
    if include:
        # Allowlist mode: emit iff var is listed for this channel or wildcard.
        allowed = set(include.get(channel, ())) | set(include.get("*", ()))
        # If neither channel-specific nor wildcard bucket exists at all, the
        # op only restricts the OTHER channel — this channel sees everything.
        if channel not in include and "*" not in include:
            return True
        return var in allowed

    exclude = getattr(op, "_obs_exclude", None) or {}
    if exclude:
        # Blocklist mode: skip if var is listed for this channel or wildcard.
        blocked = set(exclude.get(channel, ())) | set(exclude.get("*", ()))
        return var not in blocked

    return True


def _summarise_transient(value: Any) -> Any:
    """Describe a transient value without keeping a reference to it.

    Scalars are cheap and identifying, so they pass through. Anything with a
    size — an array, a buffer, a list — becomes a short string, because the
    alternative is a trace node holding the payload for the whole run.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    n = getattr(value, "size", None)
    if n is None:
        try:
            n = len(value)
        except TypeError:
            n = None
    dtype = getattr(value, "dtype", None)
    kind = type(value).__name__
    if n is None:
        return f"<{kind} transient>"
    return f"<{kind}{f' {dtype}' if dtype is not None else ''} n={n} transient>"


def _is_valid_op_name(name: str) -> bool:
    """The rule ``BaseOp.__init__`` enforces, asked before we commit to a name."""
    return bool(name) and name.replace("_", "").replace("-", "").isalnum()


def _no_graph_for(edge: str) -> None:
    """``>>`` that no graph receives. Until 2.0 it added nothing and said
    nothing; it raises now (``V2_SYSTEM_PLAN.md`` §2.2), in an ``@operon``
    as anywhere: wiring is for a ``@graph``."""
    where = " in an @operon" if _current_operon.get() is not None else ""
    # the markers by the names they are written with, not their op names
    for marker in ("START", "END", "PARENT"):
        edge = edge.replace(f"__{marker}__", marker)
    raise TypeError(
        f"`{edge}` is written outside any graph{where}: `>>`, START and END wire blocks "
        "inside a @graph (or a `with GraphOp(...)` block); an entry names its graph with graph="
    )


@register_skip
def _safe_auto_name(name_hint: Optional[str] = None) -> Optional[str]:
    """``auto_name()``, minus the false positives that silently clobber an op.

    ``auto_name()`` reads the calling line for an assignment target. An op
    built inline — ``if_(is_short(n_turns=...), kid)`` — has no assignment,
    so the source parser can latch onto a *nearby* line instead and hand
    back a name that already belongs to another op. ``add_op`` then warns
    and overwrites, and the graph quietly loses a node.

    So: a detected name that is already taken in the current graph is not
    our name. Fall back to the hint (the function's own name, for a
    FuncOp), deduplicated, and finally to ``unique_name()`` upstream.
    """
    detected = auto_name()
    graph = get_current()
    taken = getattr(graph, "_ops", None) if graph is not None else None

    # A name the op-name rule would reject is not a name we read correctly.
    # pytest's assertion rewriting is the common source: an op built inside
    # an `assert` sees `@py_assert4 = ...` on the calling line.
    if detected and not _is_valid_op_name(detected):
        detected = None

    if detected and (taken is None or detected not in taken):
        return detected

    if not name_hint:
        return None
    if taken is None or name_hint not in taken:
        return name_hint
    n = 2
    while f"{name_hint}_{n}" in taken:
        n += 1
    return f"{name_hint}_{n}"


#: Ops whose time is someone else's: a provider's (an LLM, an embedding, a
#: store), the peer's (an interrupt waiting on a person), or their own
#: children's (a graph, an agent loop). Slow is what they are, not news.
_SLOW_EXEMPT = frozenset(
    {
        "llm",
        "embedding",
        "rerank",
        "decision",
        "vector-search",
        "vector-upsert",
        "vector-delete",
        "doc-fetch",
        "interrupt",
        "graph",
        "agent",
        "mcp",
        "tool-executor",
    }
)
_SLOW_OP_MS: Optional[float] = None


def _waits_on_a_resource(kind: Optional[str]) -> bool:
    """True for a block of a kind with a resource (a store's read or write, a fetch, an
    http call): its time is the resource's, like the op types in ``_SLOW_EXEMPT``."""
    from operonx.core.kinds import get_kind

    try:
        return bool(kind) and get_kind(kind).resource_category is not None
    except KeyError:
        return False


def slow_op_ms() -> float:
    """The duration past which an op logs "Slow op": ``OPERONX_SLOW_OP_MS``
    (default 100), read once. Generators and door ops are not timed this
    way at all — their time is the stream's, summed over every yield."""
    global _SLOW_OP_MS
    if _SLOW_OP_MS is None:
        raw = os.environ.get("OPERONX_SLOW_OP_MS", "100")
        try:
            _SLOW_OP_MS = float(raw)
        except ValueError:
            LOGGER.warning("OPERONX_SLOW_OP_MS=%r is not a number; using 100", raw)
            _SLOW_OP_MS = 100.0
    return _SLOW_OP_MS


class _Inputs(dict):
    """An execution's resolved inputs, with the ``Media`` wrappers
    :meth:`BaseOp.get_inputs` took off them (``media``: name → wrapper) so
    the trace can record those inputs typed. Behaves as the plain dict the
    op body is called with."""

    __slots__ = ("media",)


class BaseOp(ABC):
    """Base class for all ops in a workflow.

    An op is the fundamental processing unit. Each op declares typed inputs
    and outputs (via ``Param``), and implements a ``core()`` method that
    contains the execution logic. Ops are wired together inside a ``GraphOp``
    using edge operators.

    Sections (read top-to-bottom)::

        1. INIT            __init__, __slots__, param helpers
        2. EDGE OPERATORS  >>, >>~, >, <, [], ~ — wiring ops in a graph
        3. EXECUTE         run(), get_inputs/outputs, store_result, _exec_core
        4. OBSERVABILITY   _log(), _store_metrics()
        5. SERIALIZATION   serialize(), metadata — config dict & tracing

    Example::

        from operonx.core import GraphOp, op, START, END, PARENT

        @op
        def double(x: int):
            return {"result": x * 2}

        with GraphOp(name="main") as graph:
            d = double(x=PARENT["x"])
            START >> d >> END
    """

    INNER_PROCESS = "__inner__"

    __slots__ = [
        "_record_attrs",
        "id",
        "name",
        "_name_hint",
        "_full_name",
        "description",
        "type",
        "stream",
        "start",
        "end",
        "verbose",
        "sources",
        "targets",
        "inputs",
        "outputs",
        "core",
        "parent",
        "contain_generation",
        "enabled",
        "bound",
        "cache",
        "_cache_scope",
        "delay",
        "is_gen",
        # "rare:" when this generator's stream meets a sibling stream under the
        # same parent (set by the scheduler at build); its items are
        # ``[rare:0]``, ``[rare:1]``, ... instead of ``[0]``, ``[1]``.
        "_item_prefix",
        "_input_cache",
        "_metrics_idx",
        "_error_idx",
        "_raises_when_called",
        # Phase 2: observability filter (Checkpointer + Tracer both respect these)
        "_obs_exclude",  # dict {"trace":[...], "checkpoint":[...]} or {"*":[...]}; empty = no exclude
        "_obs_include",  # dict {"trace":[...], "checkpoint":[...]} or {"*":[...]}; None = no allowlist
        "observe_max",  # int | None — per-op emit-event cap; raises ObserveBudgetExceeded on exceed
        # Per-item outputs are evicted once the consuming context finishes,
        # rather than kept for the life of the run. See TRANSIENT_PORTS_PLAN.md.
        "transient",
        # {var names} whose values this op must summarise rather than copy
        # into a trace node. Stamped by StateSchema after propagation.
        "_transient_vars",
        # Show keys: the one or two outputs that stand for this op when a
        # viewer has room for a line, not a port list. See show_keys_default.
        "show_keys",
        # "ingress" | "egress" | None — this op is where a served graph meets
        # its caller. See door_default.
        "door",
        # The kind of block this op is (operonx.core.kinds): "llm", "graph",
        # "transform", ...; None for a marker. See kind_default.
        "kind",
        # frozenset of the output keys this op can produce, when that is
        # known before it runs (a function returning dict literals), else
        # None. Graph validation checks every Ref to the op against it.
        "_static_outputs",
        # OpPolicy(retry, timeout), or None for an op that sets neither —
        # the common case, which then runs exactly the path it always did.
        "_policy",
        # `retry=False`: never retried, not even by the run's default retry.
        "_retry_off",
        # True when the op has error edges (`op.on_error(handler)`): its
        # failure is then yielded as a `Failure` for the scheduler to route.
        # Stamped by the parent graph's build.
        "_error_routes",
    ]

    # The kind's show keys, used when an instance declares none. A
    # subclass whose product is obvious sets it (LLMOp → "content");
    # empty means "let the viewer pick from the dataflow".
    show_keys_default: Tuple[str, ...] = ()

    # The kind's door, used when an instance declares none: "ingress" for an
    # op that takes the caller's items into a served graph, "egress" for one
    # that hands answers back. The op says so itself — a viewer draws it as
    # a door and a service needs no list of door names.
    door_default: Optional[str] = None
    _VALID_DOORS = (None, "ingress", "egress")

    # The class's kind of block, one of operonx.core.kinds.KINDS, which lists
    # the class under it. An instance's `kind` is this, except where the
    # class says otherwise (a FuncOp door is a "trigger" or a "reply").
    # None only for a marker (START, END, PARENT). Read by viewers; the
    # engine never looks at it.
    kind_default: Optional[str] = None

    # Op-level cache stores shared across instances and engines, keyed by the
    # file path for ``cache="path"`` and by the op's scope digest otherwise.
    # See operonx/core/ops/_cache.py for what a key is made of.
    _cache_stores: Dict[str, "_cache.CacheStore"] = {}

    _VALID_BOUNDS = (None, "sync", "io", "cpu")

    def __init__(
        self,
        id: str = None,
        name: str = None,
        description: str = "",
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        sources: List[str] = None,
        targets: List[str] = None,
        stream: bool = False,
        start: bool = False,
        end: bool = False,
        contain_generation: bool = False,
        verbose: bool = True,
        enabled: bool = True,
        bound: Optional[str] = None,
        cache: Union[bool, str, None] = None,
        delay: float = 0,
        exclude=None,
        include=None,
        observe_max: Optional[int] = None,
        transient: bool = False,
        show_keys: Union[str, Sequence[str], None] = None,
        name_hint: Optional[str] = None,
        door: Optional[str] = None,
        retry=None,
        timeout=None,
    ):
        if bound not in self._VALID_BOUNDS:
            raise ValueError(
                f"bound must be 'sync', 'io', 'cpu', or None (auto-detect), got {bound!r}"
            )
        self.bound = bound  # resolved to concrete value by _set_core()
        self._input_cache = None  # built on first get_inputs() call
        self._metrics_idx = None  # (schema, st_idx, et_idx, dur_idx)
        self._error_idx = None  # (schema, err_idx)
        self._raises_when_called = False  # set by Outside.call: calling the op raises its failure
        self.cache = cache
        self._cache_scope = None  # (full_name, scope, store id), on the first cached call
        self._static_outputs = None  # unknown unless a subclass knows better
        self.delay = delay
        # retry=Retry(...) / timeout=Timeout(...); checked against the op's
        # core in _set_core, once its bound is known.
        self._retry_off = retry is False
        self._policy = op_policy(None if retry is False else retry, timeout)
        self._error_routes = False
        self.transient = transient
        self._transient_vars = None  # stamped post-compile by StateSchema
        # Show keys: `show_keys="text"` or `show_keys=["a", "b"]` on the instance,
        # else the class default. Not validated against outputs — a
        # viewer that finds no such output simply has nothing to print.
        self.show_keys = _normalise_show(
            type(self).show_keys_default if show_keys is None else show_keys
        )
        door = type(self).door_default if door is None else door
        if door not in self._VALID_DOORS:
            raise ValueError(f"door must be 'ingress', 'egress' or None, got {door!r}")
        self.door = door
        self.kind = type(self).kind_default

        # Phase 2: observability filter. Normalised to dict form:
        #   {"*": [vars]}                  — apply to both observers
        #   {"trace": [...], "checkpoint": [...]}  — per-observer
        # Mutual exclusion enforced here at op construction.
        self._obs_exclude, self._obs_include = _normalise_observability(exclude, include)
        self.observe_max = observe_max
        self.id = id or uuid.uuid4().hex
        if name is None:
            name = _safe_auto_name(name_hint)
        self.name = name or unique_name()
        #: The function's own name, kept so a caller that discovers the
        #: auto-detected name belonged to someone else can fall back to it.
        self._name_hint = name_hint
        self._full_name = None  # Cached at build time by GraphOp.build()
        self.description = description

        self.stream = stream
        self.start = start
        self.end = end
        self.verbose = verbose
        self.enabled = enabled

        self.sources: List[str] = sources or []
        self.targets: List[str] = targets or []

        self.core: Optional[Callable] = None
        self.is_gen: bool = False
        self._item_prefix: str = ""
        self.contain_generation = contain_generation
        # Đăng ký vào graph cha
        self.parent = get_current()
        # Use getattr to avoid hasattr's double lookup
        add_op = getattr(self.parent, "add_op", None)
        if add_op is not None:
            add_op(self)
        elif self.parent is None:
            # made outside any graph while an `@operon` is built: it says
            # whether the project wrote it there (operonx.app.tree)
            building = _current_operon.get()
            if building is not None:
                building.made(self)

        # Validate op name
        if self.name and not _is_valid_op_name(self.name):
            raise ValueError(
                f"Op name '{self.name}' may only contain alphanumeric characters, underscores, and hyphens"
            )

        # Normalize inputs/outputs to Dict[str, Param]
        self.inputs: Dict[str, Param] = self._normalize_params(inputs)
        self.outputs: Dict[str, Param] = self._normalize_params(outputs)

        # Error if there are overlapping keys between inputs and outputs
        if self.inputs and self.outputs:
            overlapping_keys = set(self.inputs.keys()) & set(self.outputs.keys())
            if overlapping_keys:
                raise ValueError(
                    f"Op '{self.name}' has overlapping input/output keys: {overlapping_keys}. "
                    "Input and output variable names must be different."
                )

    def _resolve_value(self, key: str, value: Any) -> Any:
        """Convert value to a Ref or keep as a literal."""
        return resolve_value(key, value, self.parent)

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Optional[Dict[str, Dict[str, Param]]]:
        """The ports every instance of the class has, ``{"in": {...}, "out": {...}}``,
        built fresh on each call. A class whose ports are its verb's (``BlobOp``,
        ``CacheOp`` ...) answers for *verb*, and ``None`` when none is given; a class
        whose ports do not depend on the verb ignores it. ``None`` otherwise means the
        ports are set per instance (a function's parameters, a graph's inputs). Neither
        holds the ``resource`` port, which exists only when the resource is a graph
        input. ``operonx blocks --json`` and ``operonx know`` list them."""
        return None

    def _normalize_params(self, params: Any) -> Dict[str, Param]:
        """Normalize inputs/outputs to Dict[str, Param]."""
        return normalize_params(params, self.parent)

    def _merge_params(
        self, schema: Dict[str, Param], user_provided: Dict[str, Any]
    ) -> Dict[str, Param]:
        """Merge schema (from parsing) with user-provided inputs/outputs."""
        return merge_params(schema, user_provided, self.parent)

    def _init_io(
        self,
        input_schema: Dict[str, Param],
        output_schema: Dict[str, Param],
        inputs: Any,
        outputs: Any,
    ) -> None:
        """Normalise and merge parsed I/O schema with user-provided mappings.

        Called by concrete op ``__init__`` implementations after
        ``super().__init__(**kwargs)`` to set ``self.inputs`` and
        ``self.outputs`` in one step.
        """
        self.inputs = self._merge_params(input_schema, self._normalize_params(inputs))
        self.outputs = self._merge_params(output_schema, self._normalize_params(outputs))

    # =========================================================================
    # 1. INIT — identity, params, parent registration
    # =========================================================================

    @property
    def full_name(self) -> str:
        """Fully-qualified hierarchical path of this op. Cached after build()."""
        if self._full_name is not None:
            return self._full_name
        if self.parent:
            return f"{self.parent.full_name}.{self.name}"
        return self.name

    def _cache_full_name(self) -> None:
        """Cache full_name as stored attribute. Called at build time."""
        self._full_name = self.full_name

    def __getitem__(self, item) -> "Ref":
        """Allow ``op["var"]`` syntax to reference an output as a Ref.

        When the op's outputs are known before it runs (a function that
        returns dict literals), building the graph checks ``var`` against
        them, so a misspelled key is an error rather than a default. Read
        an output the op may leave out with :meth:`get`.
        """
        return Ref(self, item)

    def get(self, key: str) -> "Ref":
        """``op["key"]`` for an output this op may not produce.

        The build-time check that ``op["key"]`` names one of the op's
        outputs is skipped, and when the op does not write the key the
        reading op gets its own parameter default — the same as for any
        input that arrives empty. For an op handed in by someone else,
        whose contract makes some outputs optional::

            ended = how_it_ended(finish_reason=model.get("finish_reason"))

        There is no ``default=`` here: the reading op's parameter default
        is the one place a default lives.
        """
        return Ref(self, key, optional=True)

    # =========================================================================
    # 2. EDGE OPERATORS — wiring ops inside a GraphOp
    # =========================================================================

    def __invert__(self) -> "SoftEdge":
        """``~op``: mark this op for a soft-edge connection."""
        return SoftEdge(self)

    def __rshift__(self, other):
        """``op >> other``: connect this op to *other* with a hard edge."""
        edge_type = "condition" if self.type == "branch" else "normal"
        add_edge = getattr(self.parent, "add_edge", None)
        if add_edge is None and (
            isinstance(other, (list, SoftEdge)) or getattr(other, "name", None) is not None
        ):
            _no_graph_for(f"{self.name} >> {getattr(other, 'name', '[...]')}")

        # Handle SoftEdge marker: a >> ~b
        if isinstance(other, SoftEdge):
            if add_edge is not None:
                add_edge(self.name, other.op.name, edge_type, soft=True)
            return other.op  # Return unwrapped op for chaining

        if isinstance(other, list):
            if add_edge is not None:
                for item in other:
                    # Check if item is SoftEdge
                    if isinstance(item, SoftEdge):
                        add_edge(self.name, item.op.name, edge_type, soft=True)
                    else:
                        add_edge(self.name, item.name, edge_type)
            return other
        elif getattr(other, "name", None) is not None:
            # Check if other is END - auto-set wildcard outputs
            if getattr(other, "name", None) == "__END__":
                _set_wildcard_outputs(self)
            if add_edge is not None:
                entries = self._condition_entries(other)
                if entries:
                    # `source >> if_(predicate_op(...), a).else_(b)`. The
                    # predicate was constructed inline, so it is registered
                    # but has no incoming edge and would never run — the
                    # branch would then read an unset cell and route on
                    # None. Send the edge through it instead: the
                    # predicate -> branch half was already added at build.
                    for predicate in entries:
                        add_edge(self.name, predicate.name, edge_type)
                else:
                    add_edge(self.name, other.name, edge_type)
            if getattr(other, "name", None) == "__END__":
                # `a >> END >> op` would read as "op after a"; the marker refuses it
                from operonx.core.ops._edges import _IntoEnd

                return _IntoEnd(self.name)
            return other
        return NotImplemented

    def _condition_entries(self, other) -> list:
        """Predicate ops of *other* that still need an incoming edge.

        Empty unless *other* is a branch built from op-conditions. A
        predicate is skipped when it can already run, which is three cases,
        and the first two are the ones that bite:

        * **It is the source.** ``check >> if_(check, a).else_(b)`` names the
          same op as both the thing that runs and the thing tested.
          Redirecting there produces ``check >> check`` — an op waiting on
          itself, so the graph deadlocks and every downstream output is
          silently absent. `_build` already wired predicate → branch.
        * **It is a graph entry.** ``add_edge`` returns early for ``START``
          without recording a predecessor, so a ``START >> check`` op looks
          unwired while in fact it begins the graph.
        * It already has a predecessor — wired by hand, leave it alone.
        """
        predicates = getattr(other, "condition_ops", None)
        if not predicates:
            return []
        graph = getattr(other, "parent", None)
        prevs = getattr(graph, "prevs", None)
        out = []
        for p in predicates:
            if p is self or p.name == self.name:
                continue
            if getattr(p, "start", False):
                continue
            if prevs is not None and prevs.get(p.name):
                continue
            out.append(p)
        return out

    def __rrshift__(self, other):
        """``[op1, op2] >> self``: connect a list of ops to this op."""
        edge_type = "condition" if self.type == "branch" else "normal"
        add_edge = getattr(self.parent, "add_edge", None)
        if add_edge is None and isinstance(other, list):
            _no_graph_for(f"[...] >> {self.name}")

        if isinstance(other, list):
            if add_edge is not None:
                # `[a, b] >> if_(predicate_op(...), x)`: route through the
                # inline predicate, as `__rshift__` does. Ask before adding
                # any edge — once `a` feeds the predicate it has a
                # predecessor, and `b` would skip it.
                entries = {
                    item.name: item._condition_entries(self)
                    for item in other
                    if isinstance(item, BaseOp)
                }
                for item in other:
                    predicates = entries.get(item.name)
                    if predicates:
                        item_type = "condition" if item.type == "branch" else "normal"
                        for predicate in predicates:
                            add_edge(item.name, predicate.name, item_type)
                    else:
                        add_edge(item.name, self.name, edge_type)
        return self

    def __gt__(self, other):
        """``op > other``: soft edge (does not count toward ready_count).

        Used after a branch — only one predecessor needs to complete.
        Note: Python's chained comparison means ``a > b > c`` is
        ``(a > b) and (b > c)``, so split into separate statements.
        """
        edge_type = "condition" if self.type == "branch" else "normal"
        add_edge = getattr(self.parent, "add_edge", None)

        if isinstance(other, list):
            if add_edge is not None:
                for item in other:
                    add_edge(self.name, item.name, edge_type, soft=True)
            return other
        elif getattr(other, "name", None) is not None:
            if add_edge is not None:
                add_edge(self.name, other.name, edge_type, soft=True)
            return other
        return NotImplemented

    def __lt__(self, other):
        """``op < other``: reverse soft edge.

        Also invoked by Python when ``[a, b] > self`` (list.__gt__
        returns NotImplemented, so Python falls back to self.__lt__).
        """
        edge_type = "condition" if self.type == "branch" else "normal"
        add_edge = getattr(self.parent, "add_edge", None)

        if isinstance(other, list):
            if add_edge is not None:
                for item in other:
                    add_edge(item.name, self.name, edge_type, soft=True)
            return self  # Return self to continue chaining: [a, b] > self > next
        elif getattr(other, "name", None) is not None:
            if add_edge is not None:
                add_edge(other.name, self.name, edge_type, soft=True)
            return self
        return NotImplemented

    def on_error(self, handler: "BaseOp") -> "BaseOp":
        """Error edge: *handler* runs when this op fails, and only then.

        ::

            @op
            def apologise(error: str, op: str, inputs: dict) -> dict:
                return {"reply": "Sorry, try again later."}

            look = lookup(order=order)
            sorry = apologise()
            look.on_error(sorry)          # sorry runs once if look failed
            [look, sorry] >> reply        # reply merges the two by itself

        The handler runs once per failed invocation of this op — after its
        last attempt when it has ``retry=`` — and waits for its other
        predecessors like any op. Its parameters named ``error`` (the error
        as ``"TypeName: message"``), ``op`` (this op's full name) and
        ``inputs`` (what this op was called with) receive the failure,
        unless they are wired to something else. The failure is still
        recorded in ``"$errors"``; ``ExecOp(g, errors="raise")`` does not
        end the run for it.

        Several ops may share one handler: it runs once, for the first of them
        to fail. The handler cannot also be the next op after this one (one edge
        joins two ops, refused at build): merge a handler with the op instead,
        as ``[look, sorry] >> reply`` above.

        Returns *handler*, so ``look.on_error(sorry) >> reply`` reads on.
        """
        if self.type == "dummy" or getattr(handler, "type", None) == "dummy":
            raise TypeError(
                "on_error() connects two ops; START, END and PARENT are sentinels. "
                "Call it on the op that may fail, with the op that handles it."
            )
        if not isinstance(handler, BaseOp):
            raise TypeError(f"on_error() takes an op, got {type(handler).__name__}")
        if self.type == "branch":
            raise TypeError(
                f"on_error() on branch '{self.name}': a branch only routes; put the "
                f"error edge on the op whose failure you mean."
            )
        add_edge = getattr(self.parent, "add_edge", None)
        if add_edge is None:
            raise RuntimeError(
                f"on_error() on '{self.name}' wires an edge: call it inside the graph body."
            )
        if handler.parent is not self.parent:
            raise ValueError(
                f"on_error(): '{handler.name}' is not in the same graph as '{self.name}'. "
                f"Build the handler in the graph body where '{self.name}' is."
            )
        add_edge(self.name, handler.name, "error")
        return handler

    # =========================================================================
    # 3. EXECUTE — run the op, read inputs, store outputs
    # =========================================================================

    def __call__(self, **kwargs) -> Dict[str, Any]:
        """Quick-test: call the op directly with keyword inputs."""
        from operonx.core.states import MemoryState, StateSchema

        # Auto-build unbuilt GraphOps
        if hasattr(self, "_is_building") and self._is_building and hasattr(self, "build"):
            self.build()

        state = MemoryState(StateSchema(op=self), inputs=kwargs)
        if self._raises_when_called:
            # `Outside.call(...)` called from plain code: the failure is raised, as the
            # exception itself (not only recorded), so `failure_type(e)` and its status read
            from operonx.core.policy import RunPolicy

            state._run_policy = RunPolicy(errors="raise")

        async def _collect():
            result = {}
            try:
                async for _, result in self.run(state):
                    pass
            except _FailFast as carried:
                raise (carried.failure.__cause__ or carried.failure) from None
            return result

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(_collect())
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor() as pool:
            return pool.submit(asyncio.run, _collect()).result()

    def warmup(self) -> None:
        """Called by Operon engine after graph.build() when a ResourceHub is available.

        Override in provider ops (LLMOp, EmbeddingOp, etc.) to eagerly initialize
        backends and eliminate cold-start latency on the first user request.

        The default implementation is a no-op — subclasses opt in by overriding.
        """

    def get_inputs(self, state: "MemoryState", context_id: str) -> Dict[str, Any]:
        """Retrieve input values from state based on connection mappings.

        Each input's cell index is resolved once per schema (see
        ``_build_input_cache``); every call, the first included, then reads
        each input the same way:

        1. a shared cell — its one value;
        2. the op's own cell at exactly this context;
        3. with a pull ref, the source cell (nearest enclosing context
           with a value), cached into the op's cell;
        4. without one, the op's own cell at the nearest enclosing
           context — a value pushed at a parent context;

        then the literal or declared default in place of ``None``,
        what the run gives (a board, ``now``) put in its place, and a top-level ``Media`` unwrapped so
        the op body receives the raw value. The wrappers it unwrapped ride
        along (:class:`_Inputs`), so the trace records those inputs with
        their type (``audio/L16``…), not as untyped bytes.

        The first call used to go through ``state[...]`` instead, and the
        two disagreed: only the first unwrapped ``Media``, and only later
        calls did step 4's walk. The cache is keyed by the schema, which
        every run of an engine and every item of a fan-out share — so an
        op's body got a different type, or ``None`` instead of a value,
        depending on whether it had run before.
        """
        cached = self._input_cache
        if cached is None or cached[0] is not state.schema:
            cached = self._build_input_cache(state.schema)
        # Normalised once so every read below is a plain dict lookup;
        # a cell treats None as the default context anyway.
        ctx = DEFAULT_CONTEXT if context_id is None else context_id
        cells = state._cells
        pull_refs = state.schema._pull_refs
        result = {}
        media = None
        for var_name, idx, fallback in cached[1]:
            if idx < 0:
                # Not in this schema: nothing to read, only the literal.
                value = None
            else:
                # The hot path of a Cell read, inlined: this runs per input
                # per invocation, 25 times a second per live audio stream.
                cell = cells[idx]
                contexts = cell.contexts
                if cell.is_shared:
                    value = cell[ctx]
                elif ctx in contexts:
                    value = contexts[ctx]
                else:
                    pull_ref = pull_refs[idx]
                    if pull_ref is not None and not pull_ref.is_output and pull_ref.idx >= 0:
                        source = cells[pull_ref.idx]
                        source_val = source[ctx]
                        if source_val is not None or source.default_value is not None:
                            value = pull_ref._fn(source_val)
                            contexts[ctx] = value
                        else:
                            value = cell.default_value
                    else:
                        value = cell[ctx]  # hierarchy walk
            if value is None:
                if fallback is None:
                    continue
                value = fallback
            if isinstance(value, RunRef):
                ref = value
                if ref.key is None:  # a literal holding references (`_params.Packed`)
                    value = ref.fill(state, self.full_name, ctx)
                    if idx >= 0:  # kept: the blocks inside a graph read it from its cell
                        cells[idx].contexts[ctx] = value
                else:
                    value = state._held.get(ref.key)
                    if value is None and ref.make is not None:
                        # a board: made the first time a block of the run reads it
                        value = state._held[ref.key] = ref.make()
            if isinstance(value, Media):
                # Only the op body gets the raw value; the wrapper is kept
                # beside it for the trace. Nested Media (inside a dict or
                # list) is left alone — rare, and usually intentional.
                if media is None:
                    media = {}
                media[var_name] = value
                value = value.data
            result[var_name] = value
        if media is not None:
            result = _Inputs(result)
            result.media = media
        return result

    def _build_input_cache(self, schema: Any) -> tuple:
        """Resolve each input's cell index and literal fallback for *schema*."""
        full_name = self.full_name
        entries = []
        parts = parts_of(self.inputs)  # read into their literal, never handed over alone
        for var_name, param in self.inputs.items():
            if var_name in parts:
                continue
            fallback = None
            if param.value is not None and not isinstance(param.value, Ref):
                fallback = param.value
            elif param.default is not None:
                fallback = param.default
            entries.append((var_name, schema.get_index(full_name, var_name), fallback))
        self._input_cache = (schema, tuple(entries))
        return self._input_cache

    def get_outputs(self, state: "MemoryState", context_id: str) -> Dict[str, Any]:
        """Read output values from state.

        Reads directly from this op's output variables. Output connections
        (outputs={...}) are resolved by the schema at build time —
        they create refs at the destination, not at this op.

        Args:
            state: Workflow state.
            context_id: Context of this op.
        """
        return {var: state[self.full_name, var, context_id] for var in self.outputs}

    def normalize_trace_io(self, inputs: Dict[str, Any], outputs: Dict[str, Any]) -> tuple:
        """Produce a trace-time view of this op's I/O.

        Called on the trace's own copies — already filtered by
        ``@op(exclude=/include=)`` — each time an ``OpExecution`` is built
        (:meth:`_trace_inputs`, :meth:`_trace_outputs`). Subclasses
        override to add what the trace should show and the raw I/O does
        not: LLMOp adds the rendered request (``messages``) and wraps
        OpenAI chat-format ``image_url`` blocks as ``Media``. The real state
        value is untouched — return new dicts, never edit these in place.

        Built from the filtered copy, so a value hidden from the trace
        cannot come back through something derived from it.

        Default is identity: most ops never override.
        """
        return inputs, outputs

    def _trace_inputs(self, inputs: Dict[str, Any]) -> Dict[str, Any]:
        """The trace's copy of an execution's inputs: filtered, then normalized.
        An input :meth:`get_inputs` unwrapped from a ``Media`` is recorded as
        that ``Media`` — the same bytes, with their type — while it still
        holds those bytes."""
        media = getattr(inputs, "media", None)
        if media:
            inputs = {
                k: (media[k] if k in media and v is media[k].data else v) for k, v in inputs.items()
            }
        normed, _ = self.normalize_trace_io(self._filter_for_trace(inputs), {})
        return normed

    def _trace_outputs(self, outputs: Dict[str, Any]) -> Dict[str, Any]:
        """The trace's copy of an execution's outputs: filtered, then normalized."""
        _, normed = self.normalize_trace_io({}, self._filter_for_trace(outputs))
        return normed

    def _scalar_output_name(self) -> str:
        """Output name to store a non-dict result under.

        The single declared output when there is exactly one — so an op that
        declares `return_keys=["is_short"]` and returns a bare bool lands on
        `is_short`, not on a second name nobody declared. Otherwise the
        conventional fallback.
        """
        outs = [k for k in (self.outputs or {}) if not k.startswith("__")]
        if len(outs) == 1:
            return outs[0]
        return SCALAR_OUTPUT

    def store_result(self, state: "MemoryState", result: Dict[str, Any], context_id: str) -> None:
        """Store result dict into state.

        Uses state[op, var, ctx] = value for O(1) index-based storage.
        Extracts $tags special key for dynamic tagging. After all writes
        commit, calls ``state.advance_step()`` so the checkpointer /
        tracer see a fresh ``step_id`` for the next op's writes.

        A bare return value has already been wrapped into `{output: value}`
        by `_as_result_dict`, so `return False` arrives here as a non-empty
        dict and survives the falsy early-out below. That ordering matters:
        skipping the write would leave the cell unset, which every reader
        downstream sees as "the op did not run" rather than "it said no".
        """
        if not result:
            return

        # Extract $tags before storing (don't store as output variable)
        tags = result.pop("$tags", None)
        if tags:
            state.add_tags(tags)

        for key, value in result.items():
            state[self.full_name, key, context_id] = value

        # Phase 2: bump step_id after this op's outputs commit.
        state.advance_step()

    # =========================================================================
    # 3b. OP-LEVEL CACHE
    # =========================================================================

    def _cache_identity(self) -> Any:
        """What this op computes beyond its inputs, as JSON values.

        Part of every cache key, for this op and for each cached op in the
        same graph: two ops that share a name but differ here never share
        an entry. The default is the op's class and ``specific_metadata``
        (an LLM op's model, a retrieval op's store). A subclass whose
        behaviour lives in code or settings outside those extends it.
        """
        cls = type(self)
        return [f"{cls.__module__}.{cls.__qualname__}", self.specific_metadata]

    def _cache_lookup(self, inputs: Dict[str, Any]) -> Tuple["_cache.CacheStore", bytes]:
        """The store this op caches into and the key of a call with ``inputs``.

        The scope (graph fingerprint, full name, identity) is computed on
        the first call and kept; it is recomputed if a rebuild renamed the op.
        """
        scope = self._cache_scope
        if scope is None or scope[0] != self.full_name:
            digest = _cache.op_scope(self)
            path = self.cache if isinstance(self.cache, str) else None
            scope = self._cache_scope = (self.full_name, digest, path or digest.hex())
        _, digest, store_id = scope
        store = BaseOp._cache_stores.get(store_id)
        if store is None:
            path = self.cache if isinstance(self.cache, str) else None
            store = BaseOp._cache_stores[store_id] = _cache.CacheStore(path)
        return store, _cache.entry_key(self, digest, inputs)

    @staticmethod
    def save_all_caches() -> int:
        """Write every file-backed op cache to its file. Returns entries written."""
        return sum(store.save() for store in BaseOp._cache_stores.values())

    # =========================================================================
    # 4. OBSERVABILITY — logging and metrics
    # =========================================================================

    def _log(
        self,
        request_id: str,
        context_id: Optional[str],
        inputs: Dict[str, Any],
        outputs: Dict[str, Any],
        duration_ms: float,
    ) -> None:
        """Log execution summary with inputs, outputs, and duration."""
        # Check both verbose flag and logger level before formatting
        if self.verbose and LOGGER.isEnabledFor(INFO):
            msg = format_event(
                "op_done",
                request_id=request_id or "unknown",
                op_type=self.type.upper() if isinstance(self.type, str) else str(self.type).upper(),
                full_name=self.full_name,
                context=".".join(context_id)
                if isinstance(context_id, tuple)
                else (context_id or "main"),
                duration_ms=f"{duration_ms:.1f}",
                inputs=format_log_data({k: v for k, v in inputs.items() if not is_board(type(v))}),
                outputs=format_log_data(outputs),
            )
            LOGGER.info(msg)

    def _store_metrics(
        self,
        state: "MemoryState",
        context_id: Optional[str],
        *,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        duration_ms: float = 0,
    ) -> None:
        """Store execution metrics (timing) to state via cached indices."""
        cached = self._metrics_idx
        if cached is not None and cached[0] is state.schema:
            _, st_idx, et_idx, dur_idx = cached
        else:
            fn = self.full_name
            st_idx = state.schema.get_index(fn, "start_time")
            et_idx = state.schema.get_index(fn, "end_time")
            dur_idx = state.schema.get_index(fn, "duration_ms")
            self._metrics_idx = (state.schema, st_idx, et_idx, dur_idx)

        ctx = context_id if context_id is not None else DEFAULT_CONTEXT
        cells = state._cells
        if st_idx >= 0:
            cells[st_idx][ctx] = start_time
        if et_idx >= 0:
            cells[et_idx][ctx] = end_time
        if dur_idx >= 0:
            cells[dur_idx][ctx] = duration_ms

    def _set_core(self, fn: Callable) -> None:
        """Assign core function and resolve bound to a concrete value.

        bound resolution (when None):
          - async coroutine / async generator → "io"
          - sync function / sync generator   → "sync"
        """
        self.core = fn
        self.is_gen = inspect.isasyncgenfunction(fn) or inspect.isgeneratorfunction(fn)
        if self.bound is None and fn is not None:
            is_async = inspect.iscoroutinefunction(fn) or inspect.isasyncgenfunction(fn)
            self.bound = "io" if is_async else "sync"
        if self._policy is not None and self._policy.timeout is not None:
            self._check_timeout(self._policy.timeout)

    def _check_timeout(self, timeout) -> None:
        """Refuse a ``Timeout`` this op cannot honour, naming the fix."""
        if self.bound == "sync":
            raise ValueError(
                f"Op '{self.name}': a timeout cannot stop a plain `def` op, which runs on "
                f'the event loop itself. Make it `async def`, or add bound="cpu" to run it '
                f"in a thread the timeout can abandon."
            )
        if timeout.idle is not None and not self.is_gen:
            raise ValueError(
                f"Op '{self.name}': Timeout(idle=...) is the time between a generator's "
                f"yields, and this op is not a generator. Use Timeout(run=...)."
            )

    async def _exec_with_policy(
        self,
        inputs: Dict[str, Any],
        frame: _Frame,
        state: "MemoryState",
        wf_trace: Any,
        upstreams: List[UpstreamRef],
        ctx: tuple,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """``_exec_core`` under this op's ``retry=`` and ``timeout=``.

        One attempt is one pass over ``_exec_core``. A failed attempt is
        retried when the policy says so and nothing has been yielded yet —
        a generator's items have already been handed on, and a second
        attempt would hand them on again. ``frame.attempt`` and
        ``frame.deadline`` are the attempt running and its deadline, for the
        trace node ``run`` writes and for ``run_context()``; each attempt
        that is retried gets a node of its own here (``_record_retry``).

        Every deadline is entered and left around one ``__anext__``, never
        across a ``yield``: a deadline still armed while the consumer holds
        the item would cancel whatever the consumer's task awaits next.
        """
        retry, timeout = self._policy
        if retry is None and not self._retry_off:
            run_policy = state._run_policy
            retry = run_policy.retry if run_policy is not None else None
        attempts = retry.max_attempts if retry is not None else 1
        run_s = timeout.run if timeout is not None else None
        idle_s = timeout.idle if timeout is not None else None
        loop = asyncio.get_running_loop()
        attempt = 1
        while True:
            started = perf_counter()
            run_at = loop.time() + run_s if run_s is not None else None
            frame.attempt = attempt
            frame.deadline = run_at
            frame.counts = None
            frame.retries = None
            if attempt > 1 and wf_trace is not None and wf_trace._task_listeners:
                wf_trace.emit_task(TaskStarted(self.full_name, ctx, attempt))
            source = self._exec_core(inputs)
            yielded = False
            try:
                while True:
                    if timeout is None:
                        result = await source.__anext__()
                    else:
                        at, which = run_at, "run"
                        if idle_s is not None:
                            idle_at = loop.time() + idle_s
                            if at is None or idle_at < at:
                                at, which = idle_at, "idle"
                        which = f"Timeout({which}={getattr(timeout, which):g})"
                        async with _Deadline(
                            at, f"{self.full_name} ran past {which} and was cancelled"
                        ):
                            result = await source.__anext__()
                    yielded = True
                    yield result
            except StopAsyncIteration:
                return
            except Exception as error:
                if yielded or attempt >= attempts or not retry.retries(error):
                    raise
                delay = retry.delay(attempt, error)
                self._record_retry(
                    state, wf_trace, upstreams, ctx, inputs, attempt, error, started, delay, retry
                )
                # Not holding the run's slots while it waits (`backoff`).
                await backoff(delay, self.name, ctx)
                attempt += 1
            finally:
                await source.aclose()

    async def _exec_core(self, inputs: Dict[str, Any]) -> AsyncGenerator[Dict[str, Any], None]:
        """Unified dispatch — yields one result for normal ops, N for generators.

        Dispatch is based on ``self.bound`` (resolved by ``_set_core``):
          - ``"sync"``: direct call, no await (fastest path)
          - ``"io"``:   await coroutine / async generator
          - ``"cpu"``:  ``asyncio.to_thread()`` for sync, await for async
        """
        core_fn = self.core
        _wrap = self._as_result_dict
        try:
            if self.bound == "sync":
                if self.is_gen:
                    for result in core_fn(**inputs):
                        yield _wrap(result)
                else:
                    yield _wrap(core_fn(**inputs))
            elif (
                self.bound == "cpu" and not self.is_gen and not inspect.iscoroutinefunction(core_fn)
            ):
                yield _wrap(await asyncio.to_thread(core_fn, **inputs))
            elif self.is_gen:
                async for result in core_fn(**inputs):
                    yield _wrap(result)
            else:
                yield _wrap(await core_fn(**inputs))
        except TypeError:
            missing = self._missing_inputs(inputs)
            if not missing:
                raise
            raise TypeError(
                f"{self.name}: no value for {', '.join(repr(m) for m in missing)}: what feeds "
                "it gave None or did not run, and a None is no value. Give the parameter a "
                f"default ({missing[0]}=None) or send a value."
            ) from None

    def _missing_inputs(self, inputs: Dict[str, Any]) -> List[str]:
        """The parameters without a default that the core needs and *inputs* lacks."""
        try:
            sig = inspect.signature(self.core)  # through @wraps to the user's function
        except (TypeError, ValueError):
            return []
        named = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        return [
            p.name
            for p in sig.parameters.values()
            if p.kind in named and p.default is p.empty and p.name not in inputs
        ]

    def _as_result_dict(self, result: Any) -> Any:
        """Wrap a bare return value in the op's single output.

        Every consumer downstream — `store_result`, the error bookkeeping,
        the tracer — indexes the result as a mapping. Normalising once here,
        at the only place a core function's value enters the framework,
        beats teaching each of them about scalars.

        `None` is left alone: it means the op produced nothing, which is
        already what an empty result says. `Interrupt` is a scheduler
        control event, not a value.
        """
        if result is None or isinstance(result, dict) or isinstance(result, Interrupt):
            return result
        return {self._scalar_output_name(): result}

    def _filter_for_trace(self, values: Dict[str, Any]) -> Dict[str, Any]:
        """Copy ``values``, dropping vars this op hides from the trace.

        ``@op(exclude={"trace": ["api_key"]})`` is the documented way to
        keep a secret out of ``handle.trace`` and everything built from it
        (Langfuse, the local HTML consumer, any custom one). It only ever
        reached the checkpoint bus, so the value was excluded from the
        durable log and printed in the trace.

        The no-filter path — every bare ``@op`` — is a plain dict copy.

        Transient vars are summarised rather than copied. A trace node holds
        its inputs and outputs for the life of the run, so copying a
        transient payload here would pin exactly what ``transient=True``
        exists to release — and the eviction would free nothing.

        A board (``operonx.boards``) is left out. It is the whole run's, not a
        value handed to this op: written with every op that holds it, it put
        all it carries, a customer's data included, on every record.
        """
        if any(is_board(type(v)) for v in values.values()):
            values = {k: v for k, v in values.items() if not is_board(type(v))}
        transient_vars = getattr(self, "_transient_vars", None)
        if not self._obs_exclude and not self._obs_include:
            if not transient_vars:
                return dict(values)
            return {
                k: (_summarise_transient(v) if k in transient_vars else v)
                for k, v in values.items()
            }
        return {
            k: (_summarise_transient(v) if transient_vars and k in transient_vars else v)
            for k, v in values.items()
            if should_emit_for_channel(self, k, "trace")
        }

    def _v3_infer_upstreams(
        self,
        state: "MemoryState",
        context_id: Optional[tuple],
    ) -> List[UpstreamRef]:
        """Build the `upstreams` list for this op invocation's `OpExecution`.

        For each declared input, if a `_pull_refs[input_idx]` exists (i.e.
        the input is wired to another op's output), emit one `UpstreamRef`
        pointing at the producer. The producer's ctx is discovered by
        walking `Cell.contexts` the same way `Cell.__getitem__` does —
        that guarantees `from_op_id` matches the producer's actual
        `OpExecution.op_id`, which is `make_op_id(producer_full_name,
        producer_ctx)`.

        Inputs from graph root (no upstream — value came from
        `engine.run(inputs=…)`) get no `UpstreamRef` — they're
        represented as no-upstream leaves in the trace's roots().
        """
        reader_ctx = context_id if context_id is not None else DEFAULT_CONTEXT
        pull_refs = state.schema._pull_refs
        cells = state._cells
        out: List[UpstreamRef] = []
        for var_name in self.inputs:
            idx = state.schema.get_index(self.full_name, var_name)
            if idx < 0 or idx >= len(pull_refs):
                continue
            ref = pull_refs[idx]
            if ref is None or ref.is_output or ref.idx < 0:
                continue
            # Find producer's ctx by mirroring Cell's ctx-walk — deepest
            # ancestor of reader_ctx that has an entry in the producer
            # cell's `contexts` dict.
            producer_cell = cells[ref.idx]
            walker = reader_ctx
            producer_ctx = None
            while walker:
                if walker in producer_cell.contexts:
                    producer_ctx = walker
                    break
                walker = walker[:-1]
            if producer_ctx is None:
                # Value came from the cell's default_value — no runtime
                # producer to attribute this to. Skip.
                continue
            # `ref.source` returns the producer's full_name (see Ref.source).
            # Local name = last dot-segment. Both stored so consumers can
            # display cleanly OR match uniqueness.
            producer_full = ref.source
            producer_local = producer_full.rsplit(".", 1)[-1]
            out.append(
                UpstreamRef(
                    from_op_id=make_op_id(producer_full, producer_ctx),
                    from_op_name=producer_local,
                    from_op_full_name=producer_full,
                    from_key=ref.var,
                    to_key=var_name,
                )
            )
        return out

    def _default_retry(
        self, state: "MemoryState", error: BaseException, yielded: int, attempt: int
    ) -> Any:
        """The run's default ``Retry`` when it retries this failed attempt, else None.

        For an op without a policy of its own (one with ``retry=`` or
        ``timeout=`` runs ``_exec_with_policy``, which reads the default
        itself) that has yielded nothing yet and did not opt out with
        ``retry=False``. Called on the failure path only.
        """
        if yielded or self._policy is not None or self._retry_off:
            return None
        run_policy = state._run_policy
        retry = run_policy.retry if run_policy is not None else None
        if retry is None or attempt >= retry.max_attempts or not retry.retries(error):
            return None
        return retry

    def _record_retry(
        self,
        state: "MemoryState",
        wf_trace: Any,
        upstreams: List[UpstreamRef],
        ctx: tuple,
        inputs: Dict[str, Any],
        attempt: int,
        error: BaseException,
        started: float,
        delay: float,
        retry: Any,
    ) -> None:
        """Log and trace one failed attempt that ``retry=`` is about to repeat.

        Its trace node is the attempt's own: ``attempt=n``, an ``op_id`` of
        ``"<op_id>@<n>"`` — so the attempt that finally answers keeps the
        ``op_id`` the next op's upstream points at — and ``status="retried"``
        with the error kept: an attempt that was run again is not a failure
        of the run. The last attempt of an op that never succeeds is the
        ordinary ``error`` node.
        """
        LOGGER.warning(
            format_event(
                "op_retry",
                request_id=state.request_id or "unknown",
                full_name=self.full_name,
                attempt=str(attempt),
                attempts=str(retry.max_attempts),
                delay=f"{delay:.2f}",
                error=f"{type(error).__name__}: {error}",
            )
        )
        if wf_trace is None:
            return
        frame = _current_frame.get()
        ended = perf_counter()
        wf_trace.record(
            OpExecution(
                op_id=f"{make_op_id(self.full_name, ctx)}@{attempt}",
                op_name=self.name,
                op_full_name=self.full_name,
                ctx=ctx,
                start_time=started,
                end_time=ended,
                inputs=self._trace_inputs(inputs),
                outputs=spent_outputs(error),
                upstreams=upstreams,
                status=STATUS_RETRIED,
                error="".join(traceback.format_exception(type(error), error, error.__traceback__)),
                op_type=str(self.type),
                attempt=attempt,
                attrs=_attrs_of(self, frame),
            )
        )
        if wf_trace._task_listeners:
            wf_trace.emit_task(
                TaskFailed(
                    self.full_name,
                    ctx,
                    attempt,
                    (ended - started) * 1000.0,
                    error=f"{type(error).__name__}: {error}",
                    retrying=True,
                )
            )

    async def run(
        self,
        state: "MemoryState",
        context_id: Optional[str] = None,
    ) -> "AsyncGenerator[tuple[Optional[str], Dict[str, Any]], None]":
        """Execute this op as a uniform async generator.

        Every op — whether it uses ``return`` or ``yield`` — is driven through
        the same three-layer model:

        1. **User function** (``@op``): plain ``return {"k": v}`` or ``yield {"k": v}``.
           No awareness of Frame/EOF.
        2. **``BaseOp.run()``** (this method): wraps the user function via
           ``_exec_core()`` into a uniform async generator that yields
           ``(context_id, result)`` tuples.  Normal op → one yield.
           Generator op → N yields, each in its own stream context ``[i]``.
        3. **``Scheduler._pump()``**: consumes this generator.  Each yield becomes
           a ``Frame`` event on the queue; when the generator exhausts naturally,
           ``_pump`` emits one ``EOF`` event.  The user never writes Frame or EOF.

        Yields:
            ``(context_id, result)`` — one tuple per item produced by the op.
        """
        if not self.enabled:
            # Completed, produced nothing — not "never completed". A bare
            # `return` ends the generator without yielding, and a successor
            # waiting on this op never becomes ready, so disabling one stage
            # silently stalls everything downstream of it. Yielding an empty
            # result lets the graph flow; `store_result` skips a falsy
            # payload, so the consumer reads None for every field this op
            # would have written.
            yield (context_id if context_id is not None else DEFAULT_CONTEXT), {}
            return

        _tracing = state.tracing
        start_time = None
        end_time = None
        perf_start = perf_counter()
        duration_ms = 0.0
        _inputs = {}
        _outputs = {}
        error_msg = None
        # "TypeName: message" of the op's own failure, for a TaskFailed.
        error_text = ""
        # Its type (`operonx.Failed`), for the trace node; set only on failure.
        failed_type = None

        # The frame `_current_frame` held before this op set its own;
        # _MISSING until it does. See the restore in `finally`.
        prev_frame = _MISSING
        idx = 0
        op_started = False
        op_cancelled = False
        ctx_for_end = context_id if context_id is not None else DEFAULT_CONTEXT

        # V3 tracing: `_wf_trace` is None when no consumer is attached
        # (i.e. ExecOp.start() didn't install a WorkflowTrace). All V3
        # code paths guard on `_wf_trace is not None` so the no-tracing
        # case pays only one ContextVar.get. `_v3_upstreams` is computed
        # once at entry and shared across every OpExecution this op emits
        # (streaming ops keep the same upstreams for all yields).
        _wf_trace = _current_trace.get()
        _v3_upstreams: List[UpstreamRef] = []
        # A transient generator emits one span for the whole stream instead
        # of one per yield; these carry the count to that span.
        _transient_yields = 0
        _transient_last_ctx = None
        # A generator's trace inputs, built at its first yield (see there),
        # and the op_id of the record that holds them: every later record of
        # this invocation names it instead of repeating them.
        _trace_in = None
        _trace_in_at = None
        # This invocation as its body sees it (`run_context()`): its ctx, the
        # attempt running, the deadline. Set once the inputs resolve.
        frame = _Frame(self.full_name, ctx_for_end, self, _wf_trace, state._run_info)
        if self.is_gen and not self.transient:
            # A step the body records while producing item i hangs under
            # that item's yield record. A transient generator has one record.
            frame.item = 0

        try:
            if self.delay > 0:
                await asyncio.sleep(self.delay)

            _inputs = self.get_inputs(state, context_id)

            # V3 tracing: upstreams are stable across the op's lifetime,
            # so compute once at entry. Cheap when disabled.
            if _wf_trace is not None:
                _v3_upstreams = self._v3_infer_upstreams(state, context_id)

            # Record timing AFTER inputs resolved — measures actual processing,
            # not time spent waiting for upstream ops in the scheduler queue.
            start_time = datetime.now(timezone.utc) if _tracing else None
            perf_start = perf_counter()

            op_started = True
            # The body reads this invocation through `_current_frame`:
            # `run_context()`, and the ctx InterruptOp, EmitOp and LLMOp
            # stamp on what they emit.
            prev_frame = _current_frame.get()
            _current_frame.set(frame)
            if _wf_trace is not None and _wf_trace._task_listeners:
                _wf_trace.emit_task(TaskStarted(self.full_name, ctx_for_end, 1))

            # Cache check
            if self.cache is not None:
                _cache_store, _cache_key = self._cache_lookup(_inputs)
                _hit = _cache_store.get(_cache_key)
                if _hit is not _cache.MISS:
                    _outputs = _hit
                    self.store_result(state, _outputs, context_id)
                    yield context_id, _outputs
                    return

            base_ctx = context_id if context_id is not None else DEFAULT_CONTEXT
            _yield_start = perf_counter()
            if self._policy is None:
                _source = self._exec_core(_inputs)
            else:
                _source = self._exec_with_policy(
                    _inputs, frame, state, _wf_trace, _v3_upstreams, ctx_for_end
                )
            prefix = self._item_prefix
            # A run's default `retry=` (`ExecOp(retry=)`, `[retry]`) is looked
            # at only here, when an attempt of an op without its own policy
            # failed: an op that does not fail runs the path it always did.
            while True:
                try:
                    async for result in _source:
                        ctx = base_ctx + (f"[{prefix}{idx}]",) if self.is_gen else context_id
                        # Interrupt is a scheduler control event, not a result dict.
                        # Forward it untouched — _pump puts it on the queue as-is.
                        if isinstance(result, Interrupt):
                            yield ctx, result
                            idx += 1
                            if frame.item is not None:
                                frame.item, frame.counts = idx, None
                            _yield_start = perf_counter()
                            continue
                        self.store_result(state, result, ctx)
                        _outputs = result
                        if self.is_gen and _tracing:
                            _yield_end = perf_counter()
                            _now = datetime.now(timezone.utc)
                            self._store_metrics(
                                state,
                                ctx,
                                start_time=_now,
                                end_time=_now,
                                duration_ms=(_yield_end - _yield_start) * 1000,
                            )
                        elif not self.is_gen and _tracing:
                            # Batch ops: record timing BEFORE yield. The yield
                            # suspends this generator until the scheduler resumes
                            # it, inflating duration if measured in finally.
                            _batch_end = perf_counter()
                            end_time = datetime.now(timezone.utc)
                            duration_ms = (_batch_end - perf_start) * 1000
                        if not self.is_gen and self.cache is not None:
                            _cache_store.put(_cache_key, result)
                        # V3 tracing: one OpExecution per yield for generator ops.
                        # ctx already carries the yield sub-index (`("main","[T]","[i]")`),
                        # so op_id is unique per yield → downstream consumers of
                        # yield i produce matching UpstreamRef.from_op_id.
                        if _wf_trace is not None and self.is_gen and self.transient:
                            # A transient op is a stream: one node per yield means
                            # 30,000 spans for a ten-minute call, and every one of
                            # them holds its ctx for the life of the run. Count them
                            # and emit a single span at EOF instead — see the summary
                            # node below.
                            _transient_yields += 1
                            _transient_last_ctx = ctx
                        elif _wf_trace is not None and self.is_gen:
                            _yield_id = make_op_id(self.full_name, ctx)
                            _inputs_from = _trace_in_at
                            if _trace_in is None:
                                _trace_in, _trace_in_at = self._trace_inputs(_inputs), _yield_id
                            _wf_trace.record(
                                OpExecution(
                                    op_id=_yield_id,
                                    op_name=self.name,
                                    op_full_name=self.full_name,
                                    ctx=ctx,
                                    start_time=_yield_start,
                                    end_time=perf_counter(),
                                    # Shallow copies — the op may reuse its dicts —
                                    # with @op(exclude=/include=) applied. Every
                                    # trace consumer reads these, so filtering at
                                    # the source is what makes the filter mean
                                    # anything at all. The inputs are one per
                                    # invocation: every yield shares them, and an
                                    # LLM stream renders its request once, not
                                    # once per frame — and stores it once.
                                    inputs=_trace_in,
                                    inputs_from=_inputs_from,
                                    outputs=self._trace_outputs(result)
                                    if isinstance(result, dict)
                                    else {"_": result},
                                    upstreams=_v3_upstreams,
                                    status=STATUS_OK,
                                    op_type=str(self.type),
                                    is_yield=True,
                                    attempt=frame.attempt,
                                )
                            )
                        yield ctx, result
                        idx += 1
                        if frame.item is not None:
                            frame.item, frame.counts = idx, None
                        _yield_start = perf_counter()
                    break
                except Exception as _failed:
                    _retry = self._default_retry(state, _failed, idx, frame.attempt)
                    if _retry is None:
                        raise
                    _delay = _retry.delay(frame.attempt, _failed)
                    self._record_retry(
                        state,
                        _wf_trace,
                        _v3_upstreams,
                        ctx_for_end,
                        _inputs,
                        frame.attempt,
                        _failed,
                        perf_start,
                        _delay,
                        _retry,
                    )
                    del _failed
                if _handed_off(self.name, ctx_for_end):
                    # Run inline by the scheduler's main loop, which must not
                    # sleep: hand this generator to a task of its own, and
                    # wait there. The main loop's frame is its own again.
                    _current_frame.set(prev_frame)
                    yield ctx_for_end, HandOff(self.name, ctx_for_end, "", {})
                    _current_frame.set(frame)
                await backoff(_delay, self.name, ctx_for_end)
                frame.attempt += 1
                frame.retries = None
                if _wf_trace is not None and _wf_trace._task_listeners:
                    _wf_trace.emit_task(TaskStarted(self.full_name, ctx_for_end, frame.attempt))
                perf_start = _yield_start = perf_counter()
                _source = self._exec_core(_inputs)

        except asyncio.CancelledError:
            # Mark for the OP_END emit below. finally still runs because Python
            # guarantees it on CancelledError. Re-raise so the scheduler sees
            # cancellation propagate through normally (Phase B Interrupt sweep).
            op_cancelled = True
            raise
        except Exception:
            # The one handler for an op's own failure: nothing above this
            # frame sees the exception. The run carries on — one bad op must
            # not end a live call — so the failure is recorded where the
            # caller reads it (`handle.errors`, `"$errors"`), besides the
            # log, the `error` cell and the trace node.
            #
            # ObserveBudgetExceeded is a BaseException subclass and skips
            # this handler by design — the circuit-breaker propagates up
            # to the scheduler and halts the run.

            import sys

            from operonx.core.policy import handled_how, one_line

            said = getattr(sys.exc_info()[1], "http_status", None)
            if isinstance(said, int) and not isinstance(said, bool) and 400 <= said < 500:
                # The project refusing the caller (a 404, a 409), answered with that status: one
                # line, no traceback — the same rule `record_op_error` applies.
                LOGGER.info(
                    format_event(
                        "op_refused",
                        request_id=state.request_id or "unknown",
                        name=self.name,
                        status=said,
                        error=str(sys.exc_info()[1]),
                    ),
                )
            else:
                # The error cell, the trace node and a durable run's journal say it
                # failed, handled or not: only what the log shows differs.
                error_msg = (
                    traceback.format_exc()
                    if LOGGER.isEnabledFor(ERROR)
                    else f"{type(sys.exc_info()[1]).__name__}: {sys.exc_info()[1]}"
                )
                how = handled_how(self)
                if how is not None:
                    # handled (an on_error handler), or an attempt the job tries again:
                    # one line; an unhandled failure logs the traceback
                    LOGGER.warning(
                        format_event(
                            "op_handled",
                            request_id=state.request_id or "unknown",
                            name=self.name,
                            how=how,
                            error=one_line(sys.exc_info()[1]),
                        ),
                    )
                else:
                    LOGGER.error(
                        format_event(
                            "op_error",
                            request_id=state.request_id or "unknown",
                            name=self.name,
                            error=error_msg.rstrip(),
                        ),
                    )
            # Typed here, while it is still an object (`operonx.Failed`): on
            # the failure path only, the run's success path never asks.
            caught = sys.exc_info()[1]
            spent = spent_outputs(caught)
            if spent:  # what the op spent before it failed (an llm block's usage)
                _outputs = spent
            failed = failed_of(caught, attempts=frame.attempt, block=self.name, kind=self.kind)
            failed_type = failed["type"]
            # an error edge takes it: seen, but it does not fail the run
            state.record_op_error(
                self.full_name,
                caught,
                ctx_for_end,
                handled=bool(self._error_routes),
                failed=failed_type,
            )
            error_text = f"{type(caught).__name__}: {caught}"
            # Recorded first, so "$errors" and the trace show it either way.
            # Then an error edge handles it — `errors="raise"` leaves a
            # handled failure alone — or a fail-fast run ends here.
            if self._error_routes:
                yield (
                    ctx_for_end,
                    Failure(self.name, ctx_for_end, error_text, dict(_inputs), failed),
                )
            else:
                run_policy = state._run_policy
                if run_policy is not None and run_policy.fail_fast:
                    raise fail_fast(state, self.full_name, sys.exc_info()[1])

        finally:
            if self.is_gen or not _tracing:
                # Generators: measure total wall-clock time across all yields.
                # Non-tracing: just compute duration for metrics.
                duration_ms = (perf_counter() - perf_start) * 1000
                end_time = datetime.now(timezone.utc) if _tracing else None
            # else: batch ops already set end_time/duration_ms before yield

            self._store_metrics(
                state,
                context_id,
                start_time=start_time,
                end_time=end_time,
                duration_ms=duration_ms,
            )

            # Write error state via cached index
            err_cached = self._error_idx
            if err_cached is not None and err_cached[0] is state.schema:
                err_idx = err_cached[1]
            else:
                err_idx = state.schema.get_index(self.full_name, "error")
                self._error_idx = (state.schema, err_idx)
            if err_idx >= 0:
                ctx_key = context_id if context_id is not None else DEFAULT_CONTEXT
                if error_msg is not None:
                    state._cells[err_idx][ctx_key] = error_msg
                elif "error" not in _outputs:
                    state._cells[err_idx][ctx_key] = None

            if _tracing:
                self._log(state.request_id, context_id, _inputs, _outputs, duration_ms)

            # New tracing: OP_END fires regardless of legacy `_tracing` flag
            # — the emitter is NullEmitter when no pipeline is bound, so this
            # is free in the no-tracer path. Status reflects what happened.
            #
            # Cancel-before-start case (op_started=False): the body never ran,
            # no OP_START was emitted, so we skip OP_END too — no orphan event.
            if op_started:
                if op_cancelled:
                    status = "cancelled"
                elif error_msg is not None:
                    status = "error"
                else:
                    status = "ok"
                # V3 tracing:
                #   - batch ops: emit one OpExecution here (per-yield emit
                #     inside the loop only fires for generators)
                #   - streaming ops: yields already recorded; append one
                #     final OpExecution only for cancelled/errored runs so
                #     the trace shows the failure attempt
                if _wf_trace is not None:
                    v3_status = (
                        STATUS_CANCELLED
                        if op_cancelled
                        else (STATUS_ERROR if error_msg is not None else STATUS_OK)
                    )
                    if self.is_gen and self.transient and _transient_yields:
                        # One span for the stream. `items` is the payload —
                        # the values themselves were summarised or never
                        # copied, which is the whole point.
                        _wf_trace.record(
                            OpExecution(
                                op_id=make_op_id(self.full_name, ctx_for_end),
                                op_name=self.name,
                                op_full_name=self.full_name,
                                ctx=ctx_for_end,
                                start_time=perf_start,
                                end_time=perf_start + duration_ms / 1000.0,
                                inputs=_trace_in or self._trace_inputs(_inputs),
                                outputs={
                                    "_transient_stream": True,
                                    "items": _transient_yields,
                                    "last_ctx": str(_transient_last_ctx),
                                },
                                upstreams=_v3_upstreams,
                                status=v3_status,
                                error=error_msg,
                                failed=failed_type,
                                op_type=str(self.type),
                                attempt=frame.attempt,
                                attrs=_attrs_of(self, frame),
                            )
                        )
                    # A transient op in a stream emits no per-item node on
                    # success: at 30,000 items that is 30,000 spans, each
                    # holding its ctx for the life of the run, and it is the
                    # last linear term once the cells are released. Failures
                    # always emit — a stream you cannot debug is worse than
                    # one you cannot count.
                    should_emit = (
                        (not self.is_gen) and not self.transient
                    ) or v3_status != STATUS_OK
                    if should_emit:
                        _wf_trace.record(
                            OpExecution(
                                op_id=make_op_id(self.full_name, ctx_for_end),
                                op_name=self.name,
                                op_full_name=self.full_name,
                                ctx=ctx_for_end,
                                start_time=perf_start,
                                end_time=perf_start + duration_ms / 1000.0,
                                inputs=_trace_in
                                if _trace_in is not None
                                else self._trace_inputs(_inputs),
                                inputs_from=_trace_in_at,
                                outputs=self._trace_outputs(_outputs)
                                if isinstance(_outputs, dict)
                                else {},
                                upstreams=_v3_upstreams,
                                status=v3_status,
                                error=error_msg,
                                failed=failed_type,
                                op_type=str(self.type),
                                attempt=frame.attempt,
                                attrs=_attrs_of(self, frame),
                            )
                        )
                    if _wf_trace._task_listeners:
                        if v3_status == STATUS_OK:
                            _wf_trace.emit_task(
                                TaskFinished(
                                    self.full_name, ctx_for_end, frame.attempt, duration_ms
                                )
                            )
                        else:
                            _wf_trace.emit_task(
                                TaskFailed(
                                    self.full_name,
                                    ctx_for_end,
                                    frame.attempt,
                                    duration_ms,
                                    error=error_text,
                                    cancelled=op_cancelled,
                                )
                            )
            # Restored by value, not with `ContextVar.reset(token)`: this
            # `finally` does not always run in the context that set it. A
            # generator abandoned by a cancelled pump is closed later by the
            # event loop's async-generator finalizer, in a task of its own,
            # and `reset` refuses a token from another context — the
            # ValueError ended this block there and reached the loop's
            # exception handler on every such cancellation. Setting the
            # previous value reads the same in the right context and is
            # harmless in the finalizer's throwaway one.
            if prev_frame is not _MISSING:
                _current_frame.set(prev_frame)

            if (
                duration_ms > slow_op_ms()
                and LOGGER.isEnabledFor(WARNING)
                and self.type not in _SLOW_EXEMPT
                and not _waits_on_a_resource(self.kind)
                and self.door is None
                and not getattr(self, "is_gen", False)
            ):
                LOGGER.warning(
                    format_event(
                        "op_slow",
                        request_id=state.request_id or "unknown",
                        full_name=self.full_name,
                        duration_ms=f"{duration_ms:.1f}",
                    ),
                )

    # =========================================================================
    # 5. SERIALIZATION — config dict and tracing
    # =========================================================================

    def serialize(self) -> dict:
        """This op as a config dict (see ``GraphOp.serialize``)."""
        is_async = inspect.iscoroutinefunction(self.core)
        is_gen = inspect.isgeneratorfunction(self.core) or inspect.isasyncgenfunction(self.core)
        base = {
            "type": self.type,
            "full_name": self.full_name,
            "name": self.name,
            "func_name": getattr(self.core, "_func_name", getattr(self.core, "__name__", None)),
            "python_callable": self.core,
            "is_async": is_async,
            "is_generator": is_gen,
            "enabled": self.enabled,
            "verbose": self.verbose,
            "stream": self.stream,
            "bound": self.bound,
            "inputs": self._serialize_params(self.inputs),
            "outputs": self._serialize_params(self.outputs),
        }
        if self.cache is not None:
            base["cache"] = self.cache
        if self.delay > 0:
            base["delay"] = self.delay
        return base

    def _serialize_params(self, params: Dict[str, "Param"]) -> dict:
        """Serialize a dict of Params."""
        if not params:
            return {}
        result = {}
        for name, param in params.items():
            entry = {
                "default": param.default,
                "required": param.required,
                "ref": None,
                "run": None,
                "literal": None,
            }
            if isinstance(param.value, Ref):
                entry["ref"] = param.value.serialize()
            elif isinstance(param.value, Packed):
                entry["literal"] = repr(param.value)  # its references are inputs of their own
            elif isinstance(param.value, RunRef):
                entry["run"] = {"key": param.value.key}
            elif param.value is not None:
                entry["literal"] = param.value
            result[name] = entry
        return result

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """Return subclass-specific metadata. Override in subclasses."""
        return {}

    @property
    def metadata(self) -> Dict[str, Any]:
        """Build a metadata dictionary for this op."""

        def get_connect_key(param: Param):
            if isinstance(param.value, Ref):
                return {param.value.source: param.value.var}
            if isinstance(param.value, Packed):
                return repr(param.value)
            if isinstance(param.value, RunRef):
                return {"$run": param.value.key}
            return param.value

        result = {
            "id": self.id,
            "name": self.full_name,
            "type": self.type,  # Already a lowercase string (Literal type)
        }

        if self.description:
            result["description"] = self.description

        if self.inputs:
            result["input_connects"] = {k: get_connect_key(v) for k, v in self.inputs.items()}

        if self.outputs:
            result["output_connects"] = {k: get_connect_key(v) for k, v in self.outputs.items()}

        if self.sources:
            result["sources"] = f"<- ({','.join(self.sources)})"

        if self.targets:
            result["targets"] = f"-> ({','.join(self.targets)})"

        for flag in ["stream", "start", "end"]:
            if getattr(self, flag, False):
                result[flag] = True

        result.update({k: v for k, v in self.specific_metadata.items() if v})

        return result


# Not a back-compat shim either. `START`, `END` and `PARENT` are imported
# from here by nine modules, and the rest are used by this file: `SoftEdge`
# implements `~op`, `DummyOp` backs the sentinels. Deleting the two that no *other*
# module imports breaks this one — which is what happens when you measure
# `from X import Y` and call the answer "usage".
from operonx.core.ops._edges import (  # noqa: E402, F401
    END,
    PARENT,
    START,
    DummyOp,
    SoftEdge,
)
