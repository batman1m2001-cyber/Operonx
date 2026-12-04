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
from functools import cached_property
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = [
    "Action",
    "Binding",
    "Hop",
    "Link",
    "ObjectType",
    "Param",
    "Spec",
    "PathRef",
    "Property",
    "Rule",
    "TYPES",
    "Zone",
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


class Param(Property):
    """An action's parameter: a property that may be ``optional`` (absent, it is ``None``)."""

    optional: bool = False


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
    #: A property's name, or several for a composite key (``[goal_id, asset_id]``).
    key: Union[str, List[str]]
    properties: Dict[str, Property]
    bind: Optional[Binding] = None

    @field_validator("key", mode="before")
    @classmethod
    def _key(cls, value: Any) -> Union[str, List[str]]:
        if not isinstance(value, (str, list)) or not all(isinstance(v, str) for v in value):
            raise ValueError("a key is a property's name, or a list of them ([goal_id, asset_id])")
        if isinstance(value, list):
            if not value:
                raise ValueError("a key names at least one property")
            if len(set(value)) != len(value):
                raise ValueError(f"the key {value} names a property twice")
            return value[0] if len(value) == 1 else value
        return value

    @property
    def key_parts(self) -> Tuple[str, ...]:
        """The key's properties, in order: one, or several for a composite key."""
        return (self.key,) if isinstance(self.key, str) else tuple(self.key)

    @property
    def composite(self) -> bool:
        return not isinstance(self.key, str)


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
    params: Dict[str, Param] = Field(default_factory=dict)
    rules: List[Rule] = Field(default_factory=list)
    #: ``module:function``; called as ``function(onto, key, **params)`` (a composite
    #: key is a tuple in key order; an optional param left out is ``None``).
    run: Optional[str] = None
    approval: Literal["never", "always"] = "never"

    @field_validator("run", mode="before")
    @classmethod
    def _run(cls, value: Any) -> Any:
        """``{python: module:function}`` (0.1) still loads."""
        if isinstance(value, dict) and set(value) == {"python"}:
            return value["python"]
        return value


class Zone(_Strict):
    """A folder of a directory ontology (docs/ONTOLOGY_ZONES_PLAN.md Z1)."""

    description: str = ""
    owner: str = ""  # its own, else its nearest parent's
    parent: Optional[str] = None  # the parent zone's path; None at the top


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
    #: A directory ontology's zones by path (``retail.lending``); empty for one file.
    zones: Dict[str, Zone] = Field(default_factory=dict)
    #: Each object type's zone path ("" for the top folder); empty for one file.
    zone_of: Dict[str, str] = Field(default_factory=dict)

    def in_zone(self, path: str) -> List[str]:
        """The object types of zone ``path`` and of the zones below it, in file order."""
        below = path + "."
        return [n for n, z in self.zone_of.items() if z == path or z.startswith(below)]

    @cached_property
    def outside(self) -> List[str]:
        """In a zone view, the types of other zones one link away; empty otherwise."""
        return [n for n, z in self.zone_of.items() if z not in self.zones]

    # -- indexes (a Spec never changes, so each is built once) ---------------

    @cached_property
    def _memo(self) -> Dict[str, Any]:
        """Other modules' per-spec caches (context's word index and blocks)."""
        return {}

    @cached_property
    def _hops(self) -> Dict[str, Dict[str, Hop]]:
        out: Dict[str, Dict[str, Hop]] = {n: {} for n in self.objects}
        for name, link in self.links.items():
            out.setdefault(link.from_, {})[name] = Hop(
                name, name, link.from_, link.to, True, link.to_many
            )
            if link.inverse:
                out.setdefault(link.to, {})[link.inverse] = Hop(
                    link.inverse, name, link.to, link.from_, False, link.from_many
                )
        return out

    @cached_property
    def _type_words(self) -> Dict[str, str]:
        """``word.lower().rstrip("s")`` → the first object type it names."""
        out: Dict[str, str] = {}
        for name, o in self.objects.items():
            for w in (name, *o.aliases):
                out.setdefault(w.lower().rstrip("s"), name)
        return out

    @cached_property
    def _owners(self) -> Dict[str, List[str]]:
        """Property name → the object types that have it."""
        out: Dict[str, List[str]] = {}
        for name, o in self.objects.items():
            for p in o.properties:
                out.setdefault(p, []).append(name)
        return out

    @cached_property
    def _actions_on(self) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        for name, a in self.actions.items():
            out.setdefault(a.on, []).append(name)
        return out

    # -- navigation ---------------------------------------------------------

    def hops_from(self, obj: str) -> Dict[str, Hop]:
        """Every link step out of ``obj``, by the name a path uses."""
        return dict(self._hops.get(obj, {}))

    def actions_on(self, obj: str) -> List[str]:
        """The actions declared on ``obj``, in file order."""
        return list(self._actions_on.get(obj, []))

    def resolve(self, obj: str, path: str, prefer: Sequence[str] = ()) -> PathRef:
        """``"claim_on.status"`` from ``Claim`` → its hops and property.

        Forgiving where only one reading exists: a step may be named in any
        case, singular or plural, or by the object type it reaches; a step or
        a property one or two steps further away resolves to the one path that
        reaches it (a property: one step away). When several do, the one starting with a step in
        ``prefer`` (the steps the rest of the query takes) wins.

        Raises:
            KeyError: with a message that names what exists instead.
        """
        if obj not in self.objects:
            raise KeyError(_unknown("object type", obj, self.objects))
        parts = [p for p in path.split(".") if p] if path else []
        first = parts[0] if parts else ""
        own = first in self.objects[obj].properties or first in self.hops_from(obj)
        if len(parts) > 1 and not own and self._names_type(first) == obj:
            parts = parts[1:]  # "Claim.amount" (or "claim.amount") from Claim
        hops: List[Hop] = []
        here = obj
        for i, part in enumerate(parts):
            props = self.objects[here].properties
            last = i == len(parts) - 1
            if part in props:
                if not last:
                    raise KeyError(
                        f"{here}.{part} is a property, not a link: nothing follows it in {path!r}"
                    )
                return PathRef(obj, tuple(hops), part)
            alias = _alias(self.objects[here], part)
            if alias and last:
                return PathRef(obj, tuple(hops), alias)
            typ = self._names_type(part)
            found = self._reach(here, part, lambda n, h: _same(part, n) or h.target == typ, prefer)
            if found:
                hops.extend(found)
                here = found[-1].target
                continue
            if last:
                found = self._reach(
                    here, part, lambda n, h: _alias(self.objects[h.target], part), prefer, 1
                )
                if found:
                    owner = self.objects[found[-1].target]
                    return PathRef(obj, (*hops, *found), _alias(owner, part))
            steps = self.hops_from(here)
            raise KeyError(
                _unknown(f"property or link of {here}", part, [*props, *steps])
                + self._elsewhere(here, part)
            )
        return PathRef(obj, tuple(hops), None)

    def _names_type(self, word: str) -> Optional[str]:
        """The object type ``word`` names: its name or an alias, any case, singular or plural."""
        return self._type_words.get(word.lower().rstrip("s"))

    def _reach(
        self, here: str, part: str, fits, prefer: Sequence[str], depth: int = 2
    ) -> List[Hop]:
        """The one path of one step (else two) from ``here`` whose last step
        ``fits(name, hop)``; [] for none. Several readings raise, naming them,
        unless exactly one starts with a step in ``prefer``."""
        steps = self.hops_from(here)
        if part in steps:
            return [steps[part]]
        ways = [[h] for n, h in steps.items() if fits(n, h)]
        if not ways and depth > 1:
            ways = [
                [h1, h2]
                for h1 in steps.values()
                for n2, h2 in self.hops_from(h1.target).items()
                if h2.target != here and fits(n2, h2)
            ]
        if len(ways) > 1:
            liked = [w for w in ways if w[0].name in prefer]
            if len(liked) != 1:
                said = " or ".join(".".join(h.name for h in w) for w in ways)
                raise KeyError(f"{part!r} from {here} is ambiguous: say {said}")
            ways = liked
        return ways[0] if ways else []

    def _elsewhere(self, here: str, prop: str) -> str:
        """Where ``prop`` lives when it is not on ``here``: the object types
        that have it, and the step from ``here`` that reaches each."""
        owners = [n for n in self._owners.get(prop, ()) if n != here]
        if not owners:
            return ""
        notes = []
        for owner in owners:
            steps = [s for s, h in self.hops_from(here).items() if h.target == owner]
            via = f", or from {here} use {steps[0]}.{prop}" if steps else ""
            notes.append(f"{prop} is a property of {owner}: query object {owner}{via}")
        return ". " + "; ".join(notes)


def _same(a: str, b: str) -> bool:
    a, b = a.lower(), b.lower()
    return a == b or a.rstrip("s") == b.rstrip("s")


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
