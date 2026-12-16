"""Parameter resolution and normalization for op inputs/outputs.

Converts raw user-provided values (Refs, literals, op references, wildcards)
into Dict[str, Param] suitable for BaseOp.inputs / BaseOp.outputs.
"""

from typing import Any, Dict

from operonx.core.states.ref import Ref
from operonx.core.states.scratch_ref import ScratchRef
from operonx.core.utils.common import Param


class _Part:
    """Where a reference stood in a literal: the input that now holds it."""

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return f"<{self.name}>"


class Packed(ScratchRef):
    """A list, tuple or dict literal holding references: ``sink(v=[a["x"], 2])``.

    One input is one cell holding one reference, so each reference in the literal becomes an
    input of its own, named by its place (``v[0]``, ``v['k']``): it is wired, ordered, checked
    for scope and drawn as any input is. The op is handed the literal with their values in place
    (``BaseOp.get_inputs``, where a ``SCRATCH[...]`` marker is resolved too: this is one with no
    key), and never the parts themselves. The literal filled is kept in the op's own cell, so the
    blocks inside a graph given one read it as any input of the graph.
    """

    __slots__ = ("shape", "parts")

    def __init__(self, shape: Any, parts: Dict[str, Ref]) -> None:
        self.key = None
        #: The literal, a ``_Part`` where each reference stood.
        self.shape = shape
        #: The inputs made of the references, by name.
        self.parts = parts

    def fill(self, state: Any, op: str, ctx: Any) -> Any:
        """The literal, each part read as *op*'s input at *ctx*."""
        return _filled(self.shape, lambda name: state[op, name, ctx])

    def __repr__(self) -> str:
        return repr(self.shape)


def _filled(value: Any, read: Any) -> Any:
    if isinstance(value, _Part):
        return read(value.name)
    if isinstance(value, dict):
        return {k: _filled(v, read) for k, v in value.items()}
    if isinstance(value, list):
        return [_filled(v, read) for v in value]
    if isinstance(value, tuple):
        return tuple(_filled(v, read) for v in value)
    return value


def pack(key: str, value: Any, parent: Any) -> Any:
    """*value* as given, or a :class:`Packed` when a list, tuple or dict in it holds a reference.

    The walk is total (no depth cap: a cap would let a reference one level past it reach the op
    as a ``Ref`` object). A literal that holds itself is left as it is: there is nothing to
    rebuild, and it cannot have been written by hand around a reference.
    """
    parts: Dict[str, Ref] = {}
    within: set = set()

    def walk(v: Any, path: str) -> Any:
        if isinstance(v, Ref):
            name = key + path
            parts[name] = resolve_value(name, v, parent)
            return _Part(name)
        if not isinstance(v, (dict, list, tuple)) or id(v) in within:
            return v
        within.add(id(v))
        try:
            if isinstance(v, dict):
                # Dict keys need no walk: a Ref is unhashable (it overloads __eq__).
                out = {k: walk(x, f"{path}[{k!r}]") for k, x in v.items()}
            else:
                out = type(v)(walk(x, f"{path}[{i}]") for i, x in enumerate(v))
        finally:
            within.discard(id(v))
        return out

    shape = walk(value, "")
    return Packed(shape, parts) if parts else value


def parts_of(params: Dict[str, Param]) -> frozenset:
    """The names of the inputs made of references in a literal (:class:`Packed`)."""
    return frozenset(
        name for p in params.values() if isinstance(p.value, Packed) for name in p.value.parts
    )


def _with_parts(params: Dict[str, Param]) -> Dict[str, Param]:
    """*params* and, for each :class:`Packed` value, an input per reference in it."""
    for param in list(params.values()):
        value = getattr(param, "value", None)  # the `*` forward marker is an op, not a Param
        if isinstance(value, Packed):
            for name, ref in value.parts.items():
                params.setdefault(name, Param(value=ref))
    return params


def _reject_ref_operands(key: str, ref: Ref) -> None:
    """Raise if ``ref`` combines itself with another Ref (``a["n"] + b["n"]``).

    One param is one cell with one pull-ref, so only ``a["n"]`` is ever
    read; ``b["n"]`` resolved to None and the op failed at run time on
    ``1 + None`` — recorded as an op error, not raised. A branch condition
    reads every Ref it holds (see ``BranchOp._parse_cases``); an op input
    does not, so refuse the form here, where the param name is known.
    """
    refs = ref.get_all_refs()
    if len(refs) < 2:
        return

    names = ", ".join(f"{r.source}.{r.var}" for r in refs)
    raise TypeError(
        f"Input '{key}' reads {len(refs)} values ({names}) through one param. "
        f"An op input holds one Ref, so the others would never be read.\n"
        f"\n"
        f"Pass each as its own param and compute it in an op:\n"
        f"    my_op({key}_a=<a>['n'], {key}_b=<b>['n'], ...)\n"
        f"Only an if_() condition may combine two Refs "
        f"(if_(a['n'] > b['n'], ...))."
    )


def is_op_like(value: Any) -> bool:
    """An op, a graph, or the PARENT marker — the things a param may
    reference. Anything else with a ``name`` attribute is a literal: a
    dataclass bound into a graph at build time is not an op because it
    happens to be called something."""
    if getattr(value, "name", None) == "__PARENT__":
        return True
    return hasattr(value, "name") and hasattr(value, "inputs") and hasattr(value, "outputs")


