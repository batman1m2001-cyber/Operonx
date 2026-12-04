"""YAML → :class:`~operonx_ontology.model.Spec`, with every problem's line.

The file is composed into YAML nodes first, so each key and value keeps its
position; a Pydantic error's ``loc`` and each semantic check map back to the
line that caused it. All problems are collected and raised together.

An ontology is one file or a directory (docs/ONTOLOGY_ZONES_PLAN.md §1): a
folder is a zone, ``ontology.yaml`` at the top names the ontology, a
``zone.yaml`` holds a zone's ``description`` and ``owner``, and every other
``*.yaml`` holds ``objects``, ``links`` and ``actions``. Type names are
unique across the tree; a link lives in its ``from`` type's zone and an
action in its ``on`` type's zone.
"""

from __future__ import annotations

import difflib
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

import yaml
from pydantic import ValidationError

from operonx_ontology.errors import OntologyError, Problem
from operonx_ontology.model import NAME, Spec
from operonx_ontology.rules import check_functions, compile_rule

__all__ = ["parse", "parse_dir", "parse_path"]

Loc = Tuple[Union[str, int], ...]
Marks = Dict[Loc, Tuple[int, int, str]]  # line, column, file ("" in a one-file ontology)
#: The project's rule functions, by the name a rule calls (``load(..., functions=)``).
Functions = Optional[Mapping[str, Callable[..., Any]]]
PARTS = ("objects", "links", "actions")
ZONE_NAME = re.compile(r"^[a-z0-9_]+$")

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


def _to_python(node: yaml.Node, loc: Loc, marks: Marks, file: str = "") -> Any:
    marks.setdefault(loc, (node.start_mark.line + 1, node.start_mark.column + 1, file))
    if isinstance(node, yaml.MappingNode):
        out: Dict[Any, Any] = {}
        for k, v in node.value:
            key = k.value if isinstance(k, yaml.ScalarNode) else _scalar(k)
            marks[loc + (key,)] = (k.start_mark.line + 1, k.start_mark.column + 1, file)
            out[key] = _to_python(v, loc + (key,), marks, file)
        return out
    if isinstance(node, yaml.SequenceNode):
        return [_to_python(v, loc + (i,), marks, file) for i, v in enumerate(node.value)]
    return _scalar(node)


def _line(marks: Marks, loc: Loc) -> Tuple[Optional[int], Optional[int], str]:
    for n in range(len(loc), -1, -1):
        if loc[:n] in marks:
            return marks[loc[:n]]
    return None, None, ""


def _where(loc: Loc) -> str:
    return ".".join(str(p) for p in loc)


def _problem(marks: Marks, loc: Loc, message: str) -> Problem:
    line, col, file = _line(marks, loc)
    return Problem(message, line, col, _where(loc), file)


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
                known += ["optional"] * (loc[2] == "params")
            elif loc[-2:-1] == ("bind",):
                known = ["sql", "table", "python", "source"]
            near = difflib.get_close_matches(str(field), known, n=1)
            msg = f"unknown field {field!r}" + (f"; did you mean {near[0]!r}?" if near else "")
            if " " in str(field):
                msg += " (a comma inside {...} starts a new field: quote the text)"
        elif err["type"] == "missing":
            msg = f"missing field {loc[-1]!r}"
            line, col, file = _line(marks, loc[:-1])
            out.append(Problem(msg, line, col, _where(loc[:-1]), file))
            continue
        out.append(_problem(marks, loc, msg))
    return out


def _semantics(onto: Spec, marks: Marks, functions: Functions = None) -> List[Problem]:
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
        for part in obj.key_parts:
            if part not in obj.properties:
                p(("objects", name, "key"), f"key {part!r} is not one of {name}'s properties")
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
        ends = [link.to] if link.via else [link.from_, link.to]
        for end in dict.fromkeys(ends):
            if onto.objects[end].composite:
                parts = ", ".join(onto.objects[end].key_parts)
                how = "end at" if link.via else "join"
                p(loc, f"link {name}: {end}'s key is ({parts}); a link cannot {how} a type with "
                       "a composite key (a via link may start at one)")  # fmt: skip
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
                compile_rule(
                    rule.rule, resolve, list(action.params), action.on, functions, onto.objects
                )
            except ValueError as exc:
                p(loc + ("rules", i), str(exc))
    return bad


