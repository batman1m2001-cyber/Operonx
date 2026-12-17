"""A reference generated from the code, at the moment it is asked for, so it cannot go stale.

``operonx know <Name>`` for a public name (a class, an op, a decorator, a function or a
value exported from :data:`MODULES`): its signature, the first line of its docstring and
one line per parameter, read from the docstring's ``Args:`` / ``Attributes:`` sections.
``operonx know resource <category>[:<api_type>]``: every field a resources.yaml entry of
that category takes, with its type, default and one line.

An answer is kept under :data:`LIMIT` tokens. A hand-written card of the same name wins
(:mod:`operonx.know`); what is written here is added to it only for the parameters the
card does not name (:func:`lacking`).
"""

from __future__ import annotations

import ast
import enum
import importlib
import importlib.util
import inspect
import re
import types
import typing
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

__all__ = [
    "LIMIT",
    "MODULES",
    "doc_line",
    "find",
    "lacking",
    "public_names",
    "reference",
    "resource",
    "undocumented",
]

#: Where a public name is looked for, in this order.
MODULES = (
    "operonx",
    "operonx.app",
    "operonx.providers.ops",
    "operonx.stores",
    "operonx.testing",
    "operonx.providers.stores",
)

#: The most tokens (characters / 4) one generated answer takes.
LIMIT = 450

ASK = "Do not read the library's source: ask `operonx know <Name>`."

_SECTIONS = re.compile(
    r"^(Args|Arguments|Parameters|Params|Attributes|Keyword Args|Keyword Arguments|Kwargs):\s*$"
)
_ENTRY = re.compile(r"^\*{0,2}(\w+)\s*(?:\(([^)]*)\))?\s*:\s*(.*)$")
_RST = re.compile(r"^:param\s+(?:[^:]*\s)?(\w+):\s*(.*)$")


def _tokens(text: str) -> int:
    return len(text) // 4


_PLAIN = {
    "\u2014": "--",
    "\u2013": "-",
    "\u00a7": "s.",
    "\u2026": "...",
    "\u2192": "->",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u00d7": "x",
}


def _ascii(text: str) -> str:
    """*text* in ASCII, as every page of ``operonx know`` is, so any console prints it."""
    return "".join(_PLAIN.get(c, c if ord(c) < 128 else "?") for c in text)


# -- the names --------------------------------------------------------------------------


def public_names() -> Dict[str, str]:
    """Every public name -> the module it is imported from (the first of :data:`MODULES`)."""
    found: Dict[str, str] = {}
    for module in MODULES:
        try:
            mod = importlib.import_module(module)
        except ImportError:  # pragma: no cover — an extra not installed
            continue
        for name in getattr(mod, "__all__", ()):
            if not name.startswith("_"):
                found.setdefault(name, module)
    return found


def find(words: str) -> Optional[Tuple[str, str, Any]]:
    """``(name, module, object)`` for a public name, ``Store.writes`` for a member of one;
    the name's case only when no other spelling matches. None when it is not one."""
    head, _, rest = words.strip().partition(".")
    every = public_names()
    if head not in every:
        lower = [n for n in every if n.lower() == head.lower()]
        if len(lower) != 1:
            return None
        head = lower[0]
    obj = getattr(importlib.import_module(every[head]), head)
    name = head
    for part in filter(None, rest.split(".")):
        if part.startswith("_") or not hasattr(obj, part):
            return None
        obj, name = getattr(obj, part), f"{name}.{part}"
    return name, every[head], obj


# -- reading the code -------------------------------------------------------------------


def _own_doc(obj: Any) -> str:
    """The docstring *obj* has itself; a value's is its ``#:`` comment, never its type's."""
    if inspect.isclass(obj) or inspect.isroutine(obj) or inspect.ismodule(obj):
        return inspect.getdoc(obj) or ""
    if isinstance(obj, property):
        return inspect.getdoc(obj) or ""
    return ""


