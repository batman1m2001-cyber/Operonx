"""A project's stores and the things it reaches outside itself, declared where their code is.

A store is the project's own data under one name: a group of tables, a queue, a
folder. It is declared once, in the module that holds the code touching it, and
each function there says whether it reads or writes::

    # src/ledger/store.py
    from operonx import Store

    ledger = Store("ledger", "What we own and every change to it.")

    @ledger.reads
    def balance(account: str) -> float: ...

    @ledger.writes
    def add_transaction(row: dict) -> None: ...

Something outside the project (another company's API, a service the project
does not own) is declared the same way, with one verb::

    # src/binance/source.py
    from operonx import Outside

    binance = Outside("binance", "The exchange's API: balances and trades.")

    @binance.calls
    def fetch_balances() -> list[dict]: ...

An op declares nothing. It calls ``balance()`` or ``fetch_balances()``, and
``operonx extract`` follows the calls from the op's function to the marked
functions it reaches (``touched_by``). The studio's project picture draws a
thread between a flow and a store, or a thing outside, from that.

The decorators return the function they are given, with a mark on it: nothing
is wrapped, so nothing costs at run time, and the engine does nothing with a
store.
"""

from __future__ import annotations

import dis
import functools
import sys
import types
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar

__all__ = ["Outside", "Store", "declared", "touched_by"]

F = TypeVar("F", bound=Callable[..., Any])

#: The mark a decorated function carries: ``((kind, name, how), ...)``.
_MARK = "__operonx_touches__"

#: The instructions that put a named value on the stack: a global, a closure's, a module-level name.
_LOADS_A_NAME = frozenset({"LOAD_GLOBAL", "LOAD_NAME", "LOAD_DEREF", "LOAD_CLASSDEREF"})

#: Everything declared in this process, by kind then name.
_DECLARED: Dict[str, Dict[str, "_Declared"]] = {"store": {}, "outside": {}}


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


class Store(_Declared):
    """The project's own data under one name: ``ledger = Store("ledger", "What we own.")``."""

    kind = "store"
    __slots__ = ()

    def reads(self, fn: F) -> F:
        """Mark a function that reads this store."""
        return self._mark(fn, "reads")

    def writes(self, fn: F) -> F:
        """Mark a function that writes this store."""
        return self._mark(fn, "writes")


class Outside(_Declared):
    """Something the project reaches and does not own: ``binance = Outside("binance", "The exchange's API.")``."""

    kind = "outside"
    __slots__ = ()

    def calls(self, fn: F) -> F:
        """Mark a function that calls this thing."""
        return self._mark(fn, "calls")


def declared(root: Optional[Path] = None) -> Dict[str, List[Dict[str, str]]]:
    """Every store and outside thing declared so far, by name: ``{"stores": [...], "outside": [...]}``.

    With ``root``, only what was declared in a file under it."""
    root = Path(root).resolve() if root is not None else None
    return {
        key: [
            {"name": d.name, "description": d.description}
            for _, d in sorted(_DECLARED[kind].items())
            if _within(d.file, root)
        ]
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