def _compose(text: str, source: str, file: str = "") -> Tuple[Dict[str, Any], Marks]:
    """One YAML document as a dict, with the line of every key and value."""
    try:
        node = yaml.compose(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark else None
        col = mark.column + 1 if mark else None
        raise OntologyError(
            [Problem(f"not YAML: {exc.problem or exc}", line, col, file=file)], source
        )
    if node is None or not isinstance(node, yaml.MappingNode):
        msg = "the file must be a mapping with 'ontology:' and 'objects:'"
        if file:
            msg = "the file must be a mapping"
        raise OntologyError([Problem(msg, 1, file=file)], source)
    marks: Marks = {}
    return _to_python(node, (), marks, file), marks


def _build(data: Dict[str, Any], marks: Marks, source: str, functions: Functions = None) -> Spec:
    try:
        onto = Spec.model_validate(data)
    except ValidationError as exc:
        raise OntologyError(_pydantic(exc, marks, data), source) from None
    problems = _semantics(onto, marks, functions)
    if problems:
        raise OntologyError(problems, source)
    return onto


def check_function_names(functions: Functions, source: str = "<ontology>") -> None:
    """Raises:
    OntologyError: a project function that is not a name, shadows a built-in, or is not callable.
    """
    bad = check_functions(functions)
    if bad:
        raise OntologyError([Problem(m) for m in bad], source)


def parse(text: str, source: str = "<ontology>", functions: Functions = None) -> Spec:
    """Parse and check an ontology document; its rules may call ``functions``.

    Raises:
        OntologyError: every problem found, each with its line.
    """
    check_function_names(functions, source)
    data, marks = _compose(text, source)
    for key in ("zones", "zone_of"):  # a zone is a folder (Z1), never a field
        if key in data:
            raise OntologyError([_problem(marks, (key,), f"unknown field {key!r}")], source)
    return _build(data, marks, source, functions)


def parse_path(path: Union[str, Path], functions: Functions = None) -> Spec:
    """A file or a directory ontology."""
    path = Path(path)
    if path.is_dir():
        return parse_dir(path, functions)
    return parse(path.read_text(encoding="utf-8"), str(path), functions)


def _known_keys(data: Dict[str, Any], marks: Marks, allowed: List[str], what: str) -> List[Problem]:
    out = []
    for key in data:
        if key not in allowed:
            near = difflib.get_close_matches(str(key), allowed, n=1)
            msg = f"unknown field {key!r} in {what}"
            msg += f"; did you mean {near[0]!r}?" if near else ""
            out.append(_problem(marks, (key,), msg))
    return out


def parse_dir(root: Union[str, Path], functions: Functions = None) -> Spec:
    """Parse and check a directory ontology: every problem, each with its file and line.

    Raises:
        OntologyError: every problem found.
    """
    root = Path(root)
    source = str(root)
    check_function_names(functions, source)
    head_file = root / "ontology.yaml"
    if not head_file.is_file():
        msg = "a directory ontology has ontology.yaml at its top (ontology: <name>)"
        raise OntologyError([Problem(msg)], source)
    bad: List[Problem] = []
    data: Dict[str, Any] = {part: {} for part in PARTS}
    marks: Marks = {}
    zones: Dict[str, Dict[str, Any]] = {}
    home: Dict[Tuple[str, str], str] = {}  # (part, name) → the zone it is written in
    twice: set = set()  # object types defined again: their zone is not known
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "_")))
        here = Path(folder)
        rel = here.relative_to(root).parts
        path = ".".join(rel)
        if rel:
            if not ZONE_NAME.match(rel[-1]):
                msg = f"zone folder {rel[-1]!r}: a zone name is lowercase letters, digits and _"
                bad.append(Problem(msg, file=str(here)))
            parent = ".".join(rel[:-1]) or None
            zones[path] = {"parent": parent, "owner": zones[parent]["owner"] if parent else ""}
        for name in sorted(f for f in files if f.endswith((".yaml", ".yml"))):
            file = here / name
            try:
                doc, m = _compose(file.read_text(encoding="utf-8"), source, str(file))
            except OntologyError as exc:
                bad += exc.problems
                continue
            if name in ("zone.yaml", "zone.yml"):
                if not rel:
                    msg = "the top folder's description is in ontology.yaml"
                    bad.append(Problem(msg, 1, file=str(file)))
                    continue
                bad += _known_keys(doc, m, ["description", "owner"], "zone.yaml")
                for key in ("description", "owner"):
                    if isinstance(doc.get(key), str):
                        zones[path][key] = doc[key]
                continue
            header = not rel and name == "ontology.yaml"
            allowed = ["ontology", "description", *PARTS] if header else list(PARTS)
            for p in _known_keys(doc, m, allowed, "a zone file"):
                if p.where == "ontology":
                    msg = "only ontology.yaml at the top names the ontology"
                    p = Problem(msg, p.line, p.column, p.where, p.file)
                bad.append(p)
            if header:
                marks.update({k: v for k, v in m.items() if len(k) == 1})
                data.update({k: doc[k] for k in ("ontology", "description") if k in doc})
            for part in PARTS:
                items = doc.get(part)
                if not isinstance(items, dict):
                    continue
                for item, body in items.items():
                    if item in data[part]:
                        line, _, first = _line(marks, (part, item))
                        what = {"objects": "object type", "links": "link", "actions": "action"}
                        msg = f"{what[part]} {item!r} is also defined in {first}, line {line}: "
                        msg += "names are unique across the ontology"
                        bad.append(_problem(m, (part, item), msg))
                        twice.add(item)
                        continue
                    data[part][item] = body
                    home[part, item] = path
                    marks.update({k: v for k, v in m.items() if k[:2] == (part, item)})
    zone_of = {n: home["objects", n] for n in data["objects"]}
    for part, end in (("links", "from"), ("actions", "on")):
        for item, body in data[part].items():
            owner = body.get(end) if isinstance(body, dict) else None
            if owner in zone_of and owner not in twice and zone_of[owner] != home[part, item]:
                kind, a = ("link", "a") if part == "links" else ("action", "an")
                there = zone_of[owner] or "the top folder"
                written = home[part, item] or "the top folder"
                msg = f"{kind} {item!r} is written in zone {written} but its {end} type "
                msg += f"{owner} lives in {there}: {a} {kind} lives in its {end} type's zone"
                bad.append(_problem(marks, (part, item), msg))
    if "ontology" not in data:
        bad.append(Problem("missing field 'ontology'", 1, file=str(head_file)))
    if bad:
        raise OntologyError(bad, source)
    data["zones"] = zones
    data["zone_of"] = zone_of
    return _build(data, marks, source, functions)
