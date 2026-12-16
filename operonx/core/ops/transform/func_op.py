"""FuncOp — execute a Python function as a workflow op."""

import ast
import copy
import inspect
import linecache
import textwrap
import warnings
import weakref
from dataclasses import dataclass
from functools import wraps
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Optional,
    Tuple,
    get_origin,
)

from operonx.core.configs.op_config import OpType
from operonx.core.kinds import door_of
from operonx.core.loggings import LOGGER
from operonx.core.ops._cache import code_digest
from operonx.core.ops._shortcuts import configurer
from operonx.core.ops.base import (
    SCALAR_OUTPUT,
    BaseOp,
    split_shorthand_kwargs,
)
from operonx.core.policy import Retry, Timeout, op_policy
from operonx.core.run_values import NAMES as _RUN_NAMES
from operonx.core.utils.auto_name import register_skip
from operonx.core.utils.common import Param


def op(
    func: Optional[Callable] = None,
    *,
    bound: Optional[str] = None,
    cache: Optional[Any] = None,
    delay: float = 0,
    exclude: Optional[Any] = None,
    include: Optional[Any] = None,
    observe_max: Optional[int] = None,
    transient: bool = False,
    show_keys: Optional[Any] = None,
    door: Optional[str] = None,
    retry: Optional[Retry] = None,
    timeout: Optional[Timeout] = None,
    session: Optional[Any] = None,
    verb: Optional[str] = None,
) -> Any:
    """Decorator that turns a plain function into a FuncOp factory.

    Can be used bare or with keyword arguments::

        @op
        def double(x: int):
            return {"result": x * 2}

        @op(bound="cpu")
        def heavy_compute(data: list):
            return {"result": process(data)}

        @op(bound="io")
        async def call_api(url: str):
            return {"data": await fetch(url)}

        # Phase 2 observability filter (Checkpointer + Tracer both respect these):
        @op(exclude=["tokens"])              # skip these vars in both observers
        @op(include=[])                      # silence entire op (allowlist of nothing)
        @op(exclude={"trace": ["pii"]})      # per-observer split (dict form)
        @op(observe_max=10_000)              # circuit breaker: raise if op emits > N events

    Args:
        bound: Execution bound hint for the scheduler.
            ``None`` (default) auto-detects: async → ``"io"``, sync → ``"sync"``.
            ``"sync"``  — inline dispatch, no asyncio task (fastest).
            ``"io"``    — asyncio task, for network/disk I/O.
            ``"cpu"``   — asyncio.to_thread(), for heavy compute (C extensions release GIL).
        exclude: Vars to hide from observers. ``list[str]`` applies to both trace and
            checkpoint; ``{"trace": [...], "checkpoint": [...]}`` splits per observer.
            Mutually exclusive with ``include=``.
        include: Vars to expose to observers (allowlist). Same shapes as ``exclude``.
            ``include=[]`` silences the op entirely.
        transient: This op's per-item outputs are stored, delivered, then
            evicted when the consuming context finishes, instead of being kept
            for the life of the run. For high-rate streams — a socket reader,
            an audio chunker — where retaining every item is the difference
            between a flat run and one that grows without bound.

            Transience propagates along pull refs: a cell that caches a pull
            from a transient port is itself transient, so declaring it once on
            the producer stops the whole chain from retaining. Incompatible
            with ``Ref.collect()``, which buffers until EOF by definition.
        observe_max: Per-op circuit breaker. If the op emits more than this many
            events in a single run, :class:`ObserveBudgetExceeded` is raised so
            runaway generators (e.g. streaming frame sources) fail loudly instead
            of quietly bloating the checkpointer.
        show_keys: The output key (or keys) that stand for this op — what a viewer
            prints for it when it has room for one line instead of a port
            list. ``@op(show_keys="text")`` declares it; ``my_op(..., show_keys="text")``
            at the call site overrides. Unset, the viewer picks from the
            dataflow.
        door: ``"ingress"`` or ``"egress"`` — this op is where a served graph
            meets its caller: it reads the session (``current_connection()``)
            or writes to it. ``@op(door="egress")`` on a project's own door
            op is all a service and the studio need to find it; the built-in
            ``ingress()`` / ``egress()`` declare it the same way.
        verb: A door's verb, one of its kind's (``trigger``: ``http``, ``websocket``,
            ``webhook``, ``schedule``, ``queue``; ``reply``: ``whole``, ``stream``):
            ``@trigger(verb="schedule")`` is a door with its timer inside. It names what the
            block does for the picture and the lint; the block runs as any door.
        retry: ``Retry(...)`` — run the op again when it fails with an error
            worth another try (by default a timeout, a connection error, an
            HTTP 429 or 5xx), after a growing pause. A generator is retried
            only before its first yield.
        timeout: ``Timeout(run=..., idle=...)`` — a deadline per attempt; an
            op past it fails with ``TimeoutError``. A plain ``def`` op needs
            ``bound="cpu"`` for it. ``my_op(x=..., retry=..., timeout=...)``
            overrides either for one use of the op.
        session: ``Session(...)`` (operonx 2) — the op gets the run's live
            object of that session as its parameter ``session``, by
            reference: no node and no dispatch are added. ``my_op(...,
            session=CALL)`` gives it for one use of the op.
    """
    if door not in (None, "ingress", "egress"):
        raise ValueError(f"@op(door=...) must be 'ingress' or 'egress', got {door!r}")
    if verb is not None:
        _check_verb(door, verb)
    # Checked here so a bad value fails where the op is declared.
    op_policy(retry, timeout)
    # Validate observability config at decoration time so the raise
    # surfaces where the op is declared, not where it runs.
    from operonx.core.ops.base import _normalise_observability

    _decl_exclude, _decl_include = _normalise_observability(exclude, include)

    def decorator(fn):
        if session is not None:
            _check_session(fn, session)
        _snapshot_source(fn)
        module = fn.__module__ or ""
        if module in ("__main__", "") or "." not in module:
            fn._func_name = fn.__name__
        else:
            fn._func_name = f"{module}.{fn.__name__}"
        if bound is not None:
            fn._op_bound = bound
        if cache is not None:
            fn._op_cache = cache
        sig = inspect.signature(fn)
        # a keyword the function takes is its input, never an op setting
        own = frozenset(
            name
            for name, p in sig.parameters.items()
            if p.kind not in (p.VAR_KEYWORD, p.VAR_POSITIONAL)
        )
        # `now` / `seed`: given by the run when not wired (operonx.core.run_values)
        asks = tuple((name, sig.parameters[name].annotation) for name in _RUN_NAMES if name in own)

        @wraps(fn)
        def wrapper(**kwargs):
            return _build(kwargs, {})

        def _build(kwargs, settings):
            _refuse_inside_op_body(fn)
            mappings, init_kwargs = split_shorthand_kwargs(kwargs, {"return_keys"}, own=own)
            init_kwargs.update(settings)
            if session is not None or "session" in mappings:
                _bind_session(fn, mappings, session)
            op_bound = init_kwargs.pop("bound", bound)
            op_delay = init_kwargs.pop("delay", delay)
            # Per-call kwargs override the @op-decoration filter, if provided.
            call_exclude = init_kwargs.pop("exclude", None)
            call_include = init_kwargs.pop("include", None)
            call_observe_max = init_kwargs.pop("observe_max", observe_max)
            op_transient = init_kwargs.pop("transient", transient)
            op_show_keys = init_kwargs.pop("show_keys", show_keys)
            op_door = init_kwargs.pop("door", door)
            if asks and op_door is None:
                _bind_run_values(fn, asks, mappings)
            op_retry = init_kwargs.pop("retry", retry)
            op_timeout = init_kwargs.pop("timeout", timeout)
            eff_exclude = call_exclude if call_exclude is not None else exclude
            eff_include = call_include if call_include is not None else include
            return FuncOp(
                code_fn=fn,
                bound=op_bound,
                delay=op_delay,
                exclude=eff_exclude,
                include=eff_include,
                observe_max=call_observe_max,
                transient=op_transient,
                show_keys=op_show_keys,
                door=op_door,
                retry=op_retry,
                timeout=op_timeout,
                _mappings=mappings or None,
                **({"verb": verb} if verb is not None else {}),
                **init_kwargs,
            )

        register_skip(wrapper)
        register_skip(_build)
        wrapper.__wrapped__ = fn
        wrapper.configure = configurer(_build, fn.__name__)
        return wrapper

    if func is not None:
        # @op without parentheses
        return decorator(func)
    # @op(bound="cpu") with parentheses
    return decorator


