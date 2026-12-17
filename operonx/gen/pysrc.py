"""Python source as ``ruff format`` leaves it, written directly (no formatter is run).

A call fits on one line, or takes one argument per line with a trailing comma (ruff's
"magic trailing comma" keeps that form), so the output is stable under ``ruff format``
whichever version a project runs. Strings are double-quoted.
"""

from __future__ import annotations

import json
from typing import Any, List, Sequence

__all__ = ["WIDTH", "V", "call", "docstring", "from_import", "import_block", "lit", "pyval"]

WIDTH = 88  # ruff's default line length: a generated project has no config of its own


def lit(value: Any) -> str:
    """*value* as a Python literal, strings double-quoted."""
    if value is None or isinstance(value, bool):
        return repr(value)
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        if '"' in value and "'" not in value:
            return repr(value)  # ruff keeps the quote that needs fewer escapes
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (set, frozenset)):
        return "{" + ", ".join(lit(v) for v in sorted(value)) + "}" if value else "set()"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(lit(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{lit(k)}: {lit(v)}" for k, v in value.items()) + "}"
    return repr(value)


class V(str):
    """An argument ``prefix`` + a literal: :func:`call` splits the literal as ruff does when
    its line is too long."""

    def __new__(cls, prefix: str, value: Any) -> "V":
        self = super().__new__(cls, prefix + lit(value))
        self.prefix, self.value = prefix, value
        return self


def pyval(value: Any, indent: int, prefix: str = "", suffix: str = "") -> List[str]:
    """``prefix`` + *value* + ``suffix`` as ruff formats it: one line when it fits; else a
    dict or list one item per line with a trailing comma, a lone item with none."""
    pad = " " * indent
    one = f"{pad}{prefix}{lit(value)}{suffix}"
    if len(one) <= WIDTH:
        return [one]
    if isinstance(value, dict) and value:
        items, o, c = [(f"{lit(k)}: ", v) for k, v in value.items()], "{", "}"
    elif isinstance(value, list) and value:
        items, o, c = [("", v) for v in value], "[", "]"
    else:
        return [one]
    if len(items) == 1:
        body = pyval(items[0][1], indent + 4, items[0][0])
    else:
        body = [line for p, v in items for line in pyval(v, indent + 4, p, ",")]
    return [f"{pad}{prefix}{o}", *body, f"{pad}{c}{suffix}"]


def _arg(a: str, indent: int, suffix: str) -> List[str]:
    if isinstance(a, V):
        return pyval(a.value, indent, a.prefix, suffix)
    return [" " * indent + a + suffix]


def call(head: str, args: Sequence[str], indent: int = 4, tail: str = "") -> List[str]:
    """``head(a, b)`` on one line when it fits, else one argument per line."""
    pad = " " * indent
    one = f"{pad}{head}({', '.join(args)}){tail}"
    if len(one) <= WIDTH or not args:
        return [one]
    if len(args) == 1 and len(" " * (indent + 4) + args[0]) > WIDTH:  # one long argument: no comma
        return [f"{pad}{head}(", *_arg(args[0], indent + 4, ""), f"{pad}){tail}"]
    return [
        f"{pad}{head}(",
        *(line for a in args for line in _arg(a, indent + 4, ",")),
        f"{pad}){tail}",
    ]


def docstring(text: str, indent: int = 4) -> List[str]:
    """A one-line docstring, or the text wrapped in a block when it is long."""
    import textwrap

    pad = " " * indent
    text = " ".join(text.split()).replace('"""', "'''").rstrip("\\")
    if text.endswith('"'):
        text += " "
    one = f'{pad}"""{text}"""'
    if len(one) <= WIDTH:
        return [one]
    body = textwrap.wrap(text, WIDTH - indent)
    return [f'{pad}"""{body[0]}', *(f"{pad}{line}" for line in body[1:]), f'{pad}"""']


def _name_key(name: str) -> tuple:
    """ruff's isort ``order-by-type``: CONSTANTS, then Classes, then the rest."""
    if name.isupper() and len(name) > 1:
        group = 0
    elif name[:1].isupper():
        group = 1
    else:
        group = 2
    return (group, name)


def from_import(module: str, names: Sequence[str]) -> List[str]:
    """``from module import a, B`` sorted as ruff's isort sorts it, split when long."""
    names = sorted(set(names), key=_name_key)
    one = f"from {module} import {', '.join(names)}"
    if len(one) <= WIDTH:
        return [one]
    return [f"from {module} import (", *(f"    {n}," for n in names), ")"]


def import_block(
    stdlib: Sequence[str] = (), third: Sequence[tuple] = (), first: Sequence[tuple] = ()
) -> List[str]:
    """Sections as ruff's isort writes them: standard library, third party, the project's.
    *stdlib* holds module names (``import x``) or ``(module, [names])``; the others hold
    ``(module, [names])`` (an empty list: ``import module``)."""
    out: List[str] = []
    for section in (stdlib, third, first):
        if not section:
            continue
        plain = sorted(
            {s if isinstance(s, str) else s[0] for s in section if isinstance(s, str) or not s[1]},
            key=str.lower,
        )
        froms: dict = {}
        for s in section:
            if not isinstance(s, str) and s[1]:
                froms.setdefault(s[0], []).extend(s[1])
        if out:
            out.append("")
        out += [f"import {m}" for m in plain]
        for m in sorted(froms, key=str.lower):
            out += from_import(m, froms[m])
    return out
