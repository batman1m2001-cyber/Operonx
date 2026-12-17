"""Work packets and the status of the map: context served by node, never in bulk.

Each function the project writes (a transform, a check, a handler, a hook, a custom store
operation) gets a **work packet**: everything a fresh session needs to fill it and nothing
else, in under ~800 tokens. The requirement text it answers (the exact lines its ``req:``
points at), its signature with where each input comes from and who reads each output, the
dummy values of its neighbours (so it runs alone), its kind's rules in a few lines, the file
and function to edit, and the definition of done: ``operonx gen --test NAME`` and what it
prints. ``operonx gen`` writes every packet to ``.operonx/work/<name>.md``;
``operonx gen --packet NAME`` prints one.

``operonx gen --status`` lists the nodes, each ``stub`` (the stub mark is still in its body),
``filled`` (no mark; not tested since), ``failing`` or ``checked`` (its last ``--test``
passed on this very body), with what a router needs to choose a model for it: the kind, the
packet's size, the attempts so far and the last failure line. ``--json`` for a harness.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from operonx.gen import emit
from operonx.gen.outline import split_pointer, tokens
from operonx.gen.pysrc import lit
from operonx.gen.spec import Graph, Lit, Ref, Spec, Step, base, optional

__all__ = [
    "batch",
    "input_origin",
    "node_tests",
    "packet",
    "packets",
    "record_test",
    "status",
    "STATUS_FILE",
]

STATUS_FILE = ".operonx/gen/status.json"
WORK_DIR = ".operonx/work"

#: The few rules of each kind of node a session must keep (from the cards).
RULES = {
    "transform": [
        "A transform shapes data: no file, network, database, clock or random (lint B2).",
        "Return a dict literal with exactly the declared keys; a raise fails the block "
        "as `invalid` and the run records it.",
        "Pure helpers it calls may sit beside it in the same file; test them directly.",
    ],
    "handler": [
        "It runs only when the step it handles failed for good; `failed` has `type` "
        "(timeout, transport, refused, denied, limit, not_found, conflict, invalid, "
        "internal), `message`, `attempts`, `block`, `kind`.",
        "No I/O. Return the declared keys; the next step reads them with a default.",
    ],
    "check": [
        "A check only decides: no I/O (B2), it does not change data.",
        '`return Verdict(True)` goes on; `Verdict(True, result={"k": v})` goes on with '
        '`gate["k"]` (a dict literal, its keys the declared out).',
        '`Verdict(False, "why", result={...})` ends the graph; `result` is the graph\'s '
        "output then, in the same shape as its normal end.",
    ],
    "check-bool": ["A check that only answers: return True or False; no I/O (B2)."],
    "store read": [
        "`db` is the store's handle (sqlite: a connection whose rows index by position "
        "and name; postgres: psycopg). SQL only here; never open a connection.",
        "Name only the store's tables. A read changes nothing.",
    ],
    "store write": [
        "One transaction: a raise keeps nothing of it. SQL only here; never connect.",
        "`replace=True` emptied the tables already; write the new rows.",
    ],
    "hook": [
        "Plain Python around the run: read files and options, write outputs. "
        "Messages go to `LOGGER` (`from operonx.core.loggings import LOGGER`); what the "
        "requirement says the command prints goes to `sys.stdout.write(...)` (no `print`: C8).",
        "Never call a model or the store from here: that is the graph's.",
    ],
}


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _excerpt(spec: Spec, req: List[str]) -> str:
    if not req or spec.requirements is None:
        return "(no req: in gen.yaml; ask whoever wrote the spec)"
    default = spec.requirements.name
    parts = []
    for p in req:
        file, pid = split_pointer(p, default)
        ol = spec.outlines.get(file)
        if ol is None:
            continue
        try:
            text = ol.excerpt(pid)
        except KeyError:
            continue
        parts.append(f"[{file} {pid}]\n{text}")
    return "\n\n".join(parts)


def _hook_commands(spec: Spec, name: str) -> list:
    """The commands and jobs that call the hook *name*."""
    out: list = []
    for c in spec.commands.values():
        for r in [c.run, *c.modes.values()]:
            if name in (r.do, r.inputs, r.after) and c not in out:
                out.append(c)
    out += [j for j in spec.jobs.values() if name in (j.items, j.inputs)]
    return out


def _hook_users_req(spec: Spec, name: str) -> List[str]:
    """A hook with no ``req:`` of its own takes its commands' and jobs'."""
    req: List[str] = []
    for u in _hook_commands(spec, name):
        req += [r for r in u.req if r not in req]
    return req


def node_stage(spec: Spec, name: str, kind: str) -> str:
    """The node's ``stage:``, else the one of what holds it (graph, command, job, store)."""
    if kind.startswith("hook"):
        h = spec.hooks[name]
        return h.stage or next((u.stage for u in _hook_commands(spec, name) if u.stage), "")
    if kind.startswith("store"):
        for st in spec.stores.values():
            for o in st.ops.values():
                if o.name == name and o.custom:
                    return o.stage or st.stage
        return ""
    for st in _uses(spec, name):
        if st.stage or spec.graphs[st.graph].stage:
            return st.stage or spec.graphs[st.graph].stage
    return ""


