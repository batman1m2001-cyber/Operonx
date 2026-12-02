"""The ontology as Pydantic models: object types, links, actions.

The file format (docs/ONTOLOGY_PLAN.md §1) is small on purpose: an agent
reads a slice of it in an 8k window, and people write it by hand.

A property is a type name (``amount: decimal``) or a mapping
(``status: {enum: [open, closed], description: ...}``). A link joins two
object types either by a property of ``from`` holding ``to``'s key
(``via``, many-to-one) or by a binding that returns key pairs
(many-to-many).
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = [
    "Action",
    "Binding",
    "Hop",
    "Link",
    "ObjectType",
    "Spec",
    "PathRef",
    "Property",
    "Rule",
    "TYPES",
]

#: Property types. ``decimal`` is money: compared and summed exactly.
TYPES = ("str", "int", "float", "decimal", "bool", "date", "datetime")
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=True)


class Property(_Strict):
    type: str = "str"
    description: str = ""
    enum: Optional[List[Any]] = None
    aliases: List[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _shorthand(cls, value: Any) -> Any:
        if isinstance(value, str):
            return {"type": value}
        if isinstance(value, dict) and "enum" in value and "type" not in value:
            return {**value, "type": "str"}
        return value

    @field_validator("type")
    @classmethod
    def _known(cls, value: str) -> str:
        if value not in TYPES:
            near = difflib.get_close_matches(value, TYPES, n=1)
            hint = f"; did you mean {near[0]!r}?" if near else ""
            raise ValueError(f"unknown type {value!r} (types: {', '.join(TYPES)}){hint}")
        return value


class Binding(_Strict):
    """Where instances (or link pairs) live: one of ``sql`` (a query),
    ``table`` (a table name) or ``python`` (``module:function`` returning
    rows as dicts), on the named ``source``."""

    sql: Optional[str] = None
    table: Optional[str] = None
    python: Optional[str] = None
    source: str = "default"

    @model_validator(mode="after")
    def _one(self) -> "Binding":
        given = [k for k in ("sql", "table", "python") if getattr(self, k)]
        if len(given) != 1:
            got = ", ".join(given) or "none"
            raise ValueError(f"a binding takes exactly one of sql, table, python (got {got})")
        if self.python and ":" not in self.python:
            raise ValueError(f"python binding {self.python!r} is not 'module:function'")
        return self


class ObjectType(_Strict):
    description: str = ""
    aliases: List[str] = Field(default_factory=list)
    key: str
    properties: Dict[str, Property]
    bind: Optional[Binding] = None


class Link(_Strict):
    from_: str = Field(alias="from")
    to: str
    description: str = ""
    via: Optional[str] = None
    bind: Optional[Binding] = None
    many: Optional[bool] = None
    inverse: Optional[str] = None
    inverse_many: Optional[bool] = None

    @model_validator(mode="after")
    def _how(self) -> "Link":
        if bool(self.via) == bool(self.bind):
            raise ValueError("a link takes exactly one of via (a property of 'from') or bind")
        return self

    @property
    def to_many(self) -> bool:
        return self.many if self.many is not None else self.bind is not None

    @property
    def from_many(self) -> bool:
        """Following the inverse (``to`` → ``from``) gives many."""
        return self.inverse_many if self.inverse_many is not None else True


class Rule(_Strict):
    rule: str
    message: str = ""

    @model_validator(mode="before")
    @classmethod
    def _shorthand(cls, value: Any) -> Any:
        return {"rule": value} if isinstance(value, str) else value


class Action(_Strict):
    on: str
    description: str = ""
    params: Dict[str, Property] = Field(default_factory=dict)
    rules: List[Rule] = Field(default_factory=list)
    run: Optional[Binding] = None
    approval: Literal["never", "always"] = "never"


@dataclass(frozen=True)
class Hop:
    """One step along a path: the link followed, in which direction."""

    name: str  # what the path calls it (the link's name, or its inverse)
    link: str  # the link's own name
    source: str  # object type stepped from
    target: str  # object type stepped to
    forward: bool
    many: bool


@dataclass(frozen=True)
class PathRef:
    """A resolved ``a.b.c`` path from an object type: the hops, then the
    property at the end (``None`` when the path ends on an object)."""

    root: str
    hops: Tuple[Hop, ...]
    prop: Optional[str]

    @property
    def target(self) -> str:
        return self.hops[-1].target if self.hops else self.root

    @property
    def many(self) -> bool:
        return any(h.many for h in self.hops)


class Spec(_Strict):
    name: str = Field(alias="ontology")
    description: str = ""
    objects: Dict[str, ObjectType]
    links: Dict[str, Link] = Field(default_factory=dict)
    actions: Dict[str, Action] = Field(default_factory=dict)

    # -- navigation ---------------------------------------------------------

    def hops_from(self, obj: str) -> Dict[str, Hop]:
        """Every link step out of ``obj``, by the name a path uses."""
        out: Dict[str, Hop] = {}
        for name, link in self.links.items():
            if link.from_ == obj:
                out[name] = Hop(name, name, obj, link.to, True, link.to_many)
            if link.to == obj and link.inverse:
                out[link.inverse] = Hop(link.inverse, name, obj, link.from_, False, link.from_many)
        return out

    def resolve(self, obj: str, path: str) -> PathRef:
        """``"claim_on.status"`` from ``Claim`` → its hops and property.

        Raises:
            KeyError: with a message that names what exists instead.
        """
        if obj not in self.objects:
            raise KeyError(_unknown("object type", obj, self.objects))
        parts = [p for p in path.split(".") if p] if path else []
        if parts and parts[0] == obj and len(parts) > 1:
            parts = parts[1:]  # "Claim.amount" from Claim
        hops: List[Hop] = []
        here = obj
        for i, part in enumerate(parts):
            props = self.objects[here].properties
            steps = self.hops_from(here)
            last = i == len(parts) - 1
            if part in props:
                if not last:
                    raise KeyError(
                        f"{here}.{part} is a property, not a link: nothing follows it in {path!r}"
                    )
                return PathRef(obj, tuple(hops), part)
            if part in steps:
                hops.append(steps[part])
                here = steps[part].target
                continue
            alias = _alias(self.objects[here], part)
            if alias and last:
                return PathRef(obj, tuple(hops), alias)
            raise KeyError(_unknown(f"property or link of {here}", part, [*props, *steps]))
        return PathRef(obj, tuple(hops), None)


def _alias(obj: ObjectType, word: str) -> Optional[str]:
    low = word.lower()
    for name, prop in obj.properties.items():
        if low == name.lower() or low in (a.lower() for a in prop.aliases):
            return name
    return None


def _unknown(what: str, name: str, known) -> str:
    known = list(known)
    near = difflib.get_close_matches(name, known, n=2, cutoff=0.5)
    hint = f"; did you mean {' or '.join(map(repr, near))}?" if near else ""
    listed = ", ".join(known[:20]) + (" …" if len(known) > 20 else "")
    return f"no {what} {name!r}{hint} (there are: {listed})"
