"""The scale bench (docs/ONTOLOGY_ZONES_PLAN.md, phase Z-A). No model call.

A generated bank of N object types in zones three deep (division → department →
group), most links inside a group and some across, optionally with the ACME
ontology (examples/acme.yaml) as zone ``insurance``. It is written as one flat
file (what 0.2.0 reads) or as a directory in the zones format (§1 of the plan),
and measured::

    env -u VIRTUAL_ENV uv run python benchmarks/scale.py 30 300 1000
    env -u VIRTUAL_ENV uv run python benchmarks/scale.py 1000 --write DIR   # also the directory

``benchmarks/run.py acme --arms C --inside 1000`` asks the ACME questions with
the ACME types inside a bank of 1,000.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import yaml

HERE = Path(__file__).resolve().parent
ACME = HERE.parent / "examples" / "acme.yaml"

DIVISIONS = {
    "retail": ("Products and services for individuals.", "Retail Banking",
               ["lending", "cards", "deposits", "payments", "wealth"]),
    "corporate": ("Products and services for companies.", "Corporate Banking",
                  ["lending", "trade_finance", "cash_management", "markets"]),
    "treasury": ("The bank's own money: liquidity, funding and investments.", "Treasury",
                 ["liquidity", "funding", "fx", "investments"]),
    "risk": ("Measuring and limiting what the bank can lose.", "Risk Office",
             ["credit", "market", "operational", "compliance"]),
    "operations": ("Branches, contact centre and the back office.", "Operations",
                   ["branches", "contact_center", "back_office", "it"]),
    "shared": ("Types every division uses.", "Data Office",
               ["party", "product", "document", "reference"]),
}  # fmt: skip
# Group nouns. A few (claim, agent, premium, policy) are insurance words on purpose:
# a real bank sells insurance too, and they are what makes ACME's questions hard to place.
NOUNS = [
    "loan", "card", "deposit", "account", "limit", "fee", "trade", "order", "position", "rating",
    "case", "alert", "ticket", "batch", "payment", "collateral", "quote", "mandate", "guarantee",
    "statement", "transfer", "cheque", "standing_order", "dispute", "chargeback", "rate", "bond",
    "swap", "exposure", "provision", "incident", "control", "audit", "complaint", "campaign",
    "agent", "claim", "premium", "policy", "contract", "invoice", "settlement", "branch", "device",
]  # fmt: skip
TAILS = [
    "Application", "Schedule", "Event", "Status", "History", "Rule", "Report", "Document",
    "Limit", "Fee", "Approval", "Note", "Snapshot", "Adjustment", "Request", "Reason",
]  # fmt: skip
EXTRA = {
    "currency": "str", "channel": "str", "rate": "decimal", "due_date": "date",
    "closed_at": "date", "count": "int", "reference": "str", "score": "decimal",
}  # fmt: skip


def _camel(s: str) -> str:
    return "".join(w.title() for w in s.split("_"))


def _snake(s: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", s).lower()


def bank(n: int, acme: bool = False, seed: int = 7) -> List[Dict[str, Any]]:
    """The zones of a bank of ``n`` object types, ACME's six included when ``acme``.

    Each zone is ``{path, description, owner, objects, links}``; only groups
    (and ``insurance``) hold types, and a link sits in the zone of its ``from`` type.
    """
    rnd = random.Random(seed)
    acme_spec = yaml.safe_load(ACME.read_text()) if acme else None
    taken = set(acme_spec["objects"]) if acme else set()
    links_taken = set(acme_spec["links"]) if acme else set()
    want = n - len(taken)
    groups = max(1, math.ceil(want / 9))
    zones: List[Dict[str, Any]] = []
    leaves: List[Dict[str, Any]] = []
    depts = [(d, dep) for d in DIVISIONS for dep in DIVISIONS[d][2]]
    for d, (desc, owner, _) in DIVISIONS.items():
        zones.append({"path": d, "description": desc, "owner": owner})
    # Groups go round the departments so every department gets its share.
    used: Dict[str, set] = {}
    per_dept: Dict[str, List[str]] = {}
    for i in range(groups):
        d, dep = depts[i % len(depts)]
        free = [w for w in NOUNS if w not in used.setdefault(d, set())]
        if d == "shared":  # shared names carry no division, so they can meet ACME's
            free = [w for w in free if _camel(w) not in taken]
        if not free:
            raise ValueError(f"too many groups for division {d}: raise NOUNS")
        noun = rnd.choice(free)
        used[d].add(noun)
        per_dept.setdefault(f"{d}.{dep}", []).append(noun)
    for path, nouns in per_dept.items():
        d, dep = path.split(".")
        zones.append({"path": path, "description": f"{dep.replace('_', ' ').title()} in {d}."})
        for noun in nouns:
            z = {
                "path": f"{path}.{noun}",
                "objects": {},
                "links": {},
                "description": f"A {noun.replace('_', ' ')} and the records around it.",
            }
            zones.append(z)
            leaves.append(z)
    # Types: split ``want`` over the groups, 4 to 14 each, at least one per group.
    sizes = [1] * groups
    for _ in range(want - groups):
        sizes[rnd.randrange(groups)] += 1
    for z, size in zip(leaves, sizes):
        d, dep, noun = z["path"].split(".")
        head = ("" if d == "shared" else _camel(d)) + _camel(noun)
        names = [head] + [head + t for t in rnd.sample(TAILS, min(size - 1, len(TAILS)))]
        k = 2
        while len(names) < size:  # more types than tails: number them
            names.append(f"{head}{rnd.choice(TAILS)}{k}")
            k += 1
        for name in names:
            if name in taken:
                raise ValueError(f"generated a taken name: {name}")
            taken.add(name)
            what = _snake(name).replace("_", " ")
            props: Dict[str, Any] = {
                f"{_snake(name)}_id": "int",
                "name": "str",
                "status": {"enum": ["open", "closed", "held"]},
                "amount": "decimal",
                "created_at": "date",
            }
            props.update(dict(rnd.sample(sorted(EXTRA.items()), rnd.randrange(4))))
            z["objects"][name] = {
                "description": f"A {what} record of {dep.replace('_', ' ')} in {d}.",
                "key": f"{_snake(name)}_id",
                "properties": props,
                "bind": {"table": _snake(name)},
            }
    every = [(name, z) for z in leaves for name in z["objects"]]
    if acme:
        every += [(name, None) for name in acme_spec["objects"]]

    def link(z: Dict[str, Any], src: str, dst: str) -> None:
        fk = f"{_snake(dst)}_id"
        name = f"{_snake(src)}_{_snake(dst)}"
        if name in links_taken or fk in z["objects"][src]["properties"]:
            return
        links_taken.add(name)
        z["objects"][src]["properties"][fk] = "int"
        z["links"][name] = {"from": src, "to": dst, "via": fk, "inverse": f"{_snake(src)}s"}

    for z in leaves:  # inside a group: every type points at the group's head
        names = list(z["objects"])
        for src in names[1:]:
            link(z, src, names[0])
    for _ in range(len(every) // 2):  # across: half as many links again, a third to shared
        src, z = rnd.choice([e for e in every if e[1] is not None])
        pool = [e for e in every if e[1] is not None and e[1]["path"].startswith("shared.")]
        dst = rnd.choice(pool if rnd.random() < 0.33 and pool else every)[0]
        if dst != src:
            link(z, src, dst)
    if acme:
        zones.append(
            {
                "path": "insurance",
                "description": acme_spec["description"],
                "owner": "Bancassurance",
                "objects": acme_spec["objects"],
                "links": acme_spec["links"],
                "actions": acme_spec.get("actions", {}),
            }
        )
    return zones


def flat(zones: List[Dict[str, Any]], name: str = "bank") -> str:
    """The bank as one ontology file, the format 0.2.0 reads."""
    doc: Dict[str, Any] = {
        "ontology": name,
        "description": "A generated bank, in zones.",
        "objects": {},
        "links": {},
        "actions": {},
    }
    for z in zones:
        for part in ("objects", "links", "actions"):
            doc[part].update(z.get(part) or {})
    if not doc["actions"]:
        del doc["actions"]
    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120)


def write_dir(zones: List[Dict[str, Any]], root: Path, name: str = "bank") -> None:
    """The bank as a directory in the zones format (plan §1): a folder per zone."""
    root.mkdir(parents=True, exist_ok=True)
    head = {"ontology": name, "description": "A generated bank, in zones."}
    (root / "ontology.yaml").write_text(yaml.safe_dump(head, sort_keys=False))
    for z in zones:
        folder = root.joinpath(*z["path"].split("."))
        folder.mkdir(parents=True, exist_ok=True)
        meta = {k: z[k] for k in ("description", "owner") if z.get(k)}
        (folder / "zone.yaml").write_text(yaml.safe_dump(meta, sort_keys=False))
        body = {k: z[k] for k in ("objects", "links", "actions") if z.get(k)}
        if body:
            (folder / "types.yaml").write_text(
                yaml.safe_dump(body, sort_keys=False, allow_unicode=True, width=120)
            )


QUESTIONS = [
    "How many open retail loans have a fee above 100?",
    "Which corporate trade orders were held last month?",
    "total amount of treasury positions by status",
]


def measure(n: int) -> Dict[str, Any]:
    """The plan's §0 table for a bank of ``n`` types (ACME inside)."""
    import operonx_ontology as onto
    from operonx_ontology.context import render

    text = flat(bank(n, acme=True))
    t = time.perf_counter()
    o = onto.load(text)
    load_s = time.perf_counter() - t
    t = time.perf_counter()
    for q in QUESTIONS:
        ctx = render(o.spec, q, 1500)
    ctx_ms = (time.perf_counter() - t) / len(QUESTIONS) * 1e3
    tools = o.tools()
    describe = next(x for x in tools if x.name == "describe")
    t = time.perf_counter()
    listing = describe.fn()
    describe_ms = (time.perf_counter() - t) * 1e3
    return {
        "types": len(o.spec.objects),
        "links": len(o.spec.links),
        "load_s": round(load_s, 2),
        "context_ms": round(ctx_ms, 1),
        "context_full_blocks": sum(1 for b in ctx.split("\n\n")[1:] if not b.startswith("Other")),
        "tool_schema_tokens": int(sum(len(json.dumps(x.schema)) for x in tools) / 3.5),
        "describe_all_tokens": int(len(listing) / 3.5),
        "describe_all_ms": round(describe_ms, 1),
        "file_lines": text.count("\n"),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("sizes", nargs="+", type=int)
    ap.add_argument("--write", help="also write the bank of the last size as a directory here")
    a = ap.parse_args()
    rows = [measure(n) for n in a.sizes]
    keys = list(rows[0])
    sys.stdout.write("| " + " | ".join(keys) + " |\n|" + "---|" * len(keys) + "\n")
    for r in rows:
        sys.stdout.write("| " + " | ".join(str(r[k]) for k in keys) + " |\n")
    if a.write:
        write_dir(bank(a.sizes[-1], acme=True), Path(a.write))


if __name__ == "__main__":
    main()