def _check_verb(door: Optional[str], verb: str) -> None:
    """``verb=`` is a door's, and one of its kind's verbs."""
    from operonx.core.kinds import get_kind

    if door is None:
        raise TypeError("verb= is a door's: @trigger(verb=...) or @reply(verb=...)")
    kind = get_kind("trigger" if door == "ingress" else "reply")
    if verb not in kind.verbs:
        raise ValueError(f"@{kind.name}(verb=...) is one of {', '.join(kind.verbs)}; got {verb!r}")


def _session_type() -> type:
    from operonx.sessions import Session

    return Session


def _check_session(fn: Callable, session: Any) -> None:
    """``session=`` names a ``Session``, and the function takes its live object."""
    if not isinstance(session, _session_type()):
        raise TypeError(f"{fn.__name__}: session= is a Session(...), got {session!r}")
    if "session" not in inspect.signature(fn).parameters:
        raise TypeError(
            f"{fn.__name__} declares session={session.name!r}: it takes the live object as its "
            f"parameter `session`: def {fn.__name__}(..., session)"
        )


def _bind_session(fn: Callable, mappings: dict, declared: Any) -> None:
    """The input ``session`` bound to the run's live object: the one given where the op is
    called (``my_op(..., session=CALL)``), else the decorator's."""
    given = mappings.get("session")
    if isinstance(given, _session_type()):
        _check_session(fn, given)
        mappings["session"] = given._ref
    elif given is None and declared is not None:
        mappings["session"] = declared._ref


