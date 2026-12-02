"""Actions: a call is checked against its action's rules, then run.

An action names the object type it acts ``on``, its ``params``, the
``rules`` a call must pass, the function that does it (``run: {python:
"module:function"}``, called as ``fn(onto, key, **params)``) and whether a
person approves it first (``approval: always``). The ontology only reads
(a SQLite path is opened read-only): the function writes through the
host's own connection, and the ontology re-reads its data after it::

    o.check(action="cancel_order", key=7, params={"reason": "late"})   # [] or the broken rules
    o.act("cancel_order", 7, {"reason": "late"})                       # runs, or ActionRefused

A rule reads the instance through its paths (``status``,
``customer.tier``, ``count(items)``) and the call's ``params``. Each path
is read with one query on the instance's key, so a rule sees what a query
would. An unknown value never passes an ordering rule. ``today()`` and
``days_since(date)`` use the real date unless the ontology pins one
(``Ontology(today=...)``), which a benchmark does.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from operonx_ontology.errors import Problem, QueryError
from operonx_ontology.model import Action, Property
from operonx_ontology.rules import Compiled, compile_rule, pinned_today

if TYPE_CHECKING:
    from operonx_ontology.ontology import Ontology

__all__ = ["ActionRefused", "check_call", "compiled_rules", "run_call"]


class ActionRefused(QueryError):
    """The call breaks the action's rules (or names no instance, or bad
    params); ``issues`` says which, in the rule's own words."""


def compiled_rules(onto: "Ontology", name: str) -> List[Tuple[Compiled, str]]:
    action = onto.spec.actions[name]

    def resolve(path: str) -> bool:
        return onto.spec.resolve(action.on, path).many

    return [
        (compile_rule(r.rule, resolve, list(action.params), action.on), r.message)
        for r in action.rules
    ]


def _coerce(prop: Property, name: str, value: Any) -> Tuple[Any, Optional[str]]:
    from operonx_ontology.query import _one

    if value is None:
        return None, f"{name} is required"
    return _one(prop, name, value)


def check_call(
    onto: "Ontology", name: str, key: Any, params: Optional[Dict[str, Any]] = None
) -> Tuple[List[Problem], Any, Dict[str, Any]]:
    """Every reason the call may not run (empty when it may), with the key
    and params coerced to their types."""
    spec = onto.spec
    if name not in spec.actions:
        known = ", ".join(spec.actions) or "none"
        return [Problem(f"no action {name!r} (actions: {known})")], key, dict(params or {})
    action: Action = spec.actions[name]
    obj = spec.objects[action.on]
    bad: List[Problem] = []
    params = dict(params or {})
    for extra in sorted(set(params) - set(action.params)):
        known = ", ".join(action.params) or "none"
        bad.append(Problem(f"{name} takes no parameter {extra!r} (params: {known})"))
    given: Dict[str, Any] = {}
    for pname, prop in action.params.items():
        value, msg = _coerce(prop, pname, params.get(pname))
        if msg:
            bad.append(Problem(msg, where=f"params.{pname}"))
        given[pname] = value
    key, msg = _coerce(obj.properties[obj.key], obj.key, key)
    if msg:
        bad.append(Problem(msg, where=obj.key))
    if bad:
        return bad, key, given

    def read(path: str, many: bool) -> Any:
        if path.startswith("params."):
            return given[path[len("params.") :]]
        r = onto.query(
            {
                "object": action.on,
                "select": [path],
                "where": [{"path": obj.key, "op": "=", "value": key}],
                "limit": 500,
            }
        )
        values = [row[0] for row in r.rows]
        return values if many else (values[0] if values else None)

    if not onto.query(
        {
            "object": action.on,
            "select": ["count()"],
            "where": [{"path": obj.key, "op": "=", "value": key}],
        }  # fmt: skip
    ).rows[0][0]:
        return [Problem(f"no {action.on} with {obj.key} {key!r}")], key, given
    with pinned_today(onto.today):
        for rule, message in compiled_rules(onto, name):
            seen: Dict[str, Any] = {}

            def reading(path: str, many: bool, seen: Dict[str, Any] = seen) -> Any:
                seen[path] = read(path, many)
                return seen[path]

            if not rule.evaluate(reading):
                # what the instance holds, so the refusal can be explained truly
                facts = ", ".join(
                    f"{p} is {v!r}" for p, v in seen.items() if not p.startswith("params.")
                )
                text = message or f"not allowed: {rule.source}"
                bad.append(Problem(f"{text} ({facts})" if facts else text, where=rule.source))
    return bad, key, given


def run_call(
    onto: "Ontology",
    name: str,
    key: Any,
    params: Optional[Dict[str, Any]] = None,
    approved: bool = False,
) -> Any:
    """Check the call, then run it.

    Raises:
        ActionRefused: a rule refuses it, it needs an approval it does not
            have, or the action has nothing to run.
    """
    bad, key, given = check_call(onto, name, key, params)
    if bad:
        raise ActionRefused(bad)
    action = onto.spec.actions[name]
    if action.approval == "always" and not approved:
        raise ActionRefused([Problem(f"{name} needs a person's approval first")])
    if action.run is None:
        raise ActionRefused([Problem(f"{name} has no run: nothing to do")])
    module, _, fn = action.run.python.partition(":")
    result = getattr(importlib.import_module(module), fn)(onto, key, **given)
    onto.refresh()
    return result
