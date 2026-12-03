"""The ontology's tools, as plain functions with JSON schemas.

``describe(object)`` gives one object type's properties and steps (or the
list of object types); ``query(object, select, where, order_by, limit)``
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

import inspect
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from operonx_ontology.context import block, outline
from operonx_ontology.errors import Problem, QueryError

if TYPE_CHECKING:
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


def read_tools(onto: "Ontology") -> List[ToolDef]:
    spec = onto.spec
    names = list(spec.objects)
    away = set(spec.outside)  # a zone view's neighbours: reachable by steps, not started from
    starts = [n for n in names if n not in away]

    def describe(object: str = "") -> str:  # noqa: A002 - the model's word for it
        """One object type's properties and steps; with no object, all of them in one line each."""
        if not object:
            return "\n".join(outline(spec, n) for n in starts)
        if object not in spec.objects:
            raise QueryError(
                [Problem(f"no object type {object!r} (there are: {', '.join(starts)})")]
            )
        return block(spec, object)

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
    return [
        ToolDef(
            "describe",
            "Show an object type's properties and steps (paths to related objects). "
            "Without an object, list the object types.",
            {
                "type": "object",
                "properties": {"object": {"type": "string", "enum": starts}},
            },
            describe,
        ),
        ToolDef(
            "query",
            QUERY_HELP,
            {
                "type": "object",
                "properties": {
                    "object": {"type": "string", "enum": starts},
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
        key_prop = obj.properties[obj.key]
        props = {obj.key: _field(key_prop)}
        props[obj.key].setdefault("description", f"The {action.on}'s {obj.key}.")
        props.update({p: _field(prop) for p, prop in action.params.items()})
        lines = [action.description or f"{name} on a {action.on}."]
        if action.rules:
            lines.append("Allowed only when:")
            lines += [f"- {r.message or r.rule}" for r in action.rules]
        if action.approval == "always":
            lines.append("A person approves each call before it runs.")

        def fn(_name: str = name, _key: str = obj.key, **kw: Any) -> Any:
            result = onto.act(_name, kw.pop(_key), kw, approved=True)
            return {"done": _name, "result": result} if result is not None else {"done": _name}

        params = [
            inspect.Parameter(
                p, inspect.Parameter.KEYWORD_ONLY, annotation=_PY.get(prop.type, str)
            )  # fmt: skip
            for p, prop in [(obj.key, key_prop), *action.params.items()]
        ]
        fn.__name__ = name
        fn.__doc__ = lines[0]
        fn.__signature__ = inspect.Signature(params)  # type: ignore[attr-defined]
        fn.__annotations__ = {p.name: p.annotation for p in params}
        out.append(
            ToolDef(
                name,
                "\n".join(lines),
                {"type": "object", "properties": props, "required": list(props)},
                fn,
                readonly=False,
                approval=action.approval,
            )
        )
    return out
