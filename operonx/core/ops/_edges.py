"""Edge classes, DummyOp, and global singletons (START, END, PARENT, SCRATCH).

Provides the edge-connectivity classes and sentinel ops used by the
``>>`` / ``>`` operator syntax for wiring ops in a GraphOp.
"""

from typing import TYPE_CHECKING, Any  # noqa: F401 — Any used in string annotations

from operonx.core.ops._utils import _set_wildcard_outputs
from operonx.core.ops.base import BaseOp, _no_graph_for
from operonx.core.states._scratch_var import _current_state_var
from operonx.core.states.scratch_ref import ScratchRef
from operonx.core.utils.context import get_current

if TYPE_CHECKING:
    from operonx.core.ops.base import BaseOp as _BaseOp


class SoftEdge:
    """Marker for soft-edge connection. Use ``~op`` syntax."""

    __slots__ = ["op"]

    def __init__(self, op: "_BaseOp"):
        self.op = op

    @property
    def name(self) -> str:
        return self.op.name

    def __rrshift__(self, other):
        add_edge = getattr(self.op.parent, "add_edge", None)
        if isinstance(other, list):
            if add_edge is not None:
                for item in other:
                    edge_type = "condition" if getattr(item, "type", None) == "branch" else "normal"
                    add_edge(item.name, self.op.name, edge_type, soft=True)
            return self.op
        elif getattr(other, "name", None) is not None:
            edge_type = "condition" if getattr(other, "type", None) == "branch" else "normal"
            if add_edge is not None:
                add_edge(other.name, self.op.name, edge_type, soft=True)
            return self.op
        return NotImplemented

    def __rshift__(self, other):
        return self.op.__rshift__(other)


class _AfterEnd:
    """What ``END >> op`` evaluates to: ``>> next`` continues the chain.

    ``END >> a >> b`` runs ``a``, then ``b``, once each, after the whole run.
    There are no edges: the runtime calls them in order, and a failing op
    stops the ones after it (they may read its output).
    """

    __slots__ = ["op"]

    def __init__(self, op):
        self.op = op

    def __rshift__(self, other):
        return END._end_op(other, after=self.op)

    def __gt__(self, other):
        raise TypeError(
            f"`END >> {self.op.name} > ...`: the ops after END run in order, one after "
            f"the other: write `>>`."
        )


class _IntoEnd:
    """What ``a >> END`` evaluates to. ``a >> END >> op`` would read as
    "op runs after a", which it does not: the op after END runs after the
    whole run. Refused, so the line says what it means."""

    __slots__ = ["source"]

    def __init__(self, source):
        self.source = source

    def _refuse(self, other):
        name = getattr(other, "name", "op")
        raise TypeError(
            f"`{self.source} >> END >> {name}` reads as '{name} runs after {self.source}', "
            f"but an op after END runs once after the whole run, however it ended. "
            f"Write it as its own line: `END >> {name}`."
        )

    __rshift__ = __gt__ = _refuse


