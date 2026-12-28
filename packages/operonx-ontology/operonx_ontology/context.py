"""``context(question)``: the slice of the ontology a question needs, as text.

Each object type is one block — its key, properties (type, enum values,
description) and the steps out of it — so a model can write paths. The
whole ontology is given when it fits the budget; otherwise object types are
ranked by how many of the question's words they name (their names,
aliases, descriptions, properties, enum values) and the best ones are
written out, their neighbours next, the rest as one line each while room
remains. Tokens are estimated at 3.5 characters each.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Dict, FrozenSet, List, Set

from operonx_ontology.model import Hop, ObjectType, Property, Spec

__all__ = ["block", "outline", "render", "score", "zone_line"]

CHARS_PER_TOKEN = 3.5
_WORD = re.compile(r"[a-z0-9]+")
_CAMEL = re.compile(r"([a-z])([A-Z])")


@lru_cache(maxsize=65536)  # names and descriptions repeat across types
def _words(text: str) -> FrozenSet[str]:
    text = _CAMEL.sub(r"\1 \2", text).replace("_", " ").lower()
    out = set()
    for w in _WORD.findall(text):
        out.add(w)
        if len(w) > 3 and w.endswith("s"):
            out.add(w[:-1])
    return frozenset(out)


_STOP = {"the", "a", "of", "and", "or", "in", "is", "are", "for", "what", "how"}


def _index(spec: Spec) -> Dict[str, Dict[str, float]]:
    """Word → {object type: weight}: what each word of a question is worth to
    each type (its name and aliases 3, a property's name or alias 1.5, an enum
    value 2, descriptions 1 and 0.5). Built once per spec."""
    memo = spec._memo
    if "index" in memo:
        return memo["index"]
    idx: Dict[str, Dict[str, float]] = {}

    def add(name: str, weight: float, text: str) -> None:
        for w in _words(text):
            per = idx.setdefault(w, {})
            per[name] = per.get(name, 0.0) + weight

    for name, obj in spec.objects.items():
        add(name, 3.0, " ".join([name, *obj.aliases]))
        add(name, 1.0, obj.description)
        for pname, prop in obj.properties.items():
            add(name, 1.5, " ".join([pname, *prop.aliases]))
            add(name, 0.5, prop.description)
            add(name, 2.0, " ".join(map(str, prop.enum or ())))
    memo["index"] = idx
    return idx


def score(spec: Spec, question: str) -> Dict[str, float]:
    out = dict.fromkeys(spec.objects, 0.0)
    idx = _index(spec)
    for w in _words(question) - _STOP:
        for name, weight in idx.get(w, {}).items():
            out[name] += weight
    return out


def block(spec: Spec, name: str) -> str:
    memo = spec._memo.setdefault("block", {})
    if name not in memo:
        memo[name] = _block(spec, name)
    return memo[name]


def _block(spec: Spec, name: str) -> str:
    obj: ObjectType = spec.objects[name]
    head = name + (f": {obj.description}" if obj.description else "")
    if obj.aliases:
        head += f" (also: {', '.join(obj.aliases)})"
    lines = [head, f"  key {obj.key if not obj.composite else '(' + ', '.join(obj.key) + ')'}"]
    for pname, p in obj.properties.items():
        lines.append(f"  {pname}: {_typed(p)}" + (f" — {p.description}" if p.description else ""))
    for step, hop in _steps(spec, name).items():
        link = spec.links[hop.link]
        many = "many" if hop.many else "one"
        desc = f" — {link.description}" if link.description and hop.forward else ""
        lines.append(f"  .{step} → {hop.target} ({many}){desc}")
    for aname in spec.actions_on(name):
        action = spec.actions[aname]
        args = ", ".join(f"{k}{'?' * v.optional}: {_typed(v)}" for k, v in action.params.items())
        line = f"  action {aname}({args})"
        line += f" — {action.description}" if action.description else ""
        if action.rules:
            line += "; allowed only when " + "; ".join(r.message or r.rule for r in action.rules)
        if action.approval == "always":
            line += "; a person approves it first"
        lines.append(line)
    return "\n".join(lines)


def _typed(p: Property) -> str:
    """``str``, or ``str [open|closed]`` for an enum."""
    return p.type + (f" [{'|'.join(map(str, p.enum))}]" if p.enum else "")


def _steps(spec: Spec, name: str) -> Dict[str, Hop]:
    """The steps a model is shown: in a zone view, none into another zone."""
    hops = spec.hops_from(name)
    away = spec.outside
    return {k: h for k, h in hops.items() if h.target not in away} if away else hops


def outline(spec: Spec, name: str) -> str:
    memo = spec._memo.setdefault("outline", {})
    if name not in memo:
        memo[name] = _outline(spec, name)
    return memo[name]


def _outline(spec: Spec, name: str) -> str:
    obj = spec.objects[name]
    steps = ", ".join(_steps(spec, name))
    return f"{name}: {obj.description or ', '.join(list(obj.properties)[:6])}" + (
        f" (steps: {steps})" if steps else ""
    )


def _tokens(text: str) -> int:
    return _tokens_of(len(text))


def _tokens_of(chars: int) -> int:
    return int(chars / CHARS_PER_TOKEN) + 1


def zone_line(spec: Spec, path: str) -> str:
    """``retail.lending (47 types): Lending in retail.``"""
    about = spec.zones[path].description
    return f"{path} ({len(spec.in_zone(path))} types)" + (f": {about}" if about else "")


def render(spec: Spec, question: str = "", budget: int = 1500) -> str:
    head = f"Ontology {spec.name}" + (f": {spec.description}" if spec.description else "")
    head += (
        "\nEach object type lists its properties and its steps (.step → Type). A path follows "
        "steps with dots and may end on a property, from the object a query starts at."
    )
    # A zone view's types of other zones are not shown (queries may still step into them).
    away = set(spec.outside)
    scores = score(spec, question)
    ranked = sorted((n for n in spec.objects if n not in away), key=lambda n: -scores[n])
    # The whole ontology when it fits; stop adding up as soon as it cannot.
    size = len(head)
    for n in ranked:
        size += 2 + len(block(spec, n))
        if _tokens_of(size) > budget:
            break
    else:
        return "\n\n".join([head, *(block(spec, n) for n in ranked)])
    order: List[str] = []
    seen: Set[str] = set()
    for n in ranked:
        if scores[n] <= 0 and order:
            break
        for m in (n, *(h.target for h in _steps(spec, n).values() if scores[n] > 0)):
            if m not in seen and m not in away:
                seen.add(m)
                order.append(m)
    # Best first: a full block while it fits, else the one-line outline, so the
    # objects the question names are never dropped for smaller ones it does not.
    order += [n for n in ranked if n not in seen]
    # With zones the tail lists the top ones, so the model can describe its way in.
    tops = [p for p, z in spec.zones.items() if z.parent not in spec.zones]
    tail = "\n".join(
        ["Zones (describe one to see what is in it):"] + ["  " + zone_line(spec, p) for p in tops]
    )
    blocks: List[str] = []
    lines: List[str] = []
    # the "Other object types" heading, and the zones or a "… more" line
    used = _tokens(head) + 16 + (_tokens(tail) + 1 if tops else 0)
    for i, n in enumerate(order):
        b = block(spec, n) if not lines else ""
        line = "  " + outline(spec, n)
        if b and used + _tokens(b) + 1 <= budget:
            blocks.append(b)
            used += _tokens(b) + 1  # and the blank line before it
        elif used + _tokens(line) + 1 <= budget:
            lines.append(line)
            used += _tokens(line) + 1
        else:
            if not tops:
                lines.append(f"  … and {len(order) - i} more")
            break
    parts = [head, *blocks]
    if lines:
        parts.append(
            "\n".join(["Other object types (describe them to see their properties):", *lines])
        )
    return "\n\n".join(parts + [tail] * bool(tops))
