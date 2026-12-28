"""Action rules: small Python-syntax expressions, checked at load time.

``Claim.amount <= 50000``, ``claim_on.status == 'active'``,
``count(claims) < 3``, ``params.amount <= amount``,
``days_since(delivered_on) <= 30``, ``not matches(params.text, r'\\d{9,}')``,
``exists(Account, params.refers_to)``. A rule is parsed with :mod:`ast`
and only these nodes are allowed: comparisons, ``and``/``or``/``not``,
arithmetic, constants, lists, dotted paths, and calls of the functions in
:data:`FUNCTIONS` or of the ones the project registers at load
(``load(..., functions={"has_money": fn})``). Nothing is ever ``eval``'d.

A path starts at the action's object (its type name may lead:
``Claim.amount``) or at ``params``. A to-many path is only allowed inside
an aggregate (``count``, ``sum``, ``min``, ``max``, ``any``, ``all``).

``matches(text, pattern)`` is :func:`re.search`. Its pattern is a string
literal (raw, ``r'...'``, when it has a backslash), compiled at load; one
that nests a repeat of variable length in an unbounded repeat (``(a+)+``,
``(\\d{1,3})*``: the shape that backtracks exponentially) is refused there.
A text longer than :data:`MATCH_MAX` characters is refused when the rule
runs, never cut: cutting would let padding hide what the rule looks for.

``exists(Type, key)`` is whether a ``Type`` with that key is there (as the
caller sees it). A function that raises while a rule runs refuses the call,
naming the error.
"""

from __future__ import annotations

import ast
import contextlib
import contextvars
import datetime as _dt
import operator
import re
import warnings
from dataclasses import dataclass, field
from decimal import Decimal
from typing import (
    Any,
    Callable,
    Collection,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

__all__ = [
    "FUNCTIONS",
    "MATCH_MAX",
    "Compiled",
    "RuleError",
    "check_functions",
    "compile_rule",
    "pinned_today",
]


class RuleError(Exception):
    """A rule could not be decided (a function raised, a text was too long):
    the call is refused with this message."""


#: Aggregates take a to-many path; the rest take values.
AGGREGATES = {
    "count": lambda xs: len([x for x in xs if x is not None]),
    "sum": lambda xs: sum(x for x in xs if x is not None),
    "min": lambda xs: min((x for x in xs if x is not None), default=None),
    "max": lambda xs: max((x for x in xs if x is not None), default=None),
    "any": lambda xs: any(xs),
    "all": lambda xs: all(xs),
}
_TODAY: contextvars.ContextVar[Optional[_dt.date]] = contextvars.ContextVar("today", default=None)


def _today() -> _dt.date:
    return _TODAY.get() or _dt.date.today()


def _days_since(value: Any) -> Optional[int]:
    """Whole days from a date (``"2026-11-30"``, or a datetime's date part) to today."""
    if value is None:
        return None
    day = value if isinstance(value, _dt.date) else _dt.date.fromisoformat(str(value)[:10])
    return (_today() - (day.date() if isinstance(day, _dt.datetime) else day)).days


@contextlib.contextmanager
def pinned_today(day: Optional[_dt.date]) -> Iterator[None]:
    """``today()`` and ``days_since()`` read ``day`` inside the block (the real date when None)."""
    token = _TODAY.set(day)
    try:
        yield
    finally:
        _TODAY.reset(token)


#: The longest text ``matches`` reads; a longer one refuses the call.
MATCH_MAX = 10_000


def _matches(text: Any, pattern: str) -> bool:
    """``re.search(pattern, text)``; no text (``None``) matches nothing."""
    if text is None:
        return False
    text = str(text)
    if len(text) > MATCH_MAX:
        raise RuleError(f"the text is {len(text)} characters; matches() reads at most {MATCH_MAX}")
    return re.search(pattern, text) is not None


SCALARS = {
    "abs": abs,
    "len": len,
    "lower": lambda s: s.lower() if isinstance(s, str) else s,
    "today": lambda: _today().isoformat(),
    "days_since": _days_since,
    "matches": _matches,
}
#: ``exists(Type, key)``: read through the ontology when the rule runs.
EXISTS = "exists"
FUNCTIONS = {**AGGREGATES, **SCALARS, EXISTS: None}


def check_functions(functions: Optional[Mapping[str, Any]]) -> List[str]:
    """What is wrong with a project's rule functions (empty when nothing)."""
    bad = []
    for name, fn in (functions or {}).items():
        if not isinstance(name, str) or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
            bad.append(f"functions: {name!r} is not a name (letters, digits, _)")
        elif name in FUNCTIONS:
            bad.append(f"functions: {name!r} is a built-in rule function; call yours another name")
        elif not callable(fn):
            bad.append(f"functions: {name!r} is not callable (got {type(fn).__name__})")
    return bad


_CMP = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Is: lambda a, b: a is b,  # only ``x is None`` reads well; constants are not identities
    ast.IsNot: lambda a, b: a is not b,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}
_BIN = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}

#: ``lookup(path, many)`` → the value at ``path`` (a list when ``many``).
Lookup = Callable[[str, bool], Any]
#: ``exists(type, key)`` → whether that instance is there.
Exists = Callable[[str, Any], bool]


