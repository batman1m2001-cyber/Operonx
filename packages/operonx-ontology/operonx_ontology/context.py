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
from typing import Dict, List, Set

from operonx_ontology.model import ObjectType, Spec

__all__ = ["block", "outline", "render", "score"]

CHARS_PER_TOKEN = 3.5
_WORD = re.compile(r"[a-z0-9]+")


def _words(text: str) -> Set[str]:
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text).replace("_", " ").lower()
    out = set()
    for w in _WORD.findall(text):
        out.add(w)
        if len(w) > 3 and w.endswith("s"):
            out.add(w[:-1])
    return out


def score(spec: Spec, question: str) -> Dict[str, float]:
    asked = _words(question) - {
        "the",
        "a",
        "of",
        "and",
        "or",
        "in",
        "is",
        "are",
        "for",
        "what",
        "how",
    }
    out: Dict[str, float] = {}
    for name, obj in spec.objects.items():
        s = 3.0 * len(asked & _words(" ".join([name, *obj.aliases])))
        s += 1.0 * len(asked & _words(obj.description))
        for pname, prop in obj.properties.items():
            s += 1.5 * len(asked & _words(" ".join([pname, *prop.aliases])))
            s += 0.5 * len(asked & _words(prop.description))
            s += 2.0 * len(asked & _words(" ".join(map(str, prop.enum or ()))))
        out[name] = s
    return out


def block(spec: Spec, name: str) -> str:
    obj: ObjectType = spec.objects[name]
    head = name + (f": {obj.description}" if obj.description else "")
    if obj.aliases:
        head += f" (also: {', '.join(obj.aliases)})"
    lines = [head, f"  key {obj.key}"]
    for pname, p in obj.properties.items():
        t = p.type + (f" [{'|'.join(map(str, p.enum))}]" if p.enum else "")
        lines.append(f"  {pname}: {t}" + (f" — {p.description}" if p.description else ""))
    for step, hop in spec.hops_from(name).items():
        link = spec.links[hop.link]
        many = "many" if hop.many else "one"
        desc = f" — {link.description}" if link.description and hop.forward else ""
        lines.append(f"  .{step} → {hop.target} ({many}){desc}")
    for aname, action in spec.actions.items():
        if action.on != name:
            continue
        args = ", ".join(f"{k}: {v.type}" for k, v in action.params.items())
        line = f"  action {aname}({args})"
        line += f" — {action.description}" if action.description else ""
        if action.rules:
            line += "; allowed only when " + "; ".join(r.message or r.rule for r in action.rules)
        if action.approval == "always":
            line += "; a person approves it first"
        lines.append(line)
    return "\n".join(lines)


def outline(spec: Spec, name: str) -> str:
    obj = spec.objects[name]
    steps = ", ".join(spec.hops_from(name))
    return f"{name}: {obj.description or ', '.join(list(obj.properties)[:6])}" + (
        f" (steps: {steps})" if steps else ""
    )


def _tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 1


def render(spec: Spec, question: str = "", budget: int = 1500) -> str:
    head = f"Ontology {spec.name}" + (f": {spec.description}" if spec.description else "")
    head += (
        "\nEach object type lists its properties and its steps (.step → Type). A path follows "
        "steps with dots and may end on a property, from the object a query starts at."
    )
    scores = score(spec, question)
    ranked = sorted(spec.objects, key=lambda n: -scores[n])
    text = "\n\n".join([head, *(block(spec, n) for n in ranked)])
    if _tokens(text) <= budget:
        return text
    order: List[str] = []
    for n in ranked:
        if scores[n] <= 0 and order:
            break
        if n not in order:
            order.append(n)
        for hop in spec.hops_from(n).values():
            if hop.target not in order and scores[n] > 0:
                order.append(hop.target)
    # Best first: a full block while it fits, else the one-line outline, so the
    # objects the question names are never dropped for smaller ones it does not.
    order += [n for n in ranked if n not in order]
    blocks: List[str] = []
    lines: List[str] = []
    used = _tokens(head) + 16  # the "Other object types" heading and a "… more" line
    for i, n in enumerate(order):
        b = block(spec, n)
        line = "  " + outline(spec, n)
        if not lines and used + _tokens(b) + 1 <= budget:
            blocks.append(b)
            used += _tokens(b) + 1  # and the blank line before it
        elif used + _tokens(line) + 1 <= budget:
            lines.append(line)
            used += _tokens(line) + 1
        else:
            lines.append(f"  … and {len(order) - i} more")
            break
    parts = [head, *blocks]
    if lines:
        parts.append(
            "\n".join(["Other object types (describe them to see their properties):", *lines])
        )
    return "\n\n".join(parts)