class DummyOp(BaseOp):
    """Sentinel op used as START, END, and PARENT markers."""

    type = "dummy"

    def __init__(self, name: str):
        super().__init__(name=name)

    def declare(
        self,
        *,
        reducers: "dict | None" = None,
        allow_race: "bool | list | tuple | set" = False,
        **vars: "Any",
    ) -> None:
        """Declare shared vars on the current graph, with optional reducers.

        Shared vars persist across all stream contexts within the graph. Normal
        PARENT vars are copied per stream context. When a reducer is registered
        for a var, concurrent/repeated writes to its shared cell go through
        ``reducer(old, new)`` instead of overwriting. Without a reducer, shared
        cell writes use last-write-wins semantics.

        Args:
            reducers: Optional ``{var_name: fn}`` mapping. Each ``fn`` is a
                ``(old, new) -> merged`` reducer applied at cell write time.
                Every key MUST be one of the vars declared in this call
                (build-time check).
            allow_race: Two ops that may run at once writing a declared cell
                without a reducer fail the build: the cell keeps whichever
                write lands last. ``True`` says that is intended for every
                var of this call; a list names some of them.
            **vars: ``var_name=initial_value`` declarations. Same semantics as
                ``PARENT.shared()``.

        Raises:
            TypeError: if called on anything other than PARENT.
            RuntimeError: if called outside a ``@graph`` body.
            ValueError: if a reducer key is not in the declared vars.

        Usage::

            from operonx.reducers import add_messages

            @graph
            def agent():
                PARENT.declare(
                    count=0,
                    messages=[],
                    reducers={"messages": add_messages},
                )
        """
        if self.name != "__PARENT__":
            raise TypeError("declare() can only be called on PARENT")
        current_graph = get_current()
        if current_graph is None:
            raise RuntimeError("PARENT.declare() must be called inside a @graph function body")

        reducers = reducers or {}
        if not isinstance(reducers, dict):
            raise TypeError(f"declare() reducers must be a dict, got {type(reducers).__name__}")

        # E4: reducer keys must reference declared vars
        unknown = set(reducers) - set(vars)
        if unknown:
            raise ValueError(
                f"declare() reducers reference undeclared vars: {sorted(unknown)}. "
                f"declared vars: {sorted(vars)}"
            )

        if not hasattr(current_graph, "_shared_vars"):
            current_graph._shared_vars = {}
        current_graph._shared_vars.update(vars)

        if not hasattr(current_graph, "_reducer_vars"):
            current_graph._reducer_vars = {}
        current_graph._reducer_vars.update(reducers)

        if allow_race is True:
            racy = set(vars)
        elif allow_race is False:
            racy = set()
        elif isinstance(allow_race, (list, tuple, set, frozenset)):
            racy = set(allow_race)
            unknown = racy - set(vars)
            if unknown:
                raise ValueError(
                    f"declare() allow_race names undeclared vars: {sorted(unknown)}. "
                    f"declared vars: {sorted(vars)}"
                )
        else:
            raise TypeError(
                f"declare() allow_race takes True or a list of var names, got {allow_race!r}"
            )
        if not hasattr(current_graph, "_race_vars"):
            current_graph._race_vars = set()
        current_graph._race_vars.update(racy)

    # NOTE (1.0.0): ``PARENT.shared(**vars)`` was removed. Use
    # ``PARENT.declare(**vars, reducers={...})`` instead — same shared-cell
    # semantics plus optional reducers on fan-in writes.

    def __invert__(self):
        """``~START`` / ``~END`` / ``~PARENT`` — refused.

        ``~`` is a statement about *ready-counting*: it makes the target
        fire when any one soft predecessor completes. A sentinel has no
        ready-count to modify.

        ``~END`` in particular reads like it means something and never did:
        edges into END are unconditionally soft already, and END is output
        forwarding at build time rather than a node the scheduler waits on.
        """
        raise TypeError(
            f"`~{self.name}` is meaningless — {self.name} is a sentinel, not a "
            f"node with a ready-count. Write `>> {self.name}` instead. "
            f"(Edges into END are already soft; `~END` never did anything.)"
        )

    def __rshift__(self, other):
        if isinstance(other, SoftEdge):
            raise TypeError(
                f"Cannot use soft edge (~) with {self.name}.\n"
                f"  Wrong: {self.name} >> ~op\n"
                f"  Right: {self.name} >> op"
            )

        if self == START:
            current_graph = get_current()
            if current_graph and hasattr(current_graph, "add_edge"):
                if isinstance(other, list):
                    for item in other:
                        for name in self._start_targets(item):
                            current_graph.add_edge(self.name, name)
                    return other
                elif hasattr(other, "name"):
                    for name in self._start_targets(other):
                        current_graph.add_edge(self.name, name)
                    return other
        if self == END:
            return self._end_op(other)
        return super().__rshift__(other)

    def _end_op(self, other, after=None):
        """``END >> op``: *op* runs once, after every other op of the run has
        finished, however the run ended — the runtime calls it, nothing
        flows into it. ``END >> a >> b``: a chain, run in order (``after``
        is the op before *other*). One chain per root graph
        (``Scheduler.run``)."""
        if isinstance(other, list):
            raise TypeError(
                "`END >> [a, b]`: the ops after END are one chain, run in order: "
                "`END >> a >> b`. To run steps side by side, make them a subgraph call."
            )
        if getattr(other, "type", None) == "branch":
            raise TypeError("`END >> if_(...)`: an op after END is one op; branch inside it.")
        current_graph = get_current()
        if not (current_graph and hasattr(current_graph, "_finals")):
            raise TypeError("`END >> op` is written inside a @graph body.")
        finals = current_graph._finals
        if after is None and finals:
            raise TypeError(
                f"graph {current_graph.name!r} already runs {' >> '.join(finals)} after END; "
                f"one chain runs there. Continue it: `END >> {' >> '.join(finals)} >> "
                f"{other.name}`."
            )
        if other.name not in current_graph._ops:
            raise ValueError(f"op {other.name!r} is not in graph {current_graph.name!r}")
        if other.name in finals:
            raise TypeError(f"op {other.name!r} is already in the chain after END; it runs once.")
        finals.append(other.name)
        return _AfterEnd(other)

    def _start_targets(self, other) -> list:
        """The ops ``START >> other`` makes entries.

        Normally *other* itself. But ``START >> if_(is_big(n=x), a)`` is a
        branch on an inline predicate: the predicate has to run first, and
        with START wired to the branch it had no incoming edge, never ran,
        and the branch read an unset cell — every call took the else arm.
        Start the predicate instead; it already has its edge onward to the
        branch. Same rule as ``BaseOp.__rshift__``.
        """
        entries = self._condition_entries(other)
        return [p.name for p in entries] if entries else [other.name]

    def __rrshift__(self, other):
        current_graph = get_current()
        if current_graph and hasattr(current_graph, "add_edge"):
            if self == START:
                if isinstance(other, list):
                    for item in other:
                        current_graph.add_edge(self.name, item.name)
                elif hasattr(other, "name"):
                    current_graph.add_edge(self.name, other.name)
                return self

            elif self == END:
                if isinstance(other, list):
                    for item in other:
                        _set_wildcard_outputs(item)
                        current_graph.add_edge(item.name, self.name)
                    return _IntoEnd(", ".join(getattr(i, "name", "?") for i in other))
                elif hasattr(other, "name"):
                    _set_wildcard_outputs(other)
                    current_graph.add_edge(other.name, self.name)
                    return _IntoEnd(other.name)
                return self

        elif self in (START, END) and (isinstance(other, list) or hasattr(other, "name")):
            _no_graph_for(f"{getattr(other, 'name', '[...]')} >> {self.name}")
        return self

    def __rlshift__(self, other):
        if self == END:
            current_graph = get_current()
            if current_graph and hasattr(current_graph, "add_edge"):
                if isinstance(other, list):
                    for item in other:
                        _set_wildcard_outputs(item)
                        current_graph.add_edge(item.name, self.name)
                    return self
                elif hasattr(other, "name"):
                    _set_wildcard_outputs(other)
                    current_graph.add_edge(other.name, self.name)
                    return self
        return self

    def __gt__(self, other):
        if self == END:
            raise TypeError(
                "`END > op`: the op after END is not reached by an edge, soft or hard — "
                "the runtime calls it. Write `END >> op`."
            )
        if self == START:
            current_graph = get_current()
            if current_graph and hasattr(current_graph, "add_edge"):
                if isinstance(other, list):
                    for item in other:
                        for name in self._start_targets(item):
                            current_graph.add_edge(self.name, name, soft=True)
                    return other
                elif hasattr(other, "name"):
                    for name in self._start_targets(other):
                        current_graph.add_edge(self.name, name, soft=True)
                    return other
        return super().__gt__(other)

    def __rgt__(self, other):
        current_graph = get_current()
        if current_graph and hasattr(current_graph, "add_edge"):
            if self == END:
                if isinstance(other, list):
                    for item in other:
                        _set_wildcard_outputs(item)
                        current_graph.add_edge(item.name, self.name, soft=True)
                elif hasattr(other, "name"):
                    _set_wildcard_outputs(other)
                    current_graph.add_edge(other.name, self.name, soft=True)
                return self
        return self