@dataclass(frozen=True)
class Compiled:
    """A checked rule: its source, the paths it reads, and an evaluator."""

    source: str
    paths: Tuple[str, ...]
    tree: ast.Expression
    #: The project's functions the rule may call, by name.
    functions: Mapping[str, Callable[..., Any]] = field(default_factory=dict, compare=False)

    def evaluate(self, lookup: Lookup, exists: Optional[Exists] = None) -> bool:
        """Raises:
        RuleError: a function raised, or ``exists`` was needed and not given."""
        return bool(_eval(self.tree.body, _Env(lookup, self.functions, exists)))


def compile_rule(
    source: str,
    resolve: Callable[[str], bool],
    params: Sequence[str],
    on: str,
    functions: Optional[Mapping[str, Callable[..., Any]]] = None,
    objects: Collection[str] = (),
) -> Compiled:
    """Parse ``source`` and check every path in it.

    Args:
        resolve: ``path`` → whether it is to-many; raises ``KeyError``
            (with a readable message) for a path that does not exist.
        params: The action's parameter names.
        on: The action's object type (allowed as a leading path part).
        functions: The project's own functions, by the name a rule calls.
        objects: The object types ``exists`` may name.

    Raises:
        ValueError: the rule is not an allowed expression, calls a function
            that is not there, or reads a path that does not exist.
    """
    try:
        with warnings.catch_warnings():  # '\d' in a pattern: a raw string is asked for below
            warnings.simplefilter("ignore", SyntaxWarning)  # 3.12+
            warnings.simplefilter("ignore", DeprecationWarning)  # 3.10, 3.11
            tree = ast.parse(source.strip(), mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"rule {source!r} is not an expression: {exc.msg}") from None
    paths: List[str] = []
    ctx = _Ctx(source, resolve, set(params), on, dict(functions or {}), set(objects), paths)
    _check(tree.body, ctx, in_aggregate=False)
    return Compiled(source, tuple(paths), tree, ctx.functions)


@dataclass
class _Ctx:
    """What checking a rule needs, passed down the tree."""

    source: str
    resolve: Callable[[str], bool]
    params: set
    on: str
    functions: Dict[str, Callable[..., Any]]
    objects: set
    paths: List[str]


@dataclass
class _Env:
    """What running a rule needs."""

    lookup: Lookup
    functions: Mapping[str, Callable[..., Any]]
    exists: Optional[Exists]


def _dotted(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _is_none(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _normalise(path: str, on: str) -> str:
    head, _, rest = path.partition(".")
    return rest if head == on and rest else path


def _check(node, ctx: _Ctx, *, in_aggregate) -> None:
    source = ctx.source

    def sub(n, agg=in_aggregate):
        _check(n, ctx, in_aggregate=agg)

    if isinstance(node, ast.BoolOp):
        for v in node.values:
            sub(v)
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub)):
        sub(node.operand)
    elif isinstance(node, ast.Compare) and all(type(o) in _CMP for o in node.ops):
        for o, right in zip(node.ops, node.comparators):
            if isinstance(o, (ast.Is, ast.IsNot)) and not _is_none(right):
                msg = "'is' compares with None only; use == for values"
                raise ValueError(f"rule {source!r}: {msg}")
        for n in (node.left, *node.comparators):
            sub(n)
    elif isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        sub(node.left)
        sub(node.right)
    elif isinstance(node, ast.Constant):
        pass
    elif isinstance(node, (ast.List, ast.Tuple)):
        for e in node.elts:
            sub(e)
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        fn = node.func.id
        if (fn not in FUNCTIONS and fn not in ctx.functions) or node.keywords:
            known = ", ".join([*FUNCTIONS, *ctx.functions])
            raise ValueError(f"rule {source!r}: {fn}() is not allowed (functions: {known})")
        args = node.args
        if fn == EXISTS:
            _check_exists(node, ctx)
            args = args[1:]
        elif fn == "matches":
            _check_pattern(node, source)
            args = args[:1]
        for a in args:
            sub(a, agg=fn in AGGREGATES)
    elif (path := _dotted(node)) is not None:
        head, _, rest = path.partition(".")
        if head == "params":
            if rest not in ctx.params:
                known = ", ".join(sorted(ctx.params)) or "none"
                raise ValueError(f"rule {source!r}: no parameter {rest!r} (params: {known})")
            ctx.paths.append(path)
            return
        path = _normalise(path, ctx.on)
        try:
            many = ctx.resolve(path)
        except KeyError as exc:
            raise ValueError(f"rule {source!r}: {exc.args[0]}") from None
        if many and not in_aggregate:
            raise ValueError(
                f"rule {source!r}: {path} is to-many; wrap it in count(), sum(), min(), max(), "
                "any() or all()"
            )
        ctx.paths.append(path)
    else:
        raise ValueError(
            f"rule {source!r}: {type(node).__name__} is not allowed in a rule "
            "(comparisons, and/or/not, arithmetic, constants, paths, functions)"
        )