def _value_doc(module: str, name: str, depth: int = 0) -> str:
    """The ``#:`` comment above ``name = ...`` where *module* gets *name* from: its own
    assignment, else the module it imports the name from, followed by reading the source
    (nothing is imported)."""
    spec = importlib.util.find_spec(module)
    if spec is None or not spec.origin or not spec.origin.endswith(".py") or depth > 8:
        return ""
    text = Path(spec.origin).read_text(encoding="utf-8")
    lines = text.splitlines()
    package = module if spec.origin.endswith("__init__.py") else module.rpartition(".")[0]
    for node in ast.parse(text).body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [node.target.id]
        if name in targets:
            above = []
            i = node.lineno - 2
            while i >= 0 and lines[i].strip().startswith("#:"):
                above.insert(0, lines[i].strip()[2:].strip())
                i -= 1
            return " ".join(above)
        if isinstance(node, ast.ImportFrom) and any(
            (a.asname or a.name) == name for a in node.names
        ):
            source = node.module or ""
            if node.level:
                base = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                source = f"{base}.{source}" if source else base
            return _value_doc(source, name, depth + 1)
    return ""


def doc_line(name: str, obj: Any, module: Optional[str] = None) -> str:
    """The first line (sentence) of *obj*'s own docstring, or of a value's ``#:`` comment
    in *module* (or where it imports it from)."""
    doc = _own_doc(obj)
    if not doc and module and not (inspect.isclass(obj) or inspect.isroutine(obj)):
        doc = _value_doc(module, name)
    first = doc.strip().split("\n\n")[0].replace("\n", " ").strip()
    return first


def _param_lines(doc: str) -> Dict[str, str]:
    """Parameter name -> its first line, from ``Args:``-style sections and ``:param x:``."""
    out: Dict[str, str] = {}
    lines = doc.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        rst = _RST.match(line.strip())
        if rst:
            out.setdefault(rst.group(1), rst.group(2).strip())
        if not _SECTIONS.match(line.strip()):
            i += 1
            continue
        base = len(line) - len(line.lstrip())
        i += 1
        entry_indent = None
        current = None
        while i < len(lines):
            text = lines[i]
            if not text.strip():
                i += 1
                continue
            indent = len(text) - len(text.lstrip())
            if indent <= base:
                break
            if entry_indent is None:
                entry_indent = indent
            if indent == entry_indent:
                match = _ENTRY.match(text.strip())
                current = match.group(1) if match and match.group(1) not in out else None
                if current:
                    out[current] = match.group(3).strip()
            elif current:
                out[current] = f"{out[current]} {text.strip()}".strip()  # its next line
            i += 1
    return out


def _sentence(text: str, width: int = 90) -> str:
    """The first sentence of *text*, at most *width* characters."""
    text = " ".join(text.split()).replace("``", "`")
    cut = re.split(r"(?<=[.;])\s", text, maxsplit=1)[0]
    if len(cut) > width:
        cut = cut[: width - 3].rstrip() + "..."
    return cut


def _type_text(annotation: Any) -> str:
    """A short name for a type: ``int?`` for ``Optional[int]``, an enum's values."""
    if annotation is inspect.Parameter.empty or annotation is None:
        return ""
    if isinstance(annotation, str):
        text = annotation
    else:
        origin = typing.get_origin(annotation)
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if origin is Literal:
            return "|".join(str(a) for a in typing.get_args(annotation))
        if origin in (typing.Union, types.UnionType):
            optional = len(args) < len(typing.get_args(annotation))
            if len(args) == 1:
                return _type_text(args[0]) + ("?" if optional else "")
            return "|".join(_type_text(a) for a in args) + ("|None" if optional else "")
        if inspect.isclass(annotation) and issubclass(annotation, enum.Enum):
            return "|".join(str(m.value) for m in annotation)
        if inspect.isclass(annotation) and origin is None:
            return annotation.__name__
        text = repr(annotation)
    text = re.sub(r"^Dict\[.*\](\??)$", r"dict\1", text)
    text = re.sub(r"ForwardRef\('([^']*)'\)", r"\1", text)
    text = re.sub(r"\b(?:[a-z_][\w]*\.)+(?=[A-Za-z_])", "", text)  # module paths
    text = re.sub(r"Optional\[(.*)\]$", r"\1?", text)
    union = re.fullmatch(r"Union\[(.*)\]", text)
    if union:  # a string annotation (`from __future__ import annotations`): `str|KeyFn?`
        parts = [p.strip() for p in re.split(r",(?![^\[]*\])", union.group(1))]
        named = [p for p in parts if p != "None"]
        text = "|".join(named) + ("?" if len(named) < len(parts) else "")
    text = re.sub(r"\bCallable\[.*\]", "Callable", text)
    return text if len(text) <= 40 else text[:37] + "..."