def resolve_value(key: str, value: Any, parent) -> Any:
    """Convert value to a Ref or keep as a literal.

    Supported formats:
        - some_op → Ref(some_op, key)
        - some_op["other"] → Ref(some_op, "other")
        - Ref(op, "var") → kept as-is
        - PARENT["x"] → Ref(parent, "x")
        - literal → kept as-is
        - a list, tuple or dict holding a Ref → :class:`Packed` (each Ref
          its own input, see :func:`pack`)
    """

    def resolve_parent(source):
        """Resolve PARENT marker to the actual parent op."""
        if hasattr(source, "name") and source.name == "__PARENT__":
            return parent if parent else source
        return source

    # A session given as an input (``inputs={"session": CALL}`` on a block class): the
    # run's live object, by reference, as ``session=CALL`` gives a function block.
    if not isinstance(value, Ref) and type(value).__name__ == "Session":
        from operonx.sessions import Session

        if isinstance(value, Session):
            return value._ref

    # Handle Ref directly — keep transforms + streaming attrs intact
    if isinstance(value, Ref):
        _reject_ref_operands(key, value)
        resolved = resolve_parent(value.raw_source)
        new_ref = Ref(resolved, value.var, value.transforms, optional=value._optional)
        # Preserve streaming modifiers (.parallel(), .collect())
        object.__setattr__(new_ref, "_stream_parallel", value._stream_parallel)
        object.__setattr__(new_ref, "_stream_parallel_max", value._stream_parallel_max)
        object.__setattr__(new_ref, "_stream_collect", value._stream_collect)
        object.__setattr__(new_ref, "_stream_bound", value._stream_bound)
        return new_ref

    # Handle op reference: some_op → Ref(some_op, key)
    if is_op_like(value):
        resolved = resolve_parent(value)
        return Ref(resolved, key)

    return pack(key, value, parent)


def normalize_params(params: Any, parent) -> Dict[str, Param]:
    """Normalize inputs/outputs to Dict[str, Param].

    Supported formats:
        - params=None → {}
        - params={"*": PARENT} → forward all keys from PARENT
        - params={"x": 1, "*": PARENT} → x=1, rest from PARENT
        - params={"var": Param(...)} → kept as-is, resolve value
        - params={"var": some_op} → {"var": Param(value=Ref(some_op, "var"))}
        - params={"var": some_op["other"]} → {"var": Param(value=Ref(some_op, "other"))}
        - params={"var": literal} → {"var": Param(value=literal)}
        - params={("a", "b"): some_op} → expanded to both keys
    """
    if params is None:
        return {}

    result = {}

    if isinstance(params, dict):
        for key, value in params.items():
            # Handle wildcard "*" key - store for later processing in merge_params
            if key == "*":
                # Validate that value is an op reference (PARENT or another op)
                if is_op_like(value):
                    result["__FORWARD_WILDCARD__"] = value
                else:
                    raise ValueError(
                        f"Wildcard '*' key must have an op reference as value (e.g. PARENT), "
                        f"got: {type(value)}"
                    )
                continue

            # Handle tuple keys: {("a", "b"): op} → expand to both
            if isinstance(key, tuple):
                for k in key:
                    resolved_value = resolve_value(k, value, parent)
                    result[k] = Param(value=resolved_value)
            # Handle Param directly
            elif isinstance(value, Param):
                # Resolve value inside Param if present
                if value.value is not None:
                    value.value = resolve_value(key, value.value, parent)
                result[key] = value
            else:
                # Create new Param with resolved value (type auto-inferred)
                resolved_value = resolve_value(key, value, parent)
                result[key] = Param(value=resolved_value)

    return _with_parts(result)


def merge_params(
    schema: Dict[str, Param], user_provided: Dict[str, Any], parent
) -> Dict[str, Param]:
    """Merge schema (from parsing) with user-provided inputs/outputs.

    - If key already exists in schema → assign value only
    - If key is new → create new Param (type auto-inferred)
    - If user_provided has __FORWARD_WILDCARD__ marker → forward keys
      not explicitly defined to the op reference (PARENT)

    Args:
        schema: Dict[str, Param] from parsing (e.g. from function signature).
        user_provided: Dict from user (Ref | literal | Param).
        parent: The parent op for resolving PARENT refs.

    Returns:
        Merged Dict[str, Param].
    """
    # Copy schema to avoid mutating original
    result = {
        k: Param(
            type=v.type,
            required=v.required,
            default=v.default,
            description=v.description,
            value=v.value,
        )
        for k, v in schema.items()
    }

    # Resolve PARENT refs in schema values
    for key, param in result.items():
        if isinstance(param.value, Ref):
            param.value = resolve_value(key, param.value, parent)

    if not user_provided:
        return result

    # Make a copy to avoid mutating the original dict
    user_provided = dict(user_provided)

    # Extract wildcard source if present
    wildcard_source = user_provided.pop("__FORWARD_WILDCARD__", None)

    # Process explicitly provided keys
    explicitly_set = set()
    for key, value in user_provided.items():
        keys = key if isinstance(key, tuple) else (key,)
        for k in keys:
            explicitly_set.add(k)
            if k in result:
                if isinstance(value, Param):
                    result[k].value = (
                        resolve_value(k, value.value, parent) if value.value is not None else None
                    )
                else:
                    result[k].value = resolve_value(k, value, parent)
            elif isinstance(value, Param):
                if value.value is not None:
                    value.value = resolve_value(k, value.value, parent)
                result[k] = value
            else:
                result[k] = Param(value=resolve_value(k, value, parent))

    # Apply wildcard forwarding for remaining keys
    if wildcard_source is not None:
        if hasattr(wildcard_source, "name") and wildcard_source.name == "__PARENT__":
            resolved_source = parent if parent else wildcard_source
        else:
            resolved_source = wildcard_source
        for key in result:
            if key not in explicitly_set:
                result[key].value = Ref(resolved_source, key)

    return _with_parts(result)
