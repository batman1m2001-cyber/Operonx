"""``operonx know --sheet``: one page that is enough to use the library for ordinary work.

``docs/V2_SYSTEM_PLAN.md`` 18.12, "learn the library at once". The page is placed in a
project's ``AGENTS.md`` (:func:`operonx.guide.agents_block`), so it costs no call. It is
``sheet.md`` beside this module with its marks filled from the code when it is shown, so no
signature, port or resources.yaml field on it can go stale; the rules and the example are
the only hand-written lines. At most :data:`LIMIT` tokens (:func:`operonx.know.tokens`).

The marks, each ``{{what NAME option=a,b}}``:

* ``{{sig NAME}}``: ``(param: type = default, ...)``, the parameters a caller gives
  (``skip=`` some; ``keep=`` only these, the rest one ``...``; ``types=OTHER`` reads missing
  types from another signature: a block's ``.of`` from its class).
* ``{{in CLASS}}`` / ``{{out CLASS}}``: a block class's input / output ports;
  ``{{ports CLASS}}``: ``verb: in -> out`` for each verb of a class shown verb by verb.
* ``{{fields CATEGORY}}``: a resources.yaml entry's fields (``CATEGORY:API_TYPE`` for the
  fields one api_type adds, ``extra=1``; ``skip=`` some); ``{{also}}`` the keys every
  resource takes.
* ``{{attrs NAME}}``: a class's public fields and properties; ``{{values NAME}}`` a tuple's.
* ``{{imports a,b}}``: one import line per module the names come from.
* ``{{rare}}`` / ``{{rare_resources}}``: the kinds / resource categories no line shows.
* ``{{version}}``.

A line under "## Blocks" that starts ``- <kind>:`` shows that kind; :func:`shown_kinds`
reads them, and ``{{rare}}`` names every other kind, so none is ever missing.
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

__all__ = ["LIMIT", "SHEET", "example", "render", "resolve", "rules", "shown_kinds"]

SHEET = Path(__file__).resolve().parent / "sheet.md"
#: The most tokens (characters / 4) the sheet takes, as shown.
LIMIT = 2500

_MARK = re.compile(r"\{\{(\w+)(?:\s+([^}\s]+))?((?:\s+\w+=[^}\s]*)*)\s*\}\}")
_KIND_LINE = re.compile(r"^- (\w+): ", re.M)
#: Parameters every block takes or no caller writes.
_NEVER = {"self", "cls", "inputs", "outputs", "extra_fields"}


# -- names ------------------------------------------------------------------------------


def resolve(name: str) -> Tuple[str, Any]:
    """``(module, object)`` for a public name (``LLMOp``, ``Store.writes``) or a dotted path
    (``operonx.core.ops.if_``). KeyError when it is neither."""
    from operonx.know.reference import find

    found = find(name)
    if found is not None and found[0] == name:
        return found[1], found[2]
    parts = name.split(".")
    for cut in range(len(parts) - 1, 0, -1):
        try:
            obj: Any = importlib.import_module(".".join(parts[:cut]))
        except ImportError:
            continue
        module = ".".join(parts[:cut])
        try:
            for part in parts[cut:]:
                obj = getattr(obj, part)
        except AttributeError:
            break
        return module, obj
    raise KeyError(f"the sheet names {name!r}: no such public name or path")


def _short(name: str) -> str:
    return name.rpartition(".")[2]


# -- signatures -------------------------------------------------------------------------


def _type(annotation: Any) -> str:
    """``_type_text``'s, shorter still: ``dict``, ``list[str]``; ``Any`` says nothing."""
    from operonx.know.reference import _type_text

    text = re.sub(r"\s*\|\s*", "|", _type_text(annotation))
    if text.endswith("|None"):
        text = text[: -len("|None")] + "?"
    text = re.sub(r"\b(?:Dict|Mapping)\[[^\]]*\]", "dict", text)
    text = re.sub(r"\bDict\b", "dict", text)
    text = re.sub(r"\b(?:List|Sequence)\[", "list[", text)
    text = re.sub(r"\bUnion\[(str|int), [^\]]*\]", r"\1|...", text)
    return "" if text in ("Any", "Any?") else text


