"""``now`` and ``seed``: the values a run gives its pure blocks (``V2_BLOCK_CONTRACTS.md``,
``transform``: "they come in as inputs: `now` and `seed` are given by the run").

A ``@transform``, ``@check`` or ``@op`` (not a door) with a parameter named ``now`` or ``seed``
that is not wired where the block is used gets the run's value:

* ``now``: an aware ``datetime`` in UTC, the moment the run started;
* ``seed``: an ``int`` in ``[0, 2**32)`` (any ``random.Random`` or numpy generator takes it).

Each is made once per run, when the run starts, and only for a run whose graph asks for it,
so a block that does not ask costs nothing: the binding is made when the graph is built, and
the value is read where a session's live object is (``BaseOp.get_inputs``). A run started
inside a run (a nested graph run) takes its parent's. The values are on the run's trace
(``metadata["now"]``, ISO text, and ``metadata["seed"]``) and in its journal header, so a
resume gives the same ones; a replay gives them back with ``scratch={"$now": ..., "$seed":
...}`` (``now`` as a ``datetime`` or its ISO text).

A parameter wired where the block is used (``fmt(now=PARENT["at"])``) is the caller's, as any
input is. One left to the run whose annotation is not the run's type (``now: float``,
``seed: bool``) is refused where the block is used, with how to fix it.
"""

from __future__ import annotations

import secrets
import typing
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional

from operonx.core.states.scratch_ref import ScratchRef

__all__ = ["NAMES", "RunValue", "given_values", "run_value_for"]

#: The parameter names a run fills.
NAMES = ("now", "seed")


class RunValue(ScratchRef):
    """An input bound to a value the run gives: kept in the run's scratch under ``$<name>``."""

    __slots__ = ("name", "make")

    def __init__(self, name: str, make: Any) -> None:
        super().__init__(f"${name}")
        self.name = name
        self.make = make

    def __repr__(self) -> str:
        return f"<the run's {self.name}>"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _seed() -> int:
    return secrets.randbits(32)


_BY_NAME = {"now": RunValue("now", _now), "seed": RunValue("seed", _seed)}
#: Each name's type, as a block's annotation may say it.
_TYPES = {"now": ("datetime", datetime), "seed": ("int", int)}
_SAID = {"now": "an aware datetime (UTC)", "seed": "an int"}


def _fits(name: str, ann: Any) -> bool:
    """True when *ann* (a parameter's annotation) takes the run's value of *name*."""
    if ann is None or ann is Any or ann is typing.Any:
        return True
    word, kind = _TYPES[name]
    if isinstance(ann, str):  # `from __future__ import annotations`
        parts = [
            p.strip().rsplit(".", 1)[-1]
            for p in ann.replace("Optional[", "").replace("]", "").split("|")
        ]
        parts = [p for p in parts if p not in ("None", "")]
        return parts in ([word], ["Any"])
    if ann is kind:
        return True
    args = [a for a in typing.get_args(ann) if a is not type(None)]
    return bool(args) and all(a is kind for a in args) and typing.get_origin(ann) is not None


def run_value_for(name: str, ann: Any, block: str) -> RunValue:
    """The binding of *block*'s parameter *name* to the run's value; refused when its
    annotation *ann* says another type."""
    if not _fits(name, ann):
        shown = ann if isinstance(ann, str) else getattr(ann, "__name__", repr(ann))
        raise TypeError(
            f"{block}: the parameter `{name}` is given by the run as {_SAID[name]}, and it is "
            f"annotated {shown}. Annotate it {_TYPES[name][0]}, wire it where the block is "
            f"used ({block}(..., {name}=...)), or rename it"
        )
    return _BY_NAME[name]


def asked(ops: Iterable[Any]) -> tuple:
    """The run values *ops* ask for, as :class:`RunValue` bindings (none for most graphs)."""
    found = {}
    for op in ops:
        for param in (getattr(op, "inputs", None) or {}).values():
            value = getattr(param, "value", None)
            if isinstance(value, RunValue):
                found[value.name] = value
    return tuple(found[n] for n in NAMES if n in found)


def _as_now(value: Any) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise TypeError(f"the run's now is an aware datetime (or its ISO text), got {value!r}")
    return value


def given_values(
    refs: tuple, scratch: Optional[Dict[str, Any]], parent: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """The values a run gives, by scratch key, for the bindings *refs*: what *scratch*
    already holds (a replay, a resume), else what the parent run gave (*parent*, its trace's
    metadata), else made now."""
    out: Dict[str, Any] = {}
    for ref in refs:
        value = (scratch or {}).get(ref.key)
        if value is None and parent:
            value = parent.get(ref.name)
        if value is None:
            value = ref.make()
        out[ref.key] = _as_now(value) if ref.name == "now" else int(value)
    return out


def shown(given: Dict[str, Any]) -> Dict[str, Any]:
    """*given* (by scratch key) as a trace's metadata keeps it: by name, ``now`` as ISO text."""
    return {
        key[1:]: value.isoformat() if isinstance(value, datetime) else value
        for key, value in given.items()
    }
