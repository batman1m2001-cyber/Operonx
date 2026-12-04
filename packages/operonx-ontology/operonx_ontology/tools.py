"""The ontology's tools, as plain functions with JSON schemas.

``describe(object)`` gives one object type's properties and steps (or the
list of object types; past :data:`ENUM_MAX` types it also takes a zone or
words, and lists zones); ``query(object, select, where, order_by, limit)``
runs a structured query (:mod:`operonx_ontology.query`). A query the
ontology refuses raises :class:`~operonx_ontology.errors.QueryError`
whose message names what exists, so the model can fix the call.

Each action is a tool too (:func:`action_tools`): its arguments are the
instance's key and the action's params, its description says when it is
allowed, and a call the rules refuse raises
:class:`~operonx_ontology.ActionRefused` with each rule's message. An action
declared ``approval: always`` carries that to the host, which asks a person
before the call runs.

These carry no framework; :mod:`operonx_ontology.operonx` makes them
operonx-agents tools.
"""

from __future__ import annotations

import difflib
import inspect
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from operonx_ontology.context import block, outline, score, zone_line
from operonx_ontology.errors import Problem, QueryError

if TYPE_CHECKING:
    from operonx_ontology.model import Spec
    from operonx_ontology.ontology import Ontology

__all__ = ["ToolDef", "action_tools", "read_tools"]


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    schema: Dict[str, Any]
    fn: Callable[..., Any]
    readonly: bool = True
    approval: str = "never"  # "always": a person approves each call first


QUERY_HELP = (
    "Query the data through the ontology. `object` is the object type the rows are about. "
    '`select` lists paths from it (a property, or steps then a property: "policy.holder.name") '
    'and aggregates ("count()", "count(claims)", "sum(total_loss)", avg, min, max, '
    "count_distinct); with an aggregate, the other select items are the groups. `where` lists "
    'conditions "path op value" (=, !=, <, <=, >, >=, in, not in, contains, startswith, '
    'between, is null): "status = \'open\'", "amount > 1000". `order_by` lists select items '
    'or paths, "-" first for descending. Returns columns and rows.'
)


ENUM_MAX = 60
DESCRIBE_HELP = (
    "Show an object type's properties and steps (paths to related objects). "
    "Without an object, list the object types."
)
DESCRIBE_FIND = (
    "Show an object type's properties and steps (paths to related objects). `object` is an "
    "object type, a zone (lists what is in it) or a few words (finds the object types they "
    "name). Without it, list the zones."
)


def _navigate(spec: "Spec", arg: str, starts: List[str]) -> str:
    """``describe`` past ENUM_MAX types: the top zones, a zone's contents, or the
    object types the words name best (docs/ONTOLOGY_ZONES_PLAN.md §3)."""
    zones, where = spec.zones, spec.zone_of
    if not arg or arg in zones:
        kids = [p for p, z in zones.items() if (z.parent == arg if arg else z.parent not in zones)]
        own = [outline(spec, n) for n in starts if where.get(n, "") == arg]
        return "\n".join([*(zone_line(spec, p) for p in kids), *own])
    scores = score(spec, arg)
    found = sorted((n for n in starts if scores[n] > 0), key=lambda n: -scores[n])[:10]
    if not found:
        near = difflib.get_close_matches(arg, [*starts, *zones], n=1)
        hint = f"; did you mean {near[0]!r}?" if near else ""
        raise QueryError([Problem(f"no object type, zone or match for {arg!r}{hint}")])
    return "\n".join(outline(spec, n) + (f" [zone {where[n]}]" * (n in where)) for n in found)