#: Where a graph begins: ``START >> first_block``.
START = DummyOp("__START__")
#: Where a graph ends: ``last_block >> END``.
END = DummyOp("__END__")
#: The graph's own inputs and outputs: ``PARENT["query"]`` reads one, ``outputs={"*": PARENT}`` writes.
PARENT = DummyOp("__PARENT__")


class ScratchAccessor:
    """Dict-like accessor for per-call scratch space.

    - Inside an op body (ContextVar bound): reads/writes the live scratch
      dict on the current MemoryState.
    - At graph-construction time (ContextVar unbound): ``__getitem__`` returns
      a ``ScratchRef`` marker, post-resolved by ``BaseOp.get_inputs()``.
      ``__setitem__`` raises — write-outside-run is a programming error.
    """

    __slots__ = ()

    def __getitem__(self, key: str):
        try:
            state = _current_state_var.get()
        except LookupError:
            return ScratchRef(key)
        return state._scratch.get(key)

    def __setitem__(self, key: str, value) -> None:
        try:
            state = _current_state_var.get()
        except LookupError as e:
            raise RuntimeError(
                f"SCRATCH[{key!r}] = ... called outside an active run. "
                "Write SCRATCH inside an @op body, or seed via "
                "engine.start(scratch={...})."
            ) from e
        state._scratch[key] = value
        # Phase 2b3 B1: fire the scratch bus so checkpointers/tracers see
        # SCRATCH mutations too. Fast path when no observer subscribed.
        state._notify_scratch(key, value)

    def __delitem__(self, key: str) -> None:
        try:
            state = _current_state_var.get()
        except LookupError as e:
            raise RuntimeError(f"del SCRATCH[{key!r}] called outside an active run.") from e
        state._scratch.pop(key, None)

    def __contains__(self, key: str) -> bool:
        try:
            state = _current_state_var.get()
        except LookupError:
            return False
        return key in state._scratch

    def get(self, key: str, default: Any = None) -> Any:
        """Read ``key``, or ``default`` when it is absent.

        ``SCRATCH[key]`` already returns ``None`` for a missing key, so
        this adds nothing but the idiom people reach for first. Without
        it, ``SCRATCH.get("k")`` raised ``AttributeError`` from inside an
        op body — where ``BaseOp.run`` records it into state rather than
        raising, so it surfaced as an op error rather than an obvious typo.

        Outside a run this returns ``default`` rather than a
        :class:`ScratchRef`: a ref is a *wiring* marker and ``get()`` with
        a default reads as a value lookup, so returning one would smuggle
        a marker into a place expecting data.
        """
        try:
            state = _current_state_var.get()
        except LookupError:
            return default
        return state._scratch.get(key, default)

    def keys(self):
        """Keys currently in scratch — empty outside a run."""
        try:
            state = _current_state_var.get()
        except LookupError:
            return ()
        return tuple(state._scratch)

    def items(self):
        """``(key, value)`` pairs — a snapshot, empty outside a run."""
        try:
            state = _current_state_var.get()
        except LookupError:
            return ()
        return tuple(state._scratch.items())


#: Per-call scratch space, a dict-like shared by the ops of one run: ``SCRATCH["k"]``.
SCRATCH = ScratchAccessor()