def _bind_run_values(fn: Callable, asks: tuple, mappings: dict) -> None:
    """A pure block's ``now`` / ``seed`` not wired where it is used: the run's value."""
    from operonx.core.run_values import run_value_for

    for name, ann in asks:
        if name not in mappings:
            empty = ann is inspect.Parameter.empty
            mappings[name] = run_value_for(name, None if empty else ann, fn.__name__)


def _block(what: str, door: Optional[str]) -> Callable:
    """``@transform``, ``@trigger`` or ``@reply``: ``@op`` with the kind given by the name."""

    def decorator(func: Optional[Callable] = None, **options: Any) -> Any:
        refused = ("door",) + (("session", "verb") if door is None else ())
        taken = [key for key in refused if key in options]
        if taken == ["session"]:
            raise TypeError(
                f"@{what} takes no session=: a transform reads no session; a block that "
                f"changes one is a session operation (@<session>.writes)"
            )
        if taken:
            raise TypeError(f"@{what} takes no {taken[0]}=: the name says what the block is")
        if door is not None:
            options["door"] = door
        return op(func, **options)

    decorator.__name__ = decorator.__qualname__ = what
    return decorator


transform = _block("transform", None)
transform.__doc__ = """A pure function block: kind ``transform`` (``V2_BLOCK_CONTRACTS.md``, ``transform``).

    ::

        @transform
        def format(conversation: Conversation) -> dict:
            return {"content": conversation.format()}

    Takes what ``@op`` takes, but ``door=``. A transform does no I/O: no database, network,
    file, subprocess, clock or randomness without a seed; a block that reads or writes a
    store is a store operation (``@<store>.reads`` / ``.writes``). ``@op``
    stays through 2.x as the 1.x name, and behaves as it always did.
    """

trigger = _block("trigger", "ingress")
trigger.__doc__ = """A door that takes the caller's items into a running graph: kind ``trigger``.

    The 2.0 name for ``@op(door="ingress")``. A project writes one only for a hot block on
    the caller's connection (``transient=True``, ``V2_BLOCK_CONTRACTS.md`` §1.8); any other
    door is the library's (``operonx.app.serve.ingress``). Takes what ``@op`` takes, but
    ``door=``.
    """

reply = _block("reply", "egress")
reply.__doc__ = """A door that answers whoever started the run: kind ``reply``.

    The 2.0 name for ``@op(door="egress")``. A project writes one only for a hot block on the
    caller's connection (§1.8); any other door is the library's (``operonx.app.serve.egress``).
    Takes what ``@op`` takes, but ``door=``.
    """