def read_tools(onto: "Ontology") -> List[ToolDef]:
    spec = onto.spec
    away = set(spec.outside)  # a zone view's neighbours: reachable by steps, not started from
    starts = [n for n in spec.objects if n not in away]
    # Up to ENUM_MAX types the schemas name them; above, describe finds them (Z-D).
    big = len(starts) > ENUM_MAX

    def describe(object: str = "") -> str:  # noqa: A002 - the model's word for it
        """One object type's properties and steps; with no object, all of them in one line each."""
        if object in spec.objects:
            return block(spec, object)
        if big:
            return _navigate(spec, object, starts)
        if not object:
            return "\n".join(outline(spec, n) for n in starts)
        raise QueryError([Problem(f"no object type {object!r} (there are: {', '.join(starts)})")])

    def query(
        object: str,  # noqa: A002
        select: Optional[List[str]] = None,
        where: Optional[List[str]] = None,
        order_by: Optional[List[str]] = None,
        limit: int = 20,
    ) -> Dict[str, Any]:
        """Run a structured query."""
        q = {"object": object, "select": select, "where": where, "order_by": order_by}
        q["limit"] = limit
        return onto.query(q).as_dict()

    strings = {"type": "array", "items": {"type": "string"}}
    names: Dict[str, Any] = {} if big else {"enum": starts}
    return [
        ToolDef(
            "describe",
            DESCRIBE_FIND if big else DESCRIBE_HELP,
            {"type": "object", "properties": {"object": {"type": "string", **names}}},
            describe,
        ),
        ToolDef(
            "query",
            QUERY_HELP,
            {
                "type": "object",
                "properties": {
                    "object": {"type": "string", **names},
                    "select": strings,
                    "where": strings,
                    "order_by": strings,
                    "limit": {"type": "integer"},
                },
                "required": ["object", "select"],
            },
            query,
        ),
    ]


_JSON = {"int": "integer", "float": "number", "decimal": "number", "bool": "boolean"}
_PY = {"int": int, "float": float, "decimal": float, "bool": bool}


def _field(prop: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"type": _JSON.get(prop.type, "string")}
    if prop.enum:
        out["enum"] = list(prop.enum)
    if prop.description:
        out["description"] = prop.description
    return out


def action_tools(onto: "Ontology") -> List[ToolDef]:
    """One tool per action. The tool runs the action through
    :meth:`Ontology.act <operonx_ontology.Ontology.act>` as approved: the
    host enforces ``approval`` (``ToolDef.approval``) before the call."""
    spec = onto.spec
    out: List[ToolDef] = []
    for name, action in spec.actions.items():
        obj = spec.objects[action.on]
        keys = obj.key_parts  # a composite key is one argument per part
        props = {k: _field(obj.properties[k]) for k in keys}
        for k in keys:
            props[k].setdefault("description", f"The {action.on}'s {k}.")
        props.update({p: _field(prop) for p, prop in action.params.items()})
        lines = [action.description or f"{name} on a {action.on}."]
        if action.rules:
            lines.append("Allowed only when:")
            lines += [f"- {r.message or r.rule}" for r in action.rules]
        if action.approval == "always":
            lines.append("A person approves each call before it runs.")

        def fn(_name: str = name, _keys: tuple = keys, **kw: Any) -> Any:
            key = [kw.pop(k) for k in _keys]
            result = onto.act(_name, key[0] if len(key) == 1 else key, kw, approved=True)
            return {"done": _name, "result": result} if result is not None else {"done": _name}

        params = [
            inspect.Parameter(
                p,
                inspect.Parameter.KEYWORD_ONLY,
                default=None if getattr(prop, "optional", False) else inspect.Parameter.empty,
                annotation=_PY.get(prop.type, str),
            )
            for p, prop in [*((k, obj.properties[k]) for k in keys), *action.params.items()]
        ]
        required = [*keys, *(p for p, prop in action.params.items() if not prop.optional)]
        fn.__name__ = name
        fn.__doc__ = lines[0]
        fn.__signature__ = inspect.Signature(params)  # type: ignore[attr-defined]
        fn.__annotations__ = {p.name: p.annotation for p in params}
        out.append(
            ToolDef(
                name,
                "\n".join(lines),
                {"type": "object", "properties": props, "required": required},
                fn,
                readonly=False,
                approval=action.approval,
            )
        )
    return out