def _type_arg(node: ast.AST) -> Optional[str]:
    """``Account`` or ``'Account'``: the object type ``exists`` names."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _check_exists(node: ast.Call, ctx: _Ctx) -> None:
    if len(node.args) != 2 or _type_arg(node.args[0]) is None:
        raise ValueError(
            f"rule {ctx.source!r}: exists takes an object type and a key: "
            "exists(Account, params.account_id)"
        )
    typ = _type_arg(node.args[0])
    if typ not in ctx.objects:
        known = ", ".join(sorted(ctx.objects)) or "none"
        raise ValueError(f"rule {ctx.source!r}: exists({typ}, ...): no object type {typ!r} "
                         f"(objects: {known})")  # fmt: skip


def _check_pattern(node: ast.Call, source: str) -> None:
    """``matches(text, 'literal')``: the pattern compiles and cannot backtrack exponentially."""
    if (
        len(node.args) != 2
        or not isinstance(node.args[1], ast.Constant)
        or not isinstance(node.args[1].value, str)
    ):
        raise ValueError(
            f"rule {source!r}: matches takes a text and a pattern written in the rule: "
            "matches(params.text, r'\\d{9,}')"
        )
    pattern = node.args[1].value
    written = ast.get_source_segment(source.strip(), node.args[1]) or ""
    if "\\" in written and written[:1] not in "rR":
        raise ValueError(
            f"rule {source!r}: write the pattern {written} as a raw string, r{written} "
            "(in a plain string '\\b' is a backspace, not a word boundary)"
        )
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"rule {source!r}: the pattern {pattern!r} does not compile: {exc}")
    if _nested_repeat(_sre_parse.parse(pattern)):
        raise ValueError(
            f"rule {source!r}: the pattern {pattern!r} repeats a repeat ((a+)+), which can take "
            "exponential time; write it without the outer repeat"
        )


try:  # the parser behind re: 3.11 moved it to re._parser
    from re import _parser as _sre_parse  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover - Python 3.10
    import sre_parse as _sre_parse  # type: ignore[no-redef]

_REPEATS = ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT")


def _nested_repeat(parsed: Any, unbounded: bool = False) -> bool:
    """Whether an unbounded repeat holds a repeat of variable length (``(a+)+``, ``(a{1,3})*``)."""
    for op, av in parsed:
        name = getattr(op, "name", str(op))
        if name in _REPEATS:
            lo, hi, body = av
            if unbounded and hi > 1 and lo != hi:
                return True
            if _nested_repeat(body, unbounded or hi == _sre_parse.MAXREPEAT):
                return True
        elif name == "BRANCH":
            if any(_nested_repeat(b, unbounded) for b in av[1]):
                return True
        elif name in ("SUBPATTERN", "ASSERT", "ASSERT_NOT", "ATOMIC_GROUP"):
            body = av[-1] if name != "ATOMIC_GROUP" else av
            if _nested_repeat(body, unbounded):
                return True
        elif name == "GROUPREF_EXISTS":
            if any(b is not None and _nested_repeat(b, unbounded) for b in av[1:]):
                return True
    return False


def _num(v: Any) -> Any:
    return float(v) if isinstance(v, Decimal) else v


def _eval(node, env: _Env, many: bool = False) -> Any:
    if isinstance(node, ast.BoolOp):
        vals = (_eval(v, env) for v in node.values)
        return all(vals) if isinstance(node.op, ast.And) else any(vals)
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, env, many)
        return (not v) if isinstance(node.op, ast.Not) else -v
    if isinstance(node, ast.Compare):
        left = _num(_eval(node.left, env))
        for op, right_node in zip(node.ops, node.comparators):
            right = _num(_eval(right_node, env))
            if left is None or right is None:
                if not isinstance(op, (ast.Eq, ast.NotEq, ast.Is, ast.IsNot)):
                    return False  # an unknown value never passes an ordering rule
            if not _CMP[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.BinOp):
        a, b = _num(_eval(node.left, env)), _num(_eval(node.right, env))
        return None if a is None or b is None else _BIN[type(node.op)](a, b)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval(e, env) for e in node.elts]
    if isinstance(node, ast.Call):
        return _call(node, env)
    path = _dotted(node)
    return env.lookup(path, many)


def _call(node: ast.Call, env: _Env) -> Any:
    fn = node.func.id
    if fn == EXISTS:
        if env.exists is None:
            raise RuleError("exists() needs the ontology: run the rule through check or act")
        return env.exists(_type_arg(node.args[0]), _eval(node.args[1], env))
    if fn == "matches":
        args = [_eval(node.args[0], env), node.args[1].value]
    else:
        args = [_eval(a, env, many=fn in AGGREGATES) for a in node.args]
    try:
        if fn in AGGREGATES:
            values = args[0] if args else []
            values = values if isinstance(values, list) else [values]
            return AGGREGATES[fn]([_num(v) for v in values])
        return (SCALARS.get(fn) or env.functions[fn])(*args)
    except RuleError:
        raise
    except Exception as exc:  # noqa: BLE001 - the call is refused with it, not crashed
        raise RuleError(f"{fn}() failed: {type(exc).__name__}: {exc}") from exc