def _snapshot_source(fn: Callable) -> None:
    """Keep the lines of ``fn``'s file as they are now, when it is decorated.

    An op's outputs are read from its source, but only when a graph first
    builds the op — maybe long after import. ``inspect.getsource`` reads the
    file on disk at that moment, at the line numbers the code was compiled
    with: a file edited or pulled in between (a deploy before the restart)
    gave the lines of some other code, the op declared no outputs, and its
    first run failed with ``(<op>, <key>) not found in schema``. The lines
    are linecache's list, shared by every op of the module, not a copy.
    """
    try:
        filename = inspect.getsourcefile(fn)
    except TypeError:
        return
    if not filename:
        return
    linecache.checkcache(filename)  # drop lines cached before the file changed
    lines = linecache.getlines(filename, getattr(fn, "__globals__", None))
    if lines:
        try:
            fn._op_source_lines = lines
        except (AttributeError, TypeError):  # a builtin or a slotted callable
            pass


def _source_of(func: Callable) -> str:
    """``inspect.getsource(func)``, from the lines kept at decoration when there are."""
    lines = getattr(func, "_op_source_lines", None)
    code = getattr(func, "__code__", None)
    if lines and code is not None and 0 < code.co_firstlineno <= len(lines):
        return "".join(inspect.getblock(lines[code.co_firstlineno - 1 :]))
    return inspect.getsource(func)


def _refuse_inside_op_body(fn: Callable) -> None:
    """Calling an ``@op`` function builds a graph node. In an op body that
    is running, with no graph being built, the caller meant to run it — and
    would get a ``FuncOp`` back instead of a result, silently."""
    from operonx.core.runtime import _current_frame

    if _current_frame.get() is None:
        return
    from operonx.core.ops.graph.graph_op import GraphOp

    if GraphOp.get_current_graph() is not None:
        return
    name = fn.__name__
    raise TypeError(
        f"{name}(...) was called inside a running op. Calling an @op function builds a graph "
        f"node; it does not run the function. Run it as a step of this run with "
        f"`await operonx.invoke({name}, ...)`, or call the plain function "
        f"`{name}.__wrapped__(...)`."
    )


TYPE_MAP = {
    "str": str,
    "string": str,
    "int": int,
    "integer": int,
    "float": float,
    "bool": bool,
    "boolean": bool,
    "list": list,
    "List": list,
    "dict": dict,
    "Dict": dict,
    "any": Any,
    "Any": Any,
}


def parse_default_value(value_str: str, param_type: type) -> Any:
    """Parse chuỗi giá trị mặc định thành type phù hợp.

    Trả về None nếu parse thất bại.
    """
    value_str = value_str.strip()

    # Xử lý chuỗi rỗng
    if not value_str:
        if param_type == list:
            return []
        elif param_type == dict:
            return {}
        elif param_type == str:
            return ""
        return None

    try:
        if param_type == bool:
            return value_str.lower() in ("true", "1", "yes")
        elif param_type == int:
            return int(value_str)
        elif param_type == float:
            return float(value_str)
        elif param_type == list:
            return []
        elif param_type == dict:
            return {}
        else:
            return value_str  # str hoặc Any
    except (ValueError, TypeError):
        return None


def parse_comment(comment: str) -> tuple:
    """Parse comment dạng '(type) description' hoặc '(type=default) description'.

    Chỉ nhận diện các type đã biết trong ngoặc đơn ở ĐẦU comment.

    Ví dụ:
        '(str) greeting message' -> (str, None, 'greeting message')
        '(int=0) the count' -> (int, 0, 'the count')
        '(bool=true) enabled flag' -> (bool, True, 'enabled flag')
        'just a description' -> (Any, None, 'just a description')
        'use (carefully) here' -> (Any, None, 'use (carefully) here')
    """
    comment = comment.strip()
    default = None

    if comment.startswith("(") and ")" in comment:
        close_idx = comment.index(")")
        type_part = comment[1:close_idx].strip()

        # Kiểm tra giá trị mặc định: (type=default)
        if "=" in type_part:
            type_str, default_str = type_part.split("=", 1)
            type_str = type_str.strip()
        else:
            type_str = type_part
            default_str = None

        # Chỉ coi là type nếu thuộc danh sách type đã biết
        if type_str in TYPE_MAP:
            param_type = TYPE_MAP[type_str]
            description = comment[close_idx + 1 :].strip()

            # Parse giá trị mặc định nếu có
            if default_str is not None:
                default = parse_default_value(default_str, param_type)

            return param_type, default, description

    # Không tìm thấy type hợp lệ, coi toàn bộ comment là description
    return Any, None, comment