def _param(p: inspect.Parameter, annotation: Any) -> str:
    from operonx.know.reference import _default_text

    kind = _type(annotation)
    default = "" if p.default is p.empty else _default_text(p.default)
    if p.default is not p.empty and not default:  # a sentinel: it may be left out
        return f"{p.name}: {kind.rstrip('?')}?" if kind else f"{p.name}=..."
    if kind.endswith("?") and default == "None":
        return f"{p.name}: {kind}"
    if kind and default:
        return f"{p.name}: {kind} = {default}"
    if kind:
        return f"{p.name}: {kind}"
    return f"{p.name}={default}" if default else p.name


def _sig(name: str, skip: List[str], types: Optional[str], keep: List[str]) -> str:
    from operonx.know.reference import _signature

    _, obj = resolve(name)
    sig = _signature(obj)
    if sig is None:
        raise KeyError(f"the sheet's {{{{sig {name}}}}}: no signature")
    more: Dict[str, Any] = {}
    if types:
        other = _signature(resolve(types)[1])
        more = {p.name: p.annotation for p in other.parameters.values()} if other else {}
    parts: List[str] = []
    star = False
    for p in sig.parameters.values():
        if p.name in _NEVER or p.name in skip or p.name.startswith("_"):
            continue
        if keep and p.name not in keep:
            if "..." not in parts:
                parts.append("...")
            continue
        if p.kind is p.VAR_POSITIONAL:
            parts.append(f"*{p.name}")
            star = True
            continue
        if p.kind is p.VAR_KEYWORD:
            parts.append(f"**{p.name}")
            continue
        if p.kind is p.KEYWORD_ONLY and not star:
            parts.append("*")
            star = True
        annotation = p.annotation
        if annotation is p.empty:
            annotation = more.get(p.name, p.empty)
        parts.append(_param(p, annotation))
    return f"({', '.join(parts)})"


# -- ports ------------------------------------------------------------------------------


def _class_ports(name: str) -> Dict[str, Any]:
    from operonx.cli.blocks import class_ports
    from operonx.core.kinds import KINDS

    _, cls = resolve(name)
    for kind in KINDS:
        for kc in kind.classes:
            if kc.name.endswith("." + cls.__name__):
                ports = class_ports(cls, kind.class_verbs(kc))
                if ports is not None:
                    return ports
    raise KeyError(f"the sheet's ports of {name!r}: not a block class with fixed ports")


def _names(params: Dict[str, Any]) -> str:
    return ", ".join(params) or "-"


def _in(name: str, skip: List[str]) -> str:
    ports = _class_ports(name)
    return ", ".join(n for n in ports["in"] if n not in skip) or "-"


def _out(name: str) -> str:
    return _names(_class_ports(name)["out"])


def _ports(name: str) -> str:
    ports = _class_ports(name)
    return "; ".join(
        f"{verb}: {_names(p['in'])} -> {_names(p['out'])}" for verb, p in ports.items()
    )


# -- resources --------------------------------------------------------------------------


def _field(key: str, kind: str, default: str) -> str:
    if default == "required":
        return f"{key}*: {kind}" if kind else f"{key}*"
    if kind.endswith("?") and default == "None":
        return f"{key}: {kind}"
    if default == "(made)":
        return f"{key}: {kind}" if kind else key
    return f"{key}: {kind} = {default}" if kind else f"{key} = {default}"


def _fields(spec: str, extra: bool, skip: List[str]) -> str:
    """The fields of a resources.yaml entry; *extra*: only those ``category:api_type`` adds
    to the category's own. A field whose line calls it an old form is left out."""
    from operonx.know.reference import _config_class, _field_lines, resource_fields

    category, _, api_type = spec.partition(":")
    cls, _ = _config_class(category, api_type or None)
    lines = _field_lines(cls)
    base = set()
    if extra:
        base = {k for k, *_ in resource_fields(category)}
    out = []
    for key, kind, default, _line in resource_fields(category, api_type or None):
        if key in base or key in skip or lines.get(key, "").lower().startswith("the old form"):
            continue
        out.append(_field(key, _type(kind) if kind else "", default))
    return ", ".join(out)