PACKET_LIMIT = 800  # tokens: a packet over it is reported with its largest item


def oversized(spec: Spec, sizes: Dict[str, int]) -> List[str]:
    """A line for each packet over PACKET_LIMIT: the node, its size, its largest item."""
    out = []
    for name, size in sizes.items():
        if size <= PACKET_LIMIT:
            continue
        items = []
        for m in re.finditer(r"^\[(\S+) (\S+)\]$", packet(spec, name), re.M):
            ol = spec.outlines.get(m.group(1))
            if ol is not None:
                items.append((tokens(ol.excerpt(m.group(2))), m.group(2)))
        big = max(items, default=(0, ""))
        top = f"; its largest item {big[1]} ({big[0]} tokens)" if big[1] else ""
        out.append(
            f"packet {name}: {size} tokens, over {PACKET_LIMIT}{top}: point to a finer item "
            f"(`operonx gen --outline` lists the pieces) or split the node"
        )
    return out


def _uses(spec: Spec, fn: str) -> List[Step]:
    return spec.functions().get(fn, [])


def _readers(spec: Spec, st: Step) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    g = spec.graphs[st.graph]
    for s in g.steps:
        for port, v in s.ins.items():
            if isinstance(v, Ref) and v.step == st.name:
                out.setdefault(v.port, []).append(f"{s.name}.{port} ({s.kind})")
        if s.cond and s.cond[0].step == st.name:
            out.setdefault(s.cond[0].port, []).append(f"{s.name}'s if")
    last = [s for s in g.steps if not s.final and not s.handles]
    if last and last[-1] is st:
        for k in g.out or st.ports:
            out.setdefault(k, []).append(f"graph {g.name}'s output")
    return out


def input_origin(spec: Spec, g: Graph, port: str) -> List[str]:
    """Where graph *g*'s input *port* comes from: a command's option, a hook, a job's item, a
    step of another graph, a request."""
    out: List[str] = []
    for c in spec.commands.values():
        for r in [c.run, *c.modes.values()]:
            if r.graph != g.name:
                continue
            if r.inputs:
                out.append(f"made by hook {r.inputs}")
                continue
            a = next((a for a in c.args if a.dest == port), None)
            if a is not None:
                what = "a path: the file's name, not its text" if a.type == "path" else a.type
                out.append(f"`{a.opt}` of `{spec.program} {c.name}` ({what})")
    for j in spec.jobs.values():
        if j.graph == g.name:
            out.append(
                f"hook {j.inputs} (shared by every item)"
                if port in j.shared and j.inputs
                else f"each item of hook {j.items}"
            )
    for other in spec.graphs.values():
        for s in other.steps:
            if s.kind == "graph" and s.target == g.name and port in s.ins:
                out.append(
                    f"step {s.name} of graph {other.name} ({_source(spec, other, s.ins[port])})"
                )
    out += [
        f"the request of {sv.method} {sv.path}"
        for sv in spec.services.values()
        if sv.graph == g.name
    ]
    return list(dict.fromkeys(out))


def _source(spec: Spec, g: Graph, v: Any) -> str:
    if isinstance(v, Lit):
        return f"the value {lit(v.value)}"
    if not v.step:
        origin = input_origin(spec, g, v.port)
        return f"graph {g.name}'s input `{v.port}`" + (f": {'; '.join(origin)}" if origin else "")
    src = next(s for s in g.steps if s.name == v.step)
    return (
        f"`{src.name}.{v.port}` ({src.kind}{' ' + src.target if src.kind != 'transform' else ''})"
    )


