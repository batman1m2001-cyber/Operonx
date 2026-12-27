"""``@board``: what the blocks of one run share while they run (kind ``board``).

A board is a plain class with annotated fields::

    @board
    class CallBoard:
        "One phone call: who speaks, and the keys pressed."

        clock: CallClock            # made with no arguments: CallClock()
        keys: list = []             # a fresh copy for each run
        recording: Recording = field(default_factory=start_recording)

A block asks for it by the type of a parameter, whatever the parameter's name::

    @op
    def next_turn(text: str, board: CallBoard) -> dict:
        board.clock.turns += 1
        return {"turn": board.clock.turns}

    next_turn(text=heard["text"])   # the board is not wired: the run gives it

The run makes one board of each class, the first time a block of it runs, and drops it when
the run ends; every item of a job is a run of its own. A write is seen at once by every block
of the run, in a lane too: a run of a lane that is replaced keeps nothing it drafted, and what
it wrote on a board stays. That is the difference from ``PARENT.declare``, so a board is for
what a running block must see *now* (a stop flag, a clock, a live connection), and a cell for
what the next item needs.

``@op``, ``@trigger`` and ``@reply`` take boards. A ``@transform`` or a ``@check`` does not
(its answer must come from its inputs alone), and a block that takes one is not memoised, and
retried only when it says ``retry=`` itself. A run may be given its board, for a test::

    await ExecOp(call).run(inputs, boards=[CallBoard(clock=FakeClock())])

The class is a dataclass (keyword arguments, ``field(...)``, methods), without room for a
field it does not declare: ``board.clok = 1`` raises.
"""

from __future__ import annotations

import ast
import builtins
import copy
import dataclasses
import inspect
import sys
import textwrap
import typing
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from operonx.core.states.run_ref import RunRef

__all__ = ["BoardRef", "board", "boards_of", "is_board"]

_MARK = "__operonx_board__"
_EMPTY = inspect.Parameter.empty

#: The names of the boards declared in this process: an annotation that names one and does not
#: resolve is told apart from any other forward reference.
_NAMES: set = set()


class BoardRef(RunRef):
    """An input bound to a run's board: read, and made the first time, in
    ``BaseOp.get_inputs``."""

    __slots__ = ("make", "board")

    def __init__(self, cls: type) -> None:
        super().__init__(f"$board:{cls.__module__}.{cls.__qualname__}")
        self.board = cls
        self.make = cls

    def __repr__(self) -> str:
        return f"<the run's {self.board.__name__}>"


def is_board(value: Any) -> bool:
    """True for a class marked ``@board`` (not for a plain subclass of one)."""
    return isinstance(value, type) and _MARK in vars(value)


def ref_of(cls: type) -> BoardRef:
    """The binding of an input to the run's board of class *cls*."""
    return vars(cls)[_MARK]


# ─── declaring one ──────────────────────────────────────────────────────


def _resolved(text: str, *scopes: Dict[str, Any]) -> Any:
    """What the annotation *text* names in the first scope that knows it, else ``_EMPTY``."""
    for scope in scopes:
        try:
            return eval(text, {**vars(builtins), **scope})  # noqa: S307 - the project's own code
        except Exception:  # noqa: BLE001 - a forward reference
            continue
    return _EMPTY


def _maker(owner: str, name: str, ann: Any, module: str) -> Callable[[], Any]:
    """What makes the field *name* when nothing is given: its type, with no arguments."""

    def make() -> Any:
        kind = ann
        if isinstance(kind, str):
            kind = _resolved(kind, vars(sys.modules.get(module, builtins)))
            if kind is _EMPTY:
                raise TypeError(
                    f"board {owner}: the type of `{name}` ({ann}) is not a name of {module}. "
                    f"Import it there, or give the field a default"
                )
        try:
            return _make(kind)
        except TypeError as exc:
            raise TypeError(
                f"board {owner}: `{name}` cannot be made with no arguments ({exc}). Give it a "
                f"default, or field(default_factory=...)"
            ) from exc

    return make


def _make(kind: Any) -> Any:
    origin = typing.get_origin(kind)
    if origin is not None:
        if type(None) in typing.get_args(kind):  # Optional[X], X | None
            return None
        if not isinstance(origin, type):
            raise TypeError(f"{kind} names no single type")
        return origin()
    if kind is None or kind is Any:
        return None
    return kind()