def _default_text(value: Any) -> str:
    if isinstance(value, enum.Enum):
        return str(value.value)
    text = repr(value)
    if re.fullmatch(r"<.* at 0x[0-9A-Fa-f]+>", text):  # a sentinel: its line says what it means
        return ""
    return text if len(text) <= 30 else text[:27] + "..."


def _signature(obj: Any) -> Optional[inspect.Signature]:
    try:
        sig = inspect.signature(obj)
    except (TypeError, ValueError):
        return None
    return _through_kwargs(obj, sig) if inspect.isclass(obj) else sig


def _handed_to(cls: Any) -> List[Any]:
    """The bases *cls* hands its ``**kwargs`` to (``JobOp`` -> ``Job``), nearest first; an
    op's base (``BaseOp``: options every block takes) is not followed."""
    from operonx.core.ops.base import BaseOp

    return [
        base
        for base in cls.__mro__[1:]
        if base is not object and "__init__" in vars(base) and not issubclass(base, BaseOp)
    ]


def _through_kwargs(cls: Any, sig: inspect.Signature) -> inspect.Signature:
    """*sig* with ``**kwargs`` a base takes replaced by that base's named parameters, so
    ``operonx know JobOp`` shows ``graph=``, ``items=``... and not ``**kwargs``."""
    params = list(sig.parameters.values())
    for base in _handed_to(cls):
        rest = [p for p in params if p.kind is not p.VAR_KEYWORD]
        if len(rest) == len(params):
            break
        named = {p.name for p in rest}
        try:
            more = list(inspect.signature(base).parameters.values())
        except (TypeError, ValueError):
            break
        kinds = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        added = [
            p.replace(kind=inspect.Parameter.KEYWORD_ONLY)
            for p in more
            if p.kind in kinds and p.name not in named
        ]
        params = rest + added + [p for p in more if p.kind is p.VAR_KEYWORD]
    try:
        return sig.replace(parameters=params)
    except ValueError:  # pragma: no cover — an order Python refuses: as it was
        return sig


def _params(obj: Any) -> List[Tuple[str, str, str, str]]:
    """``(name, type, default, line)`` for each parameter a caller gives *obj*."""
    sig = _signature(obj)
    if sig is None:
        return []
    doc = _own_doc(obj)
    owners = [obj] + (_handed_to(obj) if inspect.isclass(obj) else [])
    for owner in owners:
        if owner is not obj:
            doc += "\n" + _own_doc(owner)
        if inspect.isclass(owner) and "__init__" in vars(owner):
            doc += "\n" + (inspect.getdoc(vars(owner)["__init__"]) or "")
    lines = _param_lines(doc)
    out = []
    for p in sig.parameters.values():
        if p.name in ("self", "cls") or p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        default = "" if p.default is p.empty else _default_text(p.default)
        out.append((p.name, _type_text(p.annotation), default, _sentence(lines.get(p.name, ""))))
    return out


def _call_text(short: str, sig: inspect.Signature) -> str:
    """``Name(a, b=1, *, c=False)``: the names and defaults a caller writes; the types are
    on the parameter lines."""
    parts: List[str] = []
    star = False
    for p in sig.parameters.values():
        if p.name in ("self", "cls"):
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
        default = "" if p.default is p.empty else _default_text(p.default)
        parts.append(f"{p.name}={default}" if default else p.name)
    text = f"{short}({', '.join(parts)})"
    if len(text) <= 120:
        return text
    return text[: text.rfind(", ", 0, 116)] + ", ...)"  # every one is on its line below


def _what(obj: Any) -> str:
    if inspect.isclass(obj):
        return "class"
    if inspect.isroutine(obj):
        return "function"
    if isinstance(obj, property):
        return "property"
    return f"value ({type(obj).__name__})"


def _members(obj: Any) -> List[str]:
    """``name: first line`` for each public method of a class, its own (not inherited)."""
    if not inspect.isclass(obj):
        return []
    out = []
    for name, member in vars(obj).items():
        if name.startswith("_"):
            continue
        if isinstance(member, (staticmethod, classmethod)):
            member = member.__func__
        if not (inspect.isroutine(member) or isinstance(member, property)):
            continue
        out.append(f"`.{name}`: {_sentence(doc_line(name, member), 70) or '-'}")
    return out


def _param_text(params: List[Tuple[str, str, str, str]], width: int) -> List[str]:
    out = []
    for name, kind, default, line in params:
        head = name + (f": {kind}" if kind else "") + (f" = {default}" if default else "")
        text = _sentence(line, width) if (line and width) else ""
        out.append(f"- {head}" + (f" -- {text}" if text else ""))
    return out