def _build_comment_map(source_lines: List[str]) -> Dict[str, str]:
    """Build {key_name: comment_str} from source lines in one pass.

    Scans for lines containing a quoted string key followed by #comment.
    """
    import re

    comment_map = {}
    pattern = re.compile(r"""['"](\w+)['"]\s*:.*#\s*(.+)""")
    for line in source_lines:
        m = pattern.search(line)
        if m:
            comment_map[m.group(1)] = m.group(2).strip()
    return comment_map


def _extract_dict_keys(dict_node: ast.Dict, comment_map: Dict[str, str]) -> Dict[str, Param]:
    """Extract keys from an AST Dict node, using pre-built comment map for O(1) lookup."""
    schema = {}
    for key_node in dict_node.keys:
        if isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
            key_name = key_node.value
            comment = comment_map.get(key_name)
            if comment:
                param_type, default, description = parse_comment(comment)
            else:
                param_type, default, description = Any, None, ""
            schema[key_name] = Param(type=param_type, default=default, description=description)
    return schema


#: Annotations that mean "this returns a mapping, read its keys".
_MAPPING_ANNOTATIONS = (dict, Dict)


def _return_annotation(func: Callable) -> Any:
    """``func``'s return annotation, evaluated if it was written as a string.

    Under ``from __future__ import annotations`` (PEP 563) every annotation
    reaches ``inspect.signature`` as source text: ``-> dict`` is ``"dict"``.
    Only the return annotation is evaluated, in the function's globals, the
    way ``inspect.signature(eval_str=True)`` would — so a parameter's forward
    reference cannot make it fail. A name that does not resolve gives
    ``inspect.Signature.empty``: unknown, as if unannotated.
    """
    try:
        ann = inspect.signature(func).return_annotation
    except (TypeError, ValueError):
        return inspect.Signature.empty
    if isinstance(ann, str):
        try:
            ann = eval(ann, getattr(inspect.unwrap(func), "__globals__", {}))  # noqa: S307
        except Exception:  # noqa: BLE001 — a forward reference: unknown, not an error
            return inspect.Signature.empty
    return ann


def _returns_scalar(func: Callable) -> bool:
    """True when the return annotation promises something that is not a dict.

    Conservative on purpose. No annotation, `Any`, an annotation that does
    not resolve, or anything dict-shaped returns False, leaving the
    AST-derived schema untouched.
    """
    ann = _return_annotation(func)
    if ann is inspect.Signature.empty or ann is Any:
        return False
    if ann in _MAPPING_ANNOTATIONS:
        return False
    if get_origin(ann) in _MAPPING_ANNOTATIONS:
        return False
    return True


def extract_return_schema(func: Callable) -> Dict[str, Param]:
    """Extract return schema from function source code using AST.

    Supports return {"key": value}, lambda x: {"key": value},
    and yield {"key": value} (streaming ops). Inline comments
    after keys are parsed for type hints and descriptions.
    """
    try:
        source = _source_of(func)
        source_lines = source.splitlines()
        cleaned_source = textwrap.dedent(source)

        # Try to parse the source directly
        tree = None
        try:
            tree = ast.parse(cleaned_source)
        except SyntaxError:
            # Lambda in function call on single line — extract with brace matching
            lambda_idx = cleaned_source.find("lambda")
            if lambda_idx != -1:
                brace_start = cleaned_source.find("{", lambda_idx)
                if brace_start != -1:
                    depth = 1
                    pos = brace_start + 1
                    while pos < len(cleaned_source) and depth > 0:
                        if cleaned_source[pos] == "{":
                            depth += 1
                        elif cleaned_source[pos] == "}":
                            depth -= 1
                        pos += 1
                    if depth == 0:
                        try:
                            tree = ast.parse(cleaned_source[lambda_idx:pos])
                        except SyntaxError:
                            pass

        if tree is None:
            return {}

        # Build comment map once, reuse for all dict nodes
        comment_map = _build_comment_map(source_lines)

        schema = {}
        for node in ast.walk(tree):
            dict_value = None
            if isinstance(node, ast.Return) and node.value and isinstance(node.value, ast.Dict):
                dict_value = node.value
            elif isinstance(node, ast.Lambda) and isinstance(node.body, ast.Dict):
                dict_value = node.body
            elif isinstance(node, ast.Yield) and node.value and isinstance(node.value, ast.Dict):
                dict_value = node.value

            if dict_value is not None:
                schema.update(_extract_dict_keys(dict_value, comment_map))

        return schema
    except Exception:
        LOGGER.debug("Failed to extract return schema for %s", getattr(func, "__name__", func))
        return {}