def _also() -> str:
    from operonx.know.reference import HUB_KEYS

    return HUB_KEYS


# -- the rest ---------------------------------------------------------------------------


def _attrs(name: str, skip: List[str]) -> str:
    _, cls = resolve(name)
    out = [f.name for f in dataclasses.fields(cls)] if dataclasses.is_dataclass(cls) else []
    out += [n for n, v in vars(cls).items() if isinstance(v, property) and not n.startswith("_")]
    out += [n for n in getattr(cls, "__annotations__", {}) if n not in out]
    return ", ".join(n for n in dict.fromkeys(out) if n not in skip)


def _values(name: str) -> str:
    return "|".join(str(v) for v in resolve(name)[1])


def _imports(names: str) -> str:
    by_module: Dict[str, List[str]] = {}
    for name in names.split(","):
        module, _ = resolve(name)
        by_module.setdefault(module, []).append(_short(name))
    return "; ".join(f"from {m} import {', '.join(ns)}" for m, ns in by_module.items())


def _kinds() -> List[Any]:
    from operonx.core.kinds import KINDS

    return list(KINDS)


def shown_kinds(text: Optional[str] = None) -> List[str]:
    """The kinds a line of the sheet shows (``- llm: ...``), from its text."""
    text = SHEET.read_text(encoding="utf-8") if text is None else text
    known = {k.name for k in _kinds()}
    return [k for k in _KIND_LINE.findall(text) if k in known]


def _rare(text: str) -> str:
    shown = set(shown_kinds(text))
    return ", ".join(k.name for k in _kinds() if k.name not in shown)


def _rare_resources(text: str) -> str:
    shown = set(re.findall(r"^- (\w+): ", text.split("## resources.yaml", 1)[-1], re.M))
    cats = [k.resource_category for k in _kinds() if k.resource_category]
    return ", ".join(c for c in dict.fromkeys(cats) if c not in shown)


def _fill(text: str) -> str:
    from operonx import __version__

    def one(m: "re.Match[str]") -> str:
        what, name = m.group(1), m.group(2) or ""
        opts = dict(o.split("=", 1) for o in m.group(3).split())
        skip = [s for s in opts.get("skip", "").split(",") if s]
        keep = [s for s in opts.get("keep", "").split(",") if s]
        if what == "sig":
            return _sig(name, skip, opts.get("types"), keep)
        if what == "in":
            return _in(name, skip)
        if what == "out":
            return _out(name)
        if what == "ports":
            return _ports(name)
        if what == "fields":
            return _fields(name, bool(opts.get("extra")), skip)
        if what == "also":
            return _also()
        if what == "attrs":
            return _attrs(name, skip)
        if what == "values":
            return _values(name)
        if what == "imports":
            return _imports(name)
        if what == "rare":
            return _rare(text)
        if what == "rare_resources":
            return _rare_resources(text)
        if what == "version":
            return __version__
        raise KeyError(f"the sheet has a mark it does not know: {m.group(0)}")

    return _MARK.sub(one, text)


def render() -> str:
    """The sheet, every mark filled from the code as it is now."""
    from operonx.know.reference import _ascii

    return _ascii(_fill(SHEET.read_text(encoding="utf-8"))).rstrip() + "\n"


def _section(text: str, title: str) -> str:
    found = re.search(rf"^## {re.escape(title)}.*?(?=^## |\Z)", text, re.S | re.M)
    if found is None:
        raise KeyError(f"the sheet has no section {title!r}")
    return found.group(0)


def rules(text: Optional[str] = None) -> str:
    """The hand-written rules, as the file holds them."""
    return _section(SHEET.read_text(encoding="utf-8") if text is None else text, "Rules")


def example(text: Optional[str] = None) -> Dict[str, str]:
    """The example's files, ``{path: text}``, from its fences (```` ```python file=x.py ````)."""
    part = _section(render() if text is None else text, "Example")
    fence = re.compile(r"^```\w+ file=(\S+)\n(.*?)^```", re.S | re.M)
    return {m.group(1): m.group(2) for m in fence.finditer(part)}