#: The widths a parameter's line is tried at, until the answer fits.
_WIDTHS = (100, 80, 65, 50, 40, 30, 22, 0)


def _share(budget: int, wants: List[int]) -> List[int]:
    """Characters for each line's text: what it wants when it is short, an equal share of
    what is left when it is long (water-filling), *budget* in all."""
    out = [0] * len(wants)
    left = sorted(range(len(wants)), key=lambda i: wants[i])
    while left and budget > 0:
        share = budget // len(left)
        i = left[0]
        if wants[i] <= share:
            out[i] = wants[i]
            budget -= wants[i]
            left.pop(0)
        else:
            for j in left:
                out[j] = share
            break
    return out


def _fit(builds: Any) -> str:
    """The first of *builds* (each ``() -> (head, sections, tail)``, fullest first) whose
    text is under :data:`LIMIT`; else the last, with its last section's lines dropped."""

    def join(head: List[str], sections: List[List[str]], tail: List[str]) -> str:
        lines = head + [line for sec in sections for line in sec] + tail
        return _ascii("\n".join(lines).rstrip() + "\n")

    for build in builds:
        head, sections, tail = build()
        text = join(head, sections, tail)
        if _tokens(text) <= LIMIT:
            return text
    more = "- (more: ask for one by name)"
    while sections:
        last = sections[-1]
        if len(last) <= 3:  # its title and one line: the section goes
            sections.pop()
        else:
            last[-2:] = [more]
        text = join(head, sections, tail)
        if _tokens(text) <= LIMIT:
            return text
    return text[: LIMIT * 4 - 4].rstrip() + "...\n"


def reference(name: str, obj: Any, module: str, taught_in: Optional[str] = None) -> str:
    """The generated answer for one public name: what it is, where it is imported from, its
    first docstring line, its signature, a line per parameter and per public member."""
    short = name.rpartition(".")[2]
    where = f"from {module} import {name}" if "." not in name else f"{module}.{name}"
    head = [f"# {name} -- {_what(obj)}; `{where}`"]
    line = doc_line(name, obj, module if "." not in name else None)
    if line:
        head.append(_sentence(line, 300))
    if taught_in:
        head.append(f"How it is used: `operonx know {taught_in}`.")
    sig = _signature(obj) if (inspect.isclass(obj) or inspect.isroutine(obj)) else None
    if sig is not None:
        head += ["", f"    {_call_text(short, sig)}"]
    params = _params(obj) if sig is not None else []
    members = _members(obj)

    def build(width: int, full: bool) -> Any:
        def made() -> Tuple[List[str], List[List[str]], List[str]]:
            sections = []
            if params:
                sections.append(["", "Parameters:"] + _param_text(params, width))
            if members and full:
                sections.append(["", "Members:"] + [f"- {m}" for m in members])
            elif members:
                names = ", ".join(m.split(":")[0] for m in members)
                sections.append(["", f"Members (`operonx know {name}.<member>`): {names}"])
            return head, sections, []

        return made

    tries = [build(100, True), build(70, True)] + [build(w, False) for w in _WIDTHS]
    return _fit(tries)


def lacking(card_text: str, obj: Any, skip: Tuple[str, ...] = ()) -> List[str]:
    """Parameter lines of *obj* whose names the card never mentions (nor *skip* names)."""
    params = _params(obj) if (inspect.isclass(obj) or inspect.isroutine(obj)) else []
    missing = [
        p
        for p in params
        if p[0] not in skip and not re.search(rf"\b{re.escape(p[0])}\b", card_text)
    ]
    return _param_text(missing, 90)


def undocumented() -> List[str]:
    """The public names whose own docstring (or ``#:`` comment) has no first line."""
    every = public_names()
    return [
        n for n, m in every.items() if not doc_line(n, getattr(importlib.import_module(m), n), m)
    ]


# -- resources --------------------------------------------------------------------------