_NESTED_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def static_output_keys(func: Callable) -> Optional[frozenset]:
    """The output keys a function can produce, if its code alone says so.

    Known only when every ``return`` and ``yield`` in the function's own
    body (not in a nested function) is a dict literal with string-constant
    keys, a bare ``return``, or ``return None``. A dict built at run time,
    a ``**`` spread, a call, ``yield from``, or source that cannot be read
    makes the answer ``None``: unknown, so graph validation does not check
    references to the op's outputs.
    """
    try:
        tree = ast.parse(textwrap.dedent(_source_of(func)))
    except (OSError, TypeError, SyntaxError):
        return None
    if not tree.body or not isinstance(tree.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None

    keys: set = set()
    found = False
    pending = list(tree.body[0].body)
    while pending:
        node = pending.pop()
        if isinstance(node, _NESTED_SCOPES):
            continue
        if isinstance(node, ast.YieldFrom):
            return None
        if isinstance(node, (ast.Return, ast.Yield)):
            found = True
            value = node.value
            if value is None or (isinstance(value, ast.Constant) and value.value is None):
                continue
            if not isinstance(value, ast.Dict):
                return None
            for key in value.keys:
                if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                    return None  # a ** spread (key None) or a computed key
                keys.add(key.value)
        pending.extend(ast.iter_child_nodes(node))
    return frozenset(keys) if found else None


@dataclass(frozen=True)
class _FunctionShape:
    """What a function's code says about the op built from it.

    A pure function of the function object, so it is read once per function
    (:func:`_shape_of`) and every op built from it copies the ``Param``s.
    Reading it took three ``inspect.getsource`` calls and two
    ``ast.parse``s — ~1.5 ms an op, paid on every tool call of an agent
    when dispatch built an op per call.
    """

    inputs: Tuple[Tuple[str, Any, bool, Any], ...]  # (name, type, required, default)
    outputs: Dict[str, Param]  # from the return/yield dict literals
    static_outputs: Optional[frozenset]
    scalar: Optional[Param]  # the one output of a function returning a bare value
    source: str


_SHAPES: "weakref.WeakKeyDictionary[Callable, _FunctionShape]" = weakref.WeakKeyDictionary()


def _shape_of(code_fn: Callable) -> _FunctionShape:
    """The memoised :class:`_FunctionShape` of ``code_fn``."""
    try:
        return _SHAPES[code_fn]
    except (KeyError, TypeError):
        pass
    sig = inspect.signature(code_fn)
    inputs = tuple(
        (
            name,
            param.annotation if param.annotation != inspect.Parameter.empty else None,
            param.default == inspect.Parameter.empty,
            param.default if param.default != inspect.Parameter.empty else None,
        )
        for name, param in sig.parameters.items()
    )
    outputs = extract_return_schema(code_fn)
    static_outputs = static_output_keys(code_fn)
    # A function that returns a bare value — `return n <= CAP` — has no
    # dict literal to read keys from, so the AST pass finds nothing and
    # the op would declare no outputs at all. Give it one, named
    # `SCALAR_OUTPUT`, so a predicate can be written as the boolean it
    # is instead of a dict with a single key nobody reads.
    #
    # Only when the annotation says the return is not a mapping. An
    # unannotated function keeps the old empty-schema behaviour: we
    # cannot tell a bare return from a dict built dynamically, and
    # inventing an output for the latter would shadow its real keys.
    scalar = None
    if not outputs and _returns_scalar(code_fn):
        scalar = Param(type=_return_annotation(code_fn))
    try:
        source = _source_of(code_fn)
    except (OSError, TypeError):
        source = str(code_fn)
    shape = _FunctionShape(inputs, outputs, static_outputs, scalar, source)
    try:
        _SHAPES[code_fn] = shape
    except TypeError:  # not weak-referenceable (a builtin): read every time
        pass
    return shape


class FuncOp(BaseOp):
    """Op that executes a Python function.

    Inputs and outputs are auto-extracted from the function's signature and
    return-statement AST. Both sync and async functions are supported.
    Prefer the ``@op`` decorator over instantiating ``FuncOp`` directly.

    Inputs:
        Auto-parsed from the function's parameter list.

    Outputs:
        Auto-parsed from ``return {"key": ...}`` via AST, or from
        explicit ``return_keys``.

    Example::

        @op
        def add(a: int, b: int):
            return {"sum": a + b}

        with GraphOp(name="main") as graph:
            result = add(a=PARENT["x"], b=PARENT["y"])
            START >> result >> END
    """

    type: OpType = "code"
    kind_default = "transform"

    __slots__ = ["code_fn", "source", "verb"]

    def __init__(
        self,
        code_fn: Optional[Callable] = None,
        return_keys: Optional[List[str]] = None,
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        _mappings: Dict[str, Any] = None,
        **kwargs,
    ):
        # Parse inputs/outputs từ function signature/AST
        parsed_inputs, parsed_outputs, static_outputs = self._parse_function(code_fn, return_keys)

        # The function's own name is the fallback when auto-naming cannot
        # trust what it read off the calling line — an op built inline
        # inside `if_(...)` has no assignment to read.
        kwargs.setdefault("name_hint", getattr(code_fn, "__name__", None))

        # Split _mappings into inputs/outputs using parsed schema
        if _mappings:
            for key, value in _mappings.items():
                if key in parsed_inputs:
                    if inputs is None:
                        inputs = {}
                    inputs[key] = value
                elif key in parsed_outputs:
                    if outputs is None:
                        outputs = {}
                    outputs[key] = value
                else:
                    raise TypeError(
                        f"'{key}' is not a known input or output of {code_fn.__name__}(). "
                        f"Inputs: {set(parsed_inputs)}, Outputs: {set(parsed_outputs)}"
                    )

        # Resolve cache from @op(cache=...) if not set in kwargs
        if "cache" not in kwargs:
            fn_cache = getattr(code_fn, "_op_cache", None)
            if fn_cache is not None:
                kwargs["cache"] = fn_cache
        verb = kwargs.pop("verb", None)
        if verb is not None:  # a door's verb (`@trigger(verb="schedule")`); else unset
            self.verb = verb

        # Gọi super().__init__ không truyền inputs/outputs
        super().__init__(**kwargs)
        # A door is the kind a served graph meets its caller with; no door: "transform".
        self.kind = door_of(self) or self.kind

        # Merge parsed schema with user-provided (handles {"*": PARENT} wildcard)
        self._init_io(parsed_inputs, parsed_outputs, inputs, outputs)

        self.code_fn = code_fn
        self._static_outputs = static_outputs
        self._set_core(code_fn)

        self.source = _shape_of(code_fn).source if code_fn else ""

        # Set description từ docstring nếu chưa có
        if not self.description and code_fn and code_fn.__doc__:
            self.description = code_fn.__doc__.strip().split("\n")[0]

    def _parse_function(
        self, code_fn: Optional[Callable], return_keys: Optional[List[str]]
    ) -> tuple:
        """Parse inputs/outputs từ function signature và source.

        Returns:
            ``(inputs, outputs, static_outputs)``: ``static_outputs`` is
            the set of keys the code can return when it is known before the
            op runs (see :func:`static_output_keys`), else ``None``. Never
            known with ``return_keys=``: that names the outputs to declare,
            and the function may return more.
        """
        if code_fn is None:
            return {}, {}, None

        shape = _shape_of(code_fn)
        inputs = {
            name: Param(type=ann, required=required, default=default)
            for name, ann, required, default in shape.inputs
        }
        # return_keys explicit > the code's own dict literals
        if return_keys:
            return inputs, {key: Param() for key in return_keys}, None
        if shape.scalar is not None:
            return inputs, {SCALAR_OUTPUT: copy.copy(shape.scalar)}, frozenset({SCALAR_OUTPUT})
        outputs = {key: copy.copy(param) for key, param in shape.outputs.items()}
        return inputs, outputs, shape.static_outputs

    def _cache_identity(self) -> Any:
        """The function and a hash of its code, so an edited body misses."""
        fn = self.code_fn
        if fn is None:
            return super()._cache_identity()
        return [
            f"{type(self).__module__}.{type(self).__qualname__}",
            f"{fn.__module__}.{fn.__qualname__}",
            code_digest(fn).hex(),
        ]

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """Trả về metadata riêng của subclass."""
        return {
            "code_fn": self.source[:200] + "..." if len(self.source) > 200 else self.source,
            "function_name": self.code_fn.__name__ if self.code_fn else "unknown",
        }
