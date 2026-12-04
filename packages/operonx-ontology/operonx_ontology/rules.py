"""Action rules: small Python-syntax expressions, checked at load time.

``Claim.amount <= 50000``, ``claim_on.status == 'active'``,
``count(claims) < 3``, ``params.amount <= amount``,
``days_since(delivered_on) <= 30``. A rule is parsed with
:mod:`ast` and only these nodes are allowed: comparisons, ``and``/``or``/
``not``, arithmetic, constants, lists, dotted paths, and the functions in
:data:`FUNCTIONS`. Nothing is ever ``eval``'d.

A path starts at the action's object (its type name may lead:
``Claim.amount``) or at ``params``. A to-many path is only allowed inside
an aggregate (``count``, ``sum``, ``min``, ``max``, ``any``, ``all``).
"""

from __future__ import annotations

import ast
import contextlib
import contextvars
import datetime as _dt
import operator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Iterator, List, Optional, Sequence, Tuple

__all__ = ["FUNCTIONS", "Compiled", "compile_rule", "pinned_today"]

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


SCALARS = {
    "abs": abs,
    "len": len,
    "lower": lambda s: s.lower() if isinstance(s, str) else s,
    "today": lambda: _today().isoformat(),
    "days_since": _days_since,
}
FUNCTIONS = {**AGGREGATES, **SCALARS}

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


@dataclass(frozen=True)
class Compiled:
    """A checked rule: its source, the paths it reads, and an evaluator."""

    source: str
    paths: Tuple[str, ...]
    tree: ast.Expression

    def evaluate(self, lookup: Lookup) -> bool:
        return bool(_eval(self.tree.body, lookup))


def compile_rule(
    source: str, resolve: Callable[[str], bool], params: Sequence[str], on: str
) -> Compiled:
    """Parse ``source`` and check every path in it.

    Args:
        resolve: ``path`` → whether it is to-many; raises ``KeyError``
            (with a readable message) for a path that does not exist.
        params: The action's parameter names.
        on: The action's object type (allowed as a leading path part).

    Raises:
        ValueError: the rule is not an allowed expression or reads a path
            that does not exist.
    """
    try:
        tree = ast.parse(source.strip(), mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"rule {source!r} is not an expression: {exc.msg}") from None
    paths: List[str] = []
    _check(tree.body, source, resolve, set(params), on, paths, in_aggregate=False)
    return Compiled(source, tuple(paths), tree)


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


def _check(node, source, resolve, params, on, paths, *, in_aggregate) -> None:
    def sub(n, agg=in_aggregate):
        _check(n, source, resolve, params, on, paths, in_aggregate=agg)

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
        if fn not in FUNCTIONS or node.keywords:
            raise ValueError(
                f"rule {source!r}: {fn}() is not allowed (functions: {', '.join(FUNCTIONS)})"
            )
        for a in node.args:
            sub(a, agg=fn in AGGREGATES)
    elif (path := _dotted(node)) is not None:
        head, _, rest = path.partition(".")
        if head == "params":
            if rest not in params:
                known = ", ".join(sorted(params)) or "none"
                raise ValueError(f"rule {source!r}: no parameter {rest!r} (params: {known})")
            paths.append(path)
            return
        path = _normalise(path, on)
        try:
            many = resolve(path)
        except KeyError as exc:
            raise ValueError(f"rule {source!r}: {exc.args[0]}") from None
        if many and not in_aggregate:
            raise ValueError(
                f"rule {source!r}: {path} is to-many; wrap it in count(), sum(), min(), max(), "
                "any() or all()"
            )
        paths.append(path)
    else:
        raise ValueError(
            f"rule {source!r}: {type(node).__name__} is not allowed in a rule "
            "(comparisons, and/or/not, arithmetic, constants, paths, functions)"
        )


def _num(v: Any) -> Any:
    return float(v) if isinstance(v, Decimal) else v


def _eval(node, lookup: Lookup, many: bool = False) -> Any:
    if isinstance(node, ast.BoolOp):
        vals = (_eval(v, lookup) for v in node.values)
        return all(vals) if isinstance(node.op, ast.And) else any(vals)
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, lookup, many)
        return (not v) if isinstance(node.op, ast.Not) else -v
    if isinstance(node, ast.Compare):
        left = _num(_eval(node.left, lookup))
        for op, right_node in zip(node.ops, node.comparators):
            right = _num(_eval(right_node, lookup))
            if left is None or right is None:
                if not isinstance(op, (ast.Eq, ast.NotEq, ast.Is, ast.IsNot)):
                    return False  # an unknown value never passes an ordering rule
            if not _CMP[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.BinOp):
        a, b = _num(_eval(node.left, lookup)), _num(_eval(node.right, lookup))
        return None if a is None or b is None else _BIN[type(node.op)](a, b)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval(e, lookup) for e in node.elts]
    if isinstance(node, ast.Call):
        fn = node.func.id
        args = [_eval(a, lookup, many=fn in AGGREGATES) for a in node.args]
        if fn in AGGREGATES:
            values = args[0] if args else []
            values = values if isinstance(values, list) else [values]
            return AGGREGATES[fn]([_num(v) for v in values])
        return SCALARS[fn](*args)
    path = _dotted(node)
    return lookup(path, many)