def _config_class(category: str, api_type: Optional[str]) -> Tuple[Any, str]:
    from operonx.core.registry import REGISTRY
    from operonx.core.registry.resource_hub import _load_builtin_categories

    _load_builtin_categories()
    cls = REGISTRY.get_class(category)
    if cls is None:
        from operonx.core.kinds import KINDS

        if any(k.resource_category == category for k in KINDS):  # a kind's, not installed
            raise KeyError(
                f"resource {category!r} comes with the providers extra, not installed: "
                '`uv add "operonx[providers]"` (pip: `pip install "operonx[providers]"`)'
            )
        known = ", ".join(sorted(REGISTRY.categories()))
        raise KeyError(f"no resource category {category!r}; there are: {known}")
    note = ""
    if api_type is not None:
        field = cls.model_fields.get("api_type")
        kinds = field.annotation if field is not None else None
        if inspect.isclass(kinds) and issubclass(kinds, enum.Enum):
            values = [str(m.value) for m in kinds]
            if api_type not in values:
                raise KeyError(
                    f"{category}: no api_type {api_type!r}; there are: {', '.join(values)}"
                )
        if hasattr(cls, "create_config"):
            cls = _dispatched(cls, api_type)
        note = api_type
    return cls, note


def _dispatched(cls: Any, api_type: str) -> Any:
    """The subclass ``cls.create_config`` builds for *api_type*: the config it returns, or the
    model a validation error names (a minimal config lacks its required fields)."""
    try:
        return type(cls.create_config({"api_type": api_type}))
    except Exception as e:  # noqa: BLE001 — a validation error names the class
        title = getattr(e, "title", None)
        stack = list(cls.__subclasses__())
        while stack:
            sub = stack.pop()
            if sub.__name__ == title:
                return sub
            stack += sub.__subclasses__()
    return cls


def _field_lines(cls: Any) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for klass in cls.__mro__:
        if klass is object:
            continue
        for key, line in _param_lines(inspect.getdoc(klass) or "").items():
            out.setdefault(key, line)
    for key, field in cls.model_fields.items():
        if field.description and not out.get(key):
            out[key] = field.description
    return out


#: Keys every resource takes, read by the hub rather than its config class.
HUB_KEYS = "rate_limit (calls per window), beside (a resource whose folder holds its files)"


def _only_other(line: str, api_type: Optional[str]) -> bool:
    """A field whose line starts ``X only`` for another api_type than the one asked."""
    if api_type is None:
        return False
    match = re.match(r"(\w+) only\b", line)
    return bool(match) and match.group(1).lower() != api_type.lower()


def resource_fields(
    category: str, api_type: Optional[str] = None
) -> List[Tuple[str, str, str, str]]:
    """``(field, type, default, line)`` for every field of the category's config."""
    from pydantic_core import PydanticUndefined

    cls, _ = _config_class(category, api_type)
    lines = _field_lines(cls)
    out = []
    for key, field in cls.model_fields.items():
        if key == "extra_fields":
            continue
        line = lines.get(key, "")
        if _only_other(line, api_type):
            continue
        if field.default is not PydanticUndefined:
            default = _default_text(field.default)
        elif field.default_factory is not None:
            default = "(made)"
        else:
            default = "required"
        kind = _type_text(field.annotation)
        if key == "api_type" and api_type:
            kind, default = "", api_type  # the one asked for
        out.append((key, kind, default, line))
    return out


def resource(spec: str) -> str:
    """The fields of ``<category>[:<api_type>]`` as resources.yaml takes them."""
    category, _, api_type = spec.strip().partition(":")
    cls, note = _config_class(category, api_type or None)
    fields = resource_fields(category, api_type or None)
    title = f"{category}:{api_type}" if api_type else category
    head = [
        f"# resource {title} -- `{category}:<name>:` in resources.yaml ({cls.__name__})",
        "Values may be `${VAR}` or `${VAR:default}`; a number from `${VAR}` is read as one.",
        "",
    ]
    tail = ["", f"Every resource also takes: {HUB_KEYS}."]

    bases = [f"- {key}: {kind or '-'} = {default}" for key, kind, default, _ in fields]
    texts = [_sentence(line, 100) for *_, line in fields]

    def build(budget: int) -> Any:
        def made() -> Tuple[List[str], List[List[str]], List[str]]:
            widths = _share(budget, [len(t) for t in texts])
            rows = ["Fields:"]
            for base, text, width in zip(bases, texts, widths):
                cut = _sentence(text, width) if width >= 12 else ""
                rows.append(base + (f" -- {cut}" if cut else ""))
            return head, [rows], tail

        return made

    fixed = sum(len(b) + 5 for b in bases) + sum(len(x) + 1 for x in head + tail) + 8
    room = LIMIT * 4 - fixed
    return _fit([build(room - step * 40) for step in range(6)] + [build(0)])