def board(cls: Optional[type] = None) -> Any:
    """Mark a class as what the blocks of one run share (the module says how)."""
    if cls is None:
        return board
    if not isinstance(cls, type):
        raise TypeError(f"@board marks a class, got {cls!r}")
    if "__init__" in vars(cls):
        raise TypeError(
            f"board {cls.__name__}: it has no __init__ of its own; a field is an annotation "
            f"(`clock: Clock`), with a default when its type needs arguments"
        )
    frame = sys._getframe(1)
    scopes = (frame.f_locals, frame.f_globals)
    own = vars(cls).get("__annotations__") or inspect.get_annotations(cls)
    for name, value in list(vars(cls).items()):
        if name.startswith("_") or name in own or callable(value):
            continue
        if not isinstance(value, (property, classmethod, staticmethod)):
            raise TypeError(
                f"board {cls.__name__}: `{name}` has no type, so it would be shared by every "
                f"run. Write `{name}: <type> = ...`"
            )
    for name, ann in own.items():
        if "ClassVar" in str(ann):
            continue
        default = vars(cls).get(name, _EMPTY)
        if default is _EMPTY:
            if isinstance(ann, str):
                found = _resolved(ann, *scopes)
                ann = ann if found is _EMPTY else found
            made = _maker(cls.__name__, name, ann, cls.__module__)
            setattr(cls, name, dataclasses.field(default_factory=made))
        elif isinstance(default, (list, dict, set, bytearray)):

            def fresh(given: Any = default) -> Any:
                return copy.deepcopy(given)

            setattr(cls, name, dataclasses.field(default_factory=fresh))
    made = dataclasses.dataclass(eq=False, kw_only=True, slots=True)(cls)
    if not dataclasses.fields(made):
        raise TypeError(f"board {cls.__name__} has no field: write `clock: Clock` in its body")
    setattr(made, _MARK, BoardRef(made))
    _NAMES.add(made.__name__)
    return made


# ─── asking for one ─────────────────────────────────────────────────────


def boards_of(fn: Callable) -> Dict[str, type]:
    """The parameters of *fn* that are boards: name to class.

    Read from the annotations, as written or as text (``from __future__ import annotations``).
    """
    out: Dict[str, type] = {}
    for name, param in inspect.signature(fn).parameters.items():
        ann = param.annotation
        if isinstance(ann, str):
            text = ann.strip("'\" ")
            if not all(part.isidentifier() for part in text.split(".")):
                if _named(text):
                    raise TypeError(_not_alone(fn, name, text))
                continue
            ann = _resolved(text, getattr(inspect.unwrap(fn), "__globals__", {}))
            if ann is _EMPTY and text.rsplit(".", 1)[-1] in _NAMES:
                raise TypeError(
                    f"{fn.__name__}: `{name}: {text}` names a board this module does not have "
                    f"when it runs. Import {text} at the top of the module, not under "
                    f"TYPE_CHECKING or inside a function"
                )
        elif typing.get_origin(ann) is not None and any(map(is_board, typing.get_args(ann))):
            raise TypeError(_not_alone(fn, name, ann))
        if is_board(ann):
            out[name] = ann
    return out


def _named(text: str) -> bool:
    """True when an annotation's text holds a board's name (``CallBoard | None``)."""
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError:
        return False
    return any(isinstance(n, ast.Name) and n.id in _NAMES for n in ast.walk(tree))


def _not_alone(fn: Callable, name: str, ann: Any) -> str:
    return (
        f"{fn.__name__}: `{name}: {ann}`: a run always has its board, so the parameter's type "
        f"is the board's class alone"
    )


def bind(fn: Callable, boards: Dict[str, type], mappings: Dict[str, Any]) -> None:
    """Bind each board parameter of *fn* to the run's board, in *mappings*."""
    for name, cls in boards.items():
        if name in mappings:
            raise TypeError(
                f"{fn.__name__}(..., {name}=...): the run gives the {cls.__name__}; it is not "
                f"wired. For a test, start the run with boards=[{cls.__name__}(...)]"
            )
        mappings[name] = ref_of(cls)


def given_boards(boards: Optional[Iterable[Any]]) -> Dict[str, Any]:
    """The boards a run is started with, by the key a block reads them under."""
    out: Dict[str, Any] = {}
    for live in boards or ():
        if not is_board(type(live)):
            raise TypeError(f"boards= takes instances of @board classes, got {live!r}")
        key = ref_of(type(live)).key
        if key in out:
            raise TypeError(f"boards= has two {type(live).__name__}: a run has one of each")
        out[key] = live
    return out


# ─── what a block touches, for the picture ──────────────────────────────


def touches(fn: Callable, name: str, cls: type) -> Tuple[List[str], bool]:
    """The fields of the board *cls* that *fn* names on its parameter *name*, through the
    board's own methods too, and whether that is all it can touch (False when it hands the
    board to other code)."""
    fields = [f.name for f in dataclasses.fields(cls)]
    found: set = set()
    seen: set = set()
    whole = True

    def read(code: Any, called: str) -> None:
        nonlocal whole
        if code in seen:
            return
        seen.add(code)
        try:
            from operonx.core.ops.transform.func_op import _source_of

            tree = ast.parse(textwrap.dedent(_source_of(code)))
        except (OSError, TypeError, SyntaxError):
            whole = False
            return
        on_attribute = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == called
            ):
                on_attribute.add(id(node.value))
                if node.attr in fields:
                    found.add(node.attr)
                    continue
                method = inspect.getattr_static(cls, node.attr, None)
                method = getattr(method, "fget", method)
                if inspect.isfunction(method):
                    first = next(iter(inspect.signature(method).parameters), "self")
                    read(method, first)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == called and id(node) not in on_attribute:
                whole = False

    read(inspect.unwrap(fn), name)
    return [f for f in fields if f in found], whole