def call_args(spec: Spec, st: Step) -> str:
    """The dummy call of a step function: each input at its type's dummy."""
    parts = []
    for p in st.ins:
        if st.handles and p == "failed":
            parts.append('failed={"type": "timeout", "message": "dummy"}')
            continue
        parts.append(f"{p}={emit.dummy(st.in_types.get(p, 'any'))}")
    return ", ".join(parts)


def _module(rel: str) -> str:
    return rel[:-3].replace("/", ".")


def _test_path(spec: Spec, name: str) -> str:
    return f"tests/{spec.pkg}/test_{name}.py"


def node_tests(spec: Spec) -> Dict[str, str]:
    """A test per node, written once (then the project's): the node run alone on dummies."""
    out: Dict[str, str] = {}
    for name, kind, rel in emit.owned_nodes(spec):
        mod = _module(rel)
        lines = [
            f'"""{name}: add the cases its requirement names (operonx gen --packet {name})."""',
            "",
        ]
        if kind in ("transform", "check", "handler"):
            st = _uses(spec, name)[0]
            imports = [f"from {mod} import {name}"]
            ends = st.opts.get("ends", True) is not False
            if kind == "check" and ends:
                imports.insert(0, "from operonx import Verdict")
            lines += imports[:1] + ([""] + imports[1:] if len(imports) > 1 else [])
            lines += ["", "", f"def test_{name}_runs_alone():"]
            lines += _wrapped_call(name, call_args(spec, st))
            if kind == "check":
                lines.append(
                    "    assert isinstance(got, Verdict)"
                    if ends
                    else "    assert isinstance(got, bool)"
                )
            else:
                lines.append(f"    assert set(got) == {lit(set(st.out)) if st.out else 'set()'}")
        elif kind.startswith("hook"):
            params, _ = emit.hook_signature(spec, name)
            lines += ([] if spec.app else ["import argparse", ""]) + [f"from {mod} import {name}"]
            lines += ["", "", f"def test_{name}_runs_alone():"]
            call = []
            from operonx.gen.pysrc import call as pycall

            if not spec.app:
                kw = [f"{k}={lit(v)}" for k, v in _ns_dict(spec, name).items()]
                lines += pycall("args = argparse.Namespace", kw)
                call.append("args")
            h = spec.hooks[name]
            if h.role == "after":
                call += ["{}", "None"]
            if h.before:
                call.append("{}")
            lines.append(f"    got = {name}({', '.join(call)})")
            want = {"items": "list", "after": "int", "do": "int"}.get(h.role, "(dict, int)")
            lines.append(f"    assert isinstance(got, {want})")
        else:  # a custom store operation
            op = next(
                o
                for s in spec.stores.values()
                for o in s.ops.values()
                if o.custom and o.name == name
            )
            lines += [f"from {mod} import {name}", "", "", f"def test_{name}_runs_alone(dummies):"]
            args = ", ".join(f"{a}={emit.dummy(t)}" for a, t in op.args.items())
            lines.append(f"    got = {name}({args})")
            lines.append(
                f"    assert got is not None or {lit(optional(op.returns) or base(op.returns) == 'any')}"
            )
        out[_test_path(spec, name)] = "\n".join(lines) + "\n"
    return out


def _wrapped_call(name: str, args: str) -> List[str]:
    one = f"    got = {name}.__wrapped__({args})"
    if len(one) <= 88:
        return [one]
    from operonx.gen.emit import _split_top

    return [f"    got = {name}.__wrapped__(", *(f"        {a}," for a in _split_top(args)), "    )"]


