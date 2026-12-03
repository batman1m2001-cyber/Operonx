"""YAML → :class:`~operonx_ontology.model.Spec`, with every problem's line.

The file is composed into YAML nodes first, so each key and value keeps its
position; a Pydantic error's ``loc`` and each semantic check map back to the
line that caused it. All problems are collected and raised together.
"""

from __future__ import annotations

import difflib
from typing import Any, Dict, List, Optional, Tuple, Union

import yaml
from pydantic import ValidationError

from operonx_ontology.errors import OntologyError, Problem
from operonx_ontology.model import NAME, Spec
from operonx_ontology.rules import compile_rule

__all__ = ["parse"]

Loc = Tuple[Union[str, int], ...]
Marks = Dict[Loc, Tuple[int, int]]

_FIELDS = {
    (): ["ontology", "description", "objects", "links", "actions"],
    ("objects", "*"): ["description", "aliases", "key", "properties", "bind"],
    ("links", "*"): [
        "from",
        "to",
        "description",
        "via",
        "bind",
        "many",
        "inverse",
        "inverse_many",
    ],
    ("actions", "*"): ["on", "description", "params", "rules", "run", "approval"],
}


def _scalar(node: yaml.Node) -> Any:
    return yaml.SafeLoader("").construct_object(node, deep=True)


def _to_python(node: yaml.Node, loc: Loc, marks: Marks) -> Any:
    marks.setdefault(loc, (node.start_mark.line + 1, node.start_mark.column + 1))
    if isinstance(node, yaml.MappingNode):
        out: Dict[Any, Any] = {}
        for k, v in node.value:
            key = k.value if isinstance(k, yaml.ScalarNode) else _scalar(k)
            marks[loc + (key,)] = (k.start_mark.line + 1, k.start_mark.column + 1)
            out[key] = _to_python(v, loc + (key,), marks)
        return out
    if isinstance(node, yaml.SequenceNode):
        return [_to_python(v, loc + (i,), marks) for i, v in enumerate(node.value)]
    return _scalar(node)


def _line(marks: Marks, loc: Loc) -> Tuple[Optional[int], Optional[int]]:
    for n in range(len(loc), -1, -1):
        if loc[:n] in marks:
            return marks[loc[:n]]
    return None, None


def _where(loc: Loc) -> str:
    return ".".join(str(p) for p in loc)


def _problem(marks: Marks, loc: Loc, message: str) -> Problem:
    line, col = _line(marks, loc)
    return Problem(message, line, col, _where(loc))


def _pydantic(exc: ValidationError, marks: Marks, data: Any) -> List[Problem]:
    out = _pydantic_all(exc, marks)
    meant = {
        (p.where.rpartition(".")[0], p.message.split("did you mean ")[1][1:-2])
        for p in out
        if p.message.startswith("unknown field") and "did you mean" in p.message
    }
    return [
        p
        for p in out
        if not (p.message.startswith("missing field") and (p.where, p.message[15:-1]) in meant)
    ]


def _pydantic_all(exc: ValidationError, marks: Marks) -> List[Problem]:
    out = []
    for err in exc.errors():
        loc = tuple(p for p in err["loc"] if not (isinstance(p, str) and p.endswith("]")))
        msg = err["msg"].removeprefix("Value error, ")
        if err["type"] == "extra_forbidden":
            field = loc[-1]
            parent = tuple("*" if i == 1 and len(loc) >= 3 else p for i, p in enumerate(loc[:-1]))
            known = _FIELDS.get(parent, [])
            if len(loc) == 5 and loc[2] in ("properties", "params"):
                known = ["type", "description", "enum", "aliases"]
            elif loc[-2:-1] == ("bind",):
                known = ["sql", "table", "python", "source"]
            near = difflib.get_close_matches(str(field), known, n=1)
            msg = f"unknown field {field!r}" + (f"; did you mean {near[0]!r}?" if near else "")
            if " " in str(field):
                msg += " (a comma inside {...} starts a new field: quote the text)"
        elif err["type"] == "missing":
            msg = f"missing field {loc[-1]!r}"
            line, col = _line(marks, loc[:-1])
            out.append(Problem(msg, line, col, _where(loc[:-1])))
            continue
        out.append(_problem(marks, loc, msg))
    return out


