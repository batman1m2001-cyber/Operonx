"""The ontology's read tools, as plain functions with JSON schemas.

``describe(object)`` gives one object type's properties and steps (or the
list of object types); ``query(object, select, where, order_by, limit)``
runs a structured query (:mod:`operonx_ontology.query`). A query the
ontology refuses raises :class:`~operonx_ontology.errors.QueryError`
whose message names what exists, so the model can fix the call.

These carry no framework; :mod:`operonx_ontology.operonx` makes them
operonx-agents tools.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from operonx_ontology.context import block, outline
from operonx_ontology.errors import Problem, QueryError

if TYPE_CHECKING:
    from operonx_ontology.ontology import Ontology

__all__ = ["ToolDef", "read_tools"]


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    schema: Dict[str, Any]
    fn: Callable[..., Any]
    readonly: bool = True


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

    def describe(object: str = "") -> str:  # noqa: A002 - the model's word for it
        """One object type's properties and steps; with no object, all of them in one line each."""
        if not object:
            return "\n".join(outline(spec, n) for n in names)
        if object not in spec.objects:
            raise QueryError(
                [Problem(f"no object type {object!r} (there are: {', '.join(names)})")]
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
                "properties": {"object": {"type": "string", "enum": names}},
            },
            describe,
        ),
        ToolDef(
            "query",
            QUERY_HELP,
            {
                "type": "object",
                "properties": {
                    "object": {"type": "string", "enum": names},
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