def _ns_dict(spec: Spec, hook: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for c in spec.commands.values():
        for r in [c.run, *c.modes.values()]:
            j = spec.jobs.get(r.job) if r.job else None
            if hook in (r.inputs, r.after, r.do) or (j and hook in (j.items, j.inputs)):
                for a in c.args:
                    out[a.dest] = (
                        False
                        if a.type == "flag"
                        else a.default
                        if a.default is not None
                        else (
                            a.choices[0]
                            if a.choices
                            else {"int": 1, "float": 1.0}.get(a.type, "dummy")
                        )
                    )
    return out


def _namespace(spec: Spec, hook: str) -> str:
    return ", ".join(f"{k}={lit(v)}" for k, v in _ns_dict(spec, hook).items())


# -- packets ---------------------------------------------------------------------------------


def _rules(kind: str, st: Optional[Step]) -> List[str]:
    if kind == "check" and st is not None and st.opts.get("ends", True) is False:
        return RULES["check-bool"]
    if kind.startswith("hook"):
        return RULES["hook"]
    return RULES.get(kind, [])


def packet(spec: Spec, name: str, root: Optional[Path] = None) -> str:
    """The work packet of the node *name* (a function the project writes)."""
    nodes = {n: (k, rel) for n, k, rel in emit.owned_nodes(spec)}
    if name not in nodes:
        raise KeyError(name)
    kind, rel = nodes[name]
    st: Optional[Step] = None
    req: List[str] = []
    out = []
    if kind in ("transform", "check", "handler"):
        users = _uses(spec, name)
        st = users[0]
        req = sorted(
            {r for u in users for r in u.req},
            key=users[0].req.index if all(r in users[0].req for u in users for r in u.req) else str,
        )
        params, ret = emit.step_signature(spec, st)
        deco = "@check" if kind == "check" else "@transform"
        out.append(
            f"# Work packet: `{name}` ({kind}), in graph {', '.join(sorted({u.graph for u in users}))}"
        )
        out.append(f"Edit only `{name}` in {rel} (helpers beside it are fine). It is a stub now.")
        out.append("")
        out.append("## Signature")
        out.append(f"{deco} def {name}({', '.join(params)}) -> {ret}")
        g = spec.graphs[st.graph]
        for p, v in st.ins.items():
            if st.handles and p == "failed":
                out.append(f"- failed: the failure of `{st.handles}`")
                continue
            t = st.in_types.get(p, "any")
            out.append(f"- {p}: {t} <- {_source(spec, g, v)}")
        readers = _readers(spec, st)
        if kind == "check":
            ends = st.opts.get("ends", True) is not False
            out.append(
                f"Returns: {'a Verdict' if ends else 'True or False'}"
                + (
                    f"; on yes {', '.join(f'{k}: {t}' for k, t in st.out.items())}"
                    if st.out
                    else ""
                )
            )
            if ends:
                res = g.out.get("result", "dict")
                out.append(
                    f"A no ends graph {g.name} with `result` ({res}); look at how its last step builds it."
                )
        else:
            out.append("Returns: {" + ", ".join(f'"{k}": {t}' for k, t in st.out.items()) + "}")
        for k, who in readers.items():
            out.append(f"- `{k}` is read by {', '.join(who)}")
        out.append("")
        out.append("## Run it alone")
        out.append(f"`{name}.__wrapped__({call_args(spec, st)})`")
    elif kind.startswith("hook"):
        h = spec.hooks[name]
        req = list(h.req) or _hook_users_req(spec, name)
        params, ret = emit.hook_signature(spec, name)
        out.append(f"# Work packet: `{name}` ({kind}), for {', '.join(h.users)}")
        out.append(f"Edit only `{name}` in {rel} (helpers beside it are fine). It is a stub now.")
        out.append("")
        out.append("## Signature")
        out.append(f"def {name}({', '.join(params)}) -> {ret}")
        out += _hook_context(spec, name)
        out.append("")
        out.append("## Run it alone")
        ns = _namespace(spec, name)
        out.append(
            f"`{name}(argparse.Namespace({ns}){', {}, None' if h.role == 'after' else ''})`"
            if not spec.app
            else f"`{name}()`"
        )
    else:
        op = next(
            o for s in spec.stores.values() for o in s.ops.values() if o.custom and o.name == name
        )
        req = list(op.req)
        sto = spec.stores[op.store]
        out.append(f"# Work packet: `{name}` ({kind} of store {op.store})")
        out.append(f"Edit only `{name}` in {rel}. It is a stub now.")
        out.append("")
        out.append("## Signature")
        args = ", ".join(["db"] + [f"{a}: {t}" for a, t in op.args.items()])
        out.append(f"@{op.store.upper()}.{op.verb}s def {name}({args}) -> {op.returns}")
        out.append(
            f"Tables ({sto.backend}"
            + (", made on open" if sto.schema else ", made by the replace write")
            + "):"
        )
        for t, cols in sto.tables.items():
            out.append(
                f"- {t}(" + ", ".join(f"{c} {ct}{' key' if k else ''}" for c, ct, k in cols) + ")"
            )
        who = [
            f"{g.name}.{s.name}"
            for g in spec.graphs.values()
            for s in g.steps
            if s.kind == "store" and s.target == f"{op.store}.{name}"
        ]
        if who:
            out.append(f"Called by step {', '.join(who)}; its output is `value`.")
    out.append("")
    out.append("## Requirement")
    out.append(_excerpt(spec, req))
    out.append("")
    out.append("## Rules of the kind")
    out += [f"- {r}" for r in _rules(kind, st)]
    out.append("")
    out.append("## Done when")
    out.append(
        f"`uv run operonx gen --test {name}` prints `{name}: ok` (it runs {_test_path(spec, name)} "
        "and builds the graphs). Add the requirement's cases to that test first; "
        "a failure prints one line to fix."
    )
    return "\n".join(out) + "\n"


def _hook_context(spec: Spec, name: str) -> List[str]:
    h = spec.hooks[name]
    out = []
    for c in spec.commands.values():
        for dest, r in [(None, c.run), *c.modes.items()]:
            j = spec.jobs.get(r.job) if r.job else None
            if name not in (r.inputs, r.after, r.do) and not (j and name in (j.items, j.inputs)):
                continue
            label = (
                f"`{spec.program} {c.name}" + (f" --{dest.replace('_', '-')}" if dest else "") + "`"
            )
            opts = ", ".join(
                f"{a.opt} {a.type}"
                + ("!" if a.required else f"={a.default}" if a.default is not None else "")
                for a in c.args
            )
            out.append(f"Command {label}; options: {opts or 'none'} (args.<name>, - as _).")
            g = spec.graphs.get(r.graph or (j.graph if j else ""))
            if g is not None:
                ins = ", ".join(f"{p}: {t}" for p, t in g.ins.items())
                outs = (
                    ", ".join(f"{k}: {t}" for k, t in (g.out or {}).items())
                    or "its last step's outputs"
                )
                out.append(f"Graph {g.name}({ins}) -> {outs}.")
            if h.role == "inputs":
                out.append(
                    "Return the graph's inputs as a dict, or an int to end the command with that status."
                )
            elif h.role == "after":
                shape = (
                    "{" + ", ".join(f'"{k}": {t}' for k, t in (g.out or {}).items()) + "}"
                    if g
                    else "{}"
                )
                out.append(
                    f"Gets the inputs given and `out` ({'the JobRun: .results[key], .errors[key] (an item that failed for good), .items, .usage, .by_model' if j else 'the graph outputs, a dict'}); return the exit status (exit codes: the requirement)."
                )
                if g is not None and g.out:
                    out.append(
                        f"{'Each `.results[key]` is' if j else '`out` is'} the graph's whole output, `{shape}`: unwrap it."
                    )
            elif h.role == "items":
                out.append(
                    f"Return a list of dicts, each one run of {j.graph}: its inputs but {', '.join(j.shared) or 'none'}; `{j.key}` names it."
                )
            elif h.role == "shared":
                out.append(
                    f"Return {{{', '.join(j.shared)}}} given to every item, or an int to stop."
                )
            elif h.role == "do":
                out.append("The whole command: return its exit status.")
    return out


def packets(spec: Spec) -> Dict[str, str]:
    return {name: packet(spec, name) for name, _, _ in emit.owned_nodes(spec)}


def write_packets(spec: Spec, root: Path) -> Dict[str, int]:
    """Every packet under ``.operonx/work/``; old ones removed. ``{name: tokens}``."""
    work = root / WORK_DIR
    work.mkdir(parents=True, exist_ok=True)
    sizes = {}
    keep = set()
    for name, text in packets(spec).items():
        path = work / f"{name}.md"
        keep.add(path.name)
        path.write_bytes(text.encode("utf-8"))
        sizes[name] = tokens(text)
    for old in work.glob("*.md"):
        if old.name not in keep:
            old.unlink()
    return sizes


# -- status ----------------------------------------------------------------------------------


def _load_status(root: Path) -> Dict[str, Dict[str, Any]]:
    path = root / STATUS_FILE
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _body(root: Path, rel: str, name: str) -> Optional[str]:
    try:
        text = (root / rel).read_bytes().decode("utf-8").replace("\r\n", "\n")
        tree = ast.parse(text)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None
    lines = text.splitlines()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            start = min([d.lineno for d in node.decorator_list] + [node.lineno])
            return "\n".join(lines[start - 1 : node.end_lineno])
    return None


def status(spec: Spec, root: Optional[Path] = None, stage: Optional[str] = None) -> Dict[str, Any]:
    """Each node's state and what a router needs, and the next one to work on; with
    *stage*, only the nodes of that stage (``stage:`` in gen.yaml)."""
    root = Path(root or spec.root)
    record = _load_status(root)
    rows = []
    for name, kind, rel in emit.owned_nodes(spec):
        node_st = node_stage(spec, name, kind)
        if stage is not None and node_st != stage:
            continue
        body = _body(root, rel, name)
        rec = record.get(name, {})
        if body is None:
            state = "missing"
        elif emit.STUB in body:
            state = "stub"
        elif rec.get("body") == _hash(body):
            state = "checked" if rec.get("last") == "ok" else "failing"
        else:
            state = "filled"
        text = packet(spec, name)
        rows.append(
            {
                "node": name,
                "kind": kind,
                "stage": node_st,
                "file": rel,
                "state": state,
                "packet": f"{WORK_DIR}/{name}.md",
                "packet_tokens": tokens(text),
                "attempts": rec.get("attempts", 0),
                "last_failure": rec.get("last") if rec.get("last") not in (None, "ok") else None,
                "test": f"operonx gen --test {name}",
            }
        )
    order = {"failing": 0, "filled": 1, "stub": 2, "missing": 3}
    pending = [r for r in rows if r["state"] != "checked"]
    nxt = min(pending, key=lambda r: order.get(r["state"], 9))["node"] if pending else None
    return {
        "stage": stage,
        "nodes": rows,
        "next": nxt,
        "done": sum(r["state"] == "checked" for r in rows),
        "total": len(rows),
    }


def batch(
    spec: Spec,
    root: Optional[Path] = None,
    stage: Optional[str] = None,
    budget: Optional[int] = None,
) -> Tuple[List[str], List[str]]:
    """The nodes to fill next, as one batch: those not ``checked`` (of *stage*, when given),
    in status order, while their packets fit *budget* tokens (the first always). Returns
    ``(names in the batch, names left)``."""
    rows = [r for r in status(spec, root, stage=stage)["nodes"] if r["state"] != "checked"]
    names: List[str] = []
    used = 0
    for r in rows:
        if names and budget is not None and used + r["packet_tokens"] > budget:
            break
        names.append(r["node"])
        used += r["packet_tokens"]
    return names, [r["node"] for r in rows[len(names) :]]


def render_status(st: Dict[str, Any]) -> str:
    out = [
        f"{st['done']} of {st['total']} nodes checked"
        + (f" (stage {st['stage']})" if st.get("stage") else "")
    ]
    w = max([len(r["node"]) for r in st["nodes"]] + [4])
    for r in st["nodes"]:
        tail = f"  last: {r['last_failure']}" if r["last_failure"] else ""
        stage = f" {r['stage']}" if r["stage"] and not st.get("stage") else ""
        out.append(
            f"  {r['node']:<{w}}  {r['state']:<8} {r['kind']:<14} {r['packet_tokens']:>4}t  {r['attempts']} tries{stage}{tail}"
        )
    if st["next"]:
        out.append(f"next: operonx gen --packet {st['next']}")
    else:
        out.append("every node is checked: run the commands on real input")
    return "\n".join(out)


def record_test(spec: Spec, name: str, root: Optional[Path] = None) -> Tuple[bool, str]:
    """``operonx gen --test NAME``: its test, then every graph built; recorded for --status."""
    root = Path(root or spec.root)
    nodes = {n: (k, rel) for n, k, rel in emit.owned_nodes(spec)}
    if name not in nodes:
        raise KeyError(name)
    _, rel = nodes[name]
    test = root / _test_path(spec, name)
    ok, line = True, "ok"
    if test.is_file():
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", str(test)],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=600,
        )
        if done.returncode != 0:
            ok = False
            lines = done.stdout.splitlines()
            line = next((x for x in lines if x.startswith(("E ", "FAILED", "ERROR"))), "") or (
                lines[-1] if lines else done.stderr.strip()[-200:]
            )
            line = line.strip()[:200]
    else:
        line = f"no test at {_test_path(spec, name)}"
    if ok:
        from operonx.cli.check import _build

        build, _ = _build(root, program=bool(spec.program))
        if build.state == "FAIL":
            ok = False
            line = (build.more[0] if build.more else build.detail)[:200]
    record = _load_status(root)
    body = _body(root, rel, name) or ""
    rec = record.setdefault(name, {})
    rec["attempts"] = rec.get("attempts", 0) + 1
    rec["last"] = "ok" if ok else line
    rec["body"] = _hash(body)
    path = root / STATUS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
    return ok, line