def _semantics(onto: Spec, marks: Marks) -> List[Problem]:
    bad: List[Problem] = []

    def p(loc: Loc, msg: str) -> None:
        bad.append(_problem(marks, loc, msg))

    def known(name: str, what: str, loc: Loc) -> bool:
        if name in onto.objects:
            return True
        near = difflib.get_close_matches(name, onto.objects, n=1)
        p(loc, f"no object type {name!r}" + (f"; did you mean {near[0]!r}?" if near else ""))
        return False

    for kind in ("objects", "links", "actions"):
        for name in getattr(onto, kind):
            if not NAME.match(name):
                p((kind, name), f"{name!r} is not a name (letters, digits, _)")
    for name, obj in onto.objects.items():
        if obj.key not in obj.properties:
            p(("objects", name, "key"), f"key {obj.key!r} is not one of {name}'s properties")
        for prop in obj.properties:
            if not NAME.match(prop):
                p(("objects", name, "properties", prop), f"{prop!r} is not a name")
    for name, link in onto.links.items():
        loc = ("links", name)
        ok = known(link.from_, "from", loc + ("from",)) & known(link.to, "to", loc + ("to",))
        if not ok:
            continue
        if link.via and link.via not in onto.objects[link.from_].properties:
            p(loc + ("via",), f"via {link.via!r} is not a property of {link.from_}")
        if name in onto.objects[link.from_].properties:
            p(loc, f"link {name!r} has the name of a property of {link.from_}")
        if link.inverse and link.inverse in onto.objects[link.to].properties:
            p(loc + ("inverse",), f"inverse {link.inverse!r} is a property of {link.to}")
    seen: Dict[Tuple[str, str], str] = {}
    for name, link in onto.links.items():
        steps = [(link.from_, name)] + ([(link.to, link.inverse)] if link.inverse else [])
        for obj, step in steps:
            if (obj, step) in seen:
                p(("links", name), f"{obj} already has a step named {step!r} ({seen[obj, step]})")
            seen[obj, step] = f"link {name}"
    for name, action in onto.actions.items():
        loc = ("actions", name)
        if name in ("describe", "query"):
            p(loc, f"{name!r} is the name of a read tool; call the action something else")
        if not known(action.on, "on", loc + ("on",)):
            continue
        if action.run is not None and not all(action.run.partition(":")[::2]):
            p(loc + ("run",), "an action runs a python function: run: module:function")

        def resolve(path: str, on=action.on) -> bool:
            return onto.resolve(on, path).many

        for i, rule in enumerate(action.rules):
            try:
                compile_rule(rule.rule, resolve, list(action.params), action.on)
            except ValueError as exc:
                p(loc + ("rules", i), str(exc))
    return bad


def parse(text: str, source: str = "<ontology>") -> Spec:
    """Parse and check an ontology document.

    Raises:
        OntologyError: every problem found, each with its line.
    """
    try:
        node = yaml.compose(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark else None
        col = mark.column + 1 if mark else None
        raise OntologyError([Problem(f"not YAML: {exc.problem or exc}", line, col)], source)
    if node is None or not isinstance(node, yaml.MappingNode):
        msg = "the file must be a mapping with 'ontology:' and 'objects:'"
        raise OntologyError([Problem(msg, 1)], source)
    marks: Marks = {}
    data = _to_python(node, (), marks)
    try:
        onto = Spec.model_validate(data)
    except ValidationError as exc:
        raise OntologyError(_pydantic(exc, marks, data), source) from None
    problems = _semantics(onto, marks)
    if problems:
        raise OntologyError(problems, source)
    return onto
