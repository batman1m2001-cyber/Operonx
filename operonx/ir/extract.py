"""Build a project's graphs and serialise them to the Project IR.

The IR is **derived and disposable** — never committed. Git carries source;
this is a cache the UI reads so it never has to parse Python.

Two sources, deliberately:

* **The built graph supplies semantics.** Ops produced by an ``@op_factory``
  do not exist until something is injected, so nothing short of building can
  see them. This is why extraction executes project code, and why one
  process handles one project.
* **The AST supplies source anchors.** ``BaseOp`` records no construction
  site. For a ``FuncOp`` we can recover one from ``code_fn.__code__``, but a
  class-based op (``LLMOp``, ``EmitOp``) has none — its class lives in
  operonx, not in the project. C3 guarantees an op's name is its assignment
  variable, so the two views line up by name.

Reading values is done through ``object.__getattribute__`` against a type
whitelist. ``Ref.__getattr__`` *builds a new Ref* for any attribute asked of
it, so an ordinary ``hasattr`` probe fabricates objects instead of answering
a question (finding S9).
"""

from __future__ import annotations

import ast
import inspect
import inspect as _insp
import json
import re
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any, ContextManager, Dict, List, Optional, Sequence, Tuple

try:  # tomllib is stdlib from 3.11
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - exercised on 3.10 only
    import tomli as tomllib  # type: ignore[no-redef]

from operonx.boards import touches
from operonx.ir.manifest import GraphSpec, Manifest, _import
from operonx.stores import declared as stores_declared
from operonx.stores import touched_by

# Directories no extraction reads.
SKIP_DIRS = {
    "__pycache__",
    ".venv",
    "venv",
    ".git",
    "build",
    "dist",
    "site",
    "node_modules",
    ".operonx",
}

__all__ = [
    "IR_VERSION",
    "extract_project",
    "extract_graph",
    "extract_dependencies",
    "build_entry",
    "ExtractError",
]

#: 2 (operonx 2, step 3): the system zoom, ``system``, and ``source`` on a
#: held graph. Every key of version 1 is there with its value.
#: 3: ``system.entries[*].steps`` are objects ``{label, kind, entry, graph,
#: graph_name}``, no longer strings (the label is the string version 2 gave).
IR_VERSION = 3

_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# Types we are willing to reach inside. Anything else is rendered by repr,
# never probed — see the S9 note above.
_REF = "Ref"
_RUN_VALUE = "RunValue"
_BOARD_REF = "BoardRef"


class ExtractError(Exception):
    """A declared graph could not be built."""


def _slot(obj: Any, name: str, default: Any = None) -> Any:
    """Read one attribute without triggering ``__getattr__``."""
    try:
        return object.__getattribute__(obj, name)
    except AttributeError:
        return default


# ── bindings ─────────────────────────────────────────────────────────────


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return repr(value)


def _source_id(source: Any) -> Optional[str]:
    """Identify what a ``Ref`` points at.

    ``Ref._source`` holds the producing **op object**, not a name — its
    ``repr`` renders the full name, which is easy to mistake for the stored
    value. Ops are safe to read normally; only ``Ref`` fabricates attributes.
    """
    if source is None or isinstance(source, str):
        return source
    full = _slot(source, "full_name")
    return full if isinstance(full, str) else repr(source)[:200]


def _consume_of(ref: Any) -> Optional[Dict[str, Any]]:
    """How a streamed input is consumed — `.parallel()` / `.collect()`.

    Sequential is the default and stays implicit. The other two change the
    run's shape: parallel fans one generator's yields out concurrently,
    collect buffers every yield until EOF and delivers a list — an edge
    the canvas must not draw as a plain arrow.
    """
    if _slot(ref, "_stream_collect", False):
        return {"mode": "collect"}
    if _slot(ref, "_stream_parallel", False):
        out: Dict[str, Any] = {"mode": "parallel"}
        cap = _slot(ref, "_stream_parallel_max")
        if cap:
            out["max"] = cap
        return out
    return None


def _binding(value: Any) -> Dict[str, Any]:
    """Describe where an input comes from, without probing unknown objects."""
    kind = type(value).__name__
    if kind == _REF:
        out = {
            "kind": "ref",
            "from": _source_id(_slot(value, "_source")),
            "output": _slot(value, "var"),
            "transforms": len(_slot(value, "_transforms") or []),
        }
        consume = _consume_of(value)
        if consume is not None:
            out["consume"] = consume
        return out
    if kind == _RUN_VALUE:  # `now`, `seed`: given by the run
        return {"kind": "run", "name": _slot(value, "name")}
    if kind == _BOARD_REF:  # `board: CallBoard`: the run's live one
        return {"kind": "board", "board": _slot(value, "board").__name__}
    if value is None:
        return {"kind": "unset"}
    if isinstance(value, (bool, int, float, str, list, tuple, dict)):
        return {"kind": "literal", "value": _json_safe(value)}
    return {"kind": "opaque", "repr": repr(value)[:200]}


# ── source anchors ───────────────────────────────────────────────────────


def _anchors_for_module(path: Path) -> Dict[str, Dict[str, int]]:
    """``{lookup_name: {op_variable_name: line}}`` for one file.

    Each ``@graph`` body is filed under its own name *and* under the name of
    any plain function enclosing it. A manifest entry for the builder
    pattern names the **builder** (``build_ws_callbot_pipeline``), while the
    body belongs to the ``@graph`` inside it (``ws_callbot_pipeline``);
    without the second key, every builder-style project silently loses its
    ``wired_at`` anchors — and a class-based op such as ``LLMOp`` has no
    other source location at all.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, OSError):
        return {}

    enclosing: Dict[int, Optional[ast.AST]] = {}

    def walk(node: ast.AST, inside: Optional[ast.AST]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                enclosing[id(child)] = inside
                walk(child, child)
            else:
                walk(child, inside)

    walk(tree, None)

    out: Dict[str, Dict[str, int]] = {}
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        decorated = {
            (d.func if isinstance(d, ast.Call) else d).id
            for d in fn.decorator_list
            if isinstance((d.func if isinstance(d, ast.Call) else d), ast.Name)
        }
        if "graph" not in decorated:
            continue
        names: Dict[str, int] = {}
        for stmt in ast.walk(fn):
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                tgt = stmt.targets[0]
                if isinstance(tgt, ast.Name):
                    names.setdefault(tgt.id, stmt.lineno)
        out[fn.name] = names
        outer = enclosing.get(id(fn))
        if isinstance(outer, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # A builder may wrap more than one graph; first one wins rather
            # than merging, so a reported line is never a blend of two bodies.
            out.setdefault(outer.name, names)
    return out


def _python_files(root: Path) -> List[Path]:
    """Every ``.py`` under *root*, sorted, never entering a skipped folder.

    Pruned while walking, not filtered after: ``rglob`` visits a skipped
    folder in full before its files are dropped, and a project's
    ``.operonx`` holds a folder per run — on mr-finance 2 million folders,
    100 s of a cold extraction for nothing."""
    import os

    found: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        found.extend(Path(dirpath) / f for f in filenames if f.endswith(".py"))
    return sorted(found)


def collect_anchors(
    root: Path, src: Sequence[str] = (".",)
) -> Dict[str, Dict[str, Dict[str, int]]]:
    """``{module: {graph_fn: {op_var: line}}}`` across a project.

    Module names are computed relative to the declared **source roots**, not
    to the project root. With callbot's ``src/`` layout the two disagree —
    ``src/callbot/graph.py`` is imported as ``callbot.graph``, and keying it
    as ``src.callbot.graph`` means every anchor lookup misses silently.
    """
    roots = [(root / entry).resolve() for entry in (src or (".",))]
    out: Dict[str, Dict[str, Dict[str, int]]] = {}
    for py in _python_files(root):
        found = _anchors_for_module(py)
        if not found:
            continue
        resolved = py.resolve()
        for base in roots:
            try:
                relative = resolved.relative_to(base)
            except ValueError:
                continue
            # setdefault: the first (most specific) source root wins, matching
            # how the import system resolves the same name.
            out.setdefault(".".join(relative.with_suffix("").parts), found)
    return out


def _source_of(
    op: Any, root: Path, anchor_line: Optional[int], module: str
) -> Optional[Dict[str, Any]]:
    """Where this node came from — two different questions, both useful.

    ``defined_at`` is where the op's body lives: a ``FuncOp``'s function, via
    ``code_fn.__code__``, or the class of a class-based op the project wrote
    itself. ``wired_at`` is where it was constructed inside the graph,
    recovered from the AST — the only anchor a class-based op such as
    ``InterruptOp`` or ``LLMOp`` has, since its class lives in operonx rather
    than the project.
    """
    out: Dict[str, Any] = {}
    code_fn = _slot(op, "code_fn")
    code = getattr(code_fn, "__code__", None) if code_fn is not None else None
    # a project file is written with `/` on every platform, as `wired_at` is
    if code is not None:
        try:
            rel = Path(code.co_filename).resolve().relative_to(root).as_posix()
        except ValueError:
            rel = code.co_filename
        out["defined_at"] = {"file": rel, "line": code.co_firstlineno}
    else:
        try:  # the file first: only a class under the project is parsed for its line
            file = inspect.getsourcefile(type(op))
            if file:
                rel = Path(file).resolve().relative_to(root).as_posix()
                out["defined_at"] = {"file": rel, "line": inspect.getsourcelines(type(op))[1]}
        except (TypeError, OSError, ValueError):
            pass
    if anchor_line is not None:
        out["wired_at"] = {"file": module.replace(".", "/") + ".py", "line": anchor_line}
    return out or None


# ── nodes, edges, loops ──────────────────────────────────────────────────


def _edge_origin(edge: Any) -> str:
    """Which decision made this edge soft — the author's or the compiler's."""
    if getattr(edge, "pinned_hard", False):
        return "pinned_hard"
    if getattr(edge, "auto_soft", False):
        return "auto_soft"
    if getattr(edge, "soft", False):
        return "authored_soft"
    return "authored"


def _boards_on(op: Any) -> List[Dict[str, Any]]:
    """The boards a block holds, and the fields of each its code names. ``all`` is False
    when it hands the board to other code, so it may touch more than these."""
    out = []
    for name, param in (_slot(op, "inputs") or {}).items():
        value = _slot(param, "value")
        if type(value).__name__ != _BOARD_REF:
            continue
        board = value.board
        entry = {"name": board.__name__, "description": _own_doc(board)}
        fn = _slot(op, "code_fn")
        if callable(fn):
            entry["fields"], entry["all"] = touches(fn, name, board)
        out.append(entry)
    return out


def _own_doc(board: type) -> str:
    """The first line a person wrote about *board* (a dataclass without one has its
    signature there)."""
    doc = (board.__doc__ or "").strip()
    return "" if doc.startswith(f"{board.__name__}(") else doc.split("\n")[0]


def _agent_of(op: Any) -> Optional[Dict[str, Any]]:
    """An agent op's agent (operonx-agents ``AgentOp``): its name, model resources
    and the tools it owns, each with what a reader needs to judge it — read-only,
    destructive, needs approval. Read by duck typing: the studio does not import
    operonx-agents, and an op without an ``agent`` is not one."""
    out = _agent_info(_slot(op, "agent"))
    if out is None:
        return None
    # how the op runs it: a session per session_id, a store for approvals
    out["session"] = _slot(op, "sessions") is not None
    out["store"] = _slot(op, "store") is not None
    out["stream"] = bool(_slot(op, "stream", False))
    return out


def _agent_info(agent: Any) -> Optional[Dict[str, Any]]:
    """What an operonx-agents ``Agent`` is, as JSON values; ``None`` for
    anything that is not one."""
    tools = getattr(agent, "tools", None)
    if agent is None or tools is None or not hasattr(agent, "model"):
        return None
    listed = []
    for tool in getattr(tools, "tools", None) or list(tools):
        spec = getattr(tool, "spec", tool)
        approval = getattr(spec, "approval", "never")
        listed.append(
            {
                "name": getattr(tool, "name", None) or getattr(spec, "name", "?"),
                "description": (
                    getattr(spec, "description", None) or getattr(tool, "description", None) or ""
                )
                .strip()
                .split("\n")[0][:200],
                "readonly": bool(getattr(spec, "readonly", False)),
                "destructive": bool(getattr(spec, "destructive", False)),
                "approval": approval if isinstance(approval, str) else "when",
            }
        )
    model = getattr(agent.model, "resources", None) or [getattr(agent.model, "resource", None)]
    out: Dict[str, Any] = {
        "name": getattr(agent, "name", None),
        "model": [m for m in model if m],
        "tools": listed,
    }
    # operonx-agents >= 0.2 says what the agent is itself: instructions,
    # limits, context, each tool's kind and what the policy decides for it
    describe = getattr(agent, "describe", None)
    if callable(describe):
        try:
            out.update(_json_safe(describe()))
        except Exception:  # noqa: BLE001 - an older or odd agent keeps the duck-typed view
            pass
    return out


def _code_of(fn: Any, root: Path) -> Dict[str, Any]:
    """A function's source (bounded, as a node's ``code``) and where it lives."""
    out: Dict[str, Any] = {}
    try:
        source = inspect.getsource(fn)
        if len(source) <= 8000:
            out["code"] = source
    except (OSError, TypeError):
        pass
    code = getattr(fn, "__code__", None)
    if code is not None:
        try:
            rel = Path(code.co_filename).resolve().relative_to(root).as_posix()
        except ValueError:
            rel = code.co_filename
        out["source"] = {"defined_at": {"file": rel, "line": code.co_firstlineno}}
    return out


# A part's op kind, by what the tool is: each draws as that op's own card.
# The third is its kind of block (operonx.core.kinds): what backs the tool.
_TOOL_NODE_KIND = {
    "function": ("FuncOp", "code", "transform"),
    "op": ("FuncOp", "code", "transform"),
    "graph": ("GraphOp", "graph", "graph"),
    "agent": ("AgentOp", "agent", "agent"),
    "mcp": ("MCPTool", "io", "tool"),
}


def _agent_parts(
    agent: Any,
    info: Dict[str, Any],
    sessions: Any,
    base: str,
    root: Path,
    anchors: Dict[str, int],
    depth: int = 0,
) -> List[Dict[str, Any]]:
    """An agent's parts, each a real op the canvas draws as its own card,
    wired from a socket on the agent: the model it thinks with, the memory
    it keeps (its session store), and every tool it may call. A tool that
    is an ``@op`` carries its code, a ``@graph`` its graph (it opens like a
    GraphOp), another agent its own parts (it opens like this one).
    Built from the agent's own tools (``Tool.kind`` / ``Tool.target``,
    operonx-agents >= 0.2)."""
    parts: List[Dict[str, Any]] = []
    blank = {"inputs": [], "outputs": [], "show_keys": []}
    model = info.get("model") or []
    parts.append(
        {
            **blank,
            "id": f"{base}.model",
            "name": model[0] if model else "model",
            "kind": "LLMOp",
            "op_type": "llm",
            "block_kind": "llm",
            "part": "model",
            "resource": model,
            "description": "The model the agent thinks with: it reads the conversation, then "
            "calls tools or answers."
            + (f" Falls back to {', '.join(model[1:])}." if len(model) > 1 else ""),
        }
    )
    if sessions is not None:
        fn = getattr(sessions, "__func__", sessions)
        name = getattr(fn, "__name__", None) or type(sessions).__name__
        doc = (inspect.getdoc(fn) or "").split("\n\n")[0].replace("\n", " ").strip()
        parts.append(
            {
                **blank,
                "id": f"{base}.memory",
                "name": name,
                "kind": "Session",
                "op_type": "memory",
                "block_kind": "memory",
                "part": "memory",
                "description": doc
                or "Where the agent keeps each conversation, by session id: "
                "a later run picks up where the last one stopped.",
            }
        )
    by_name = {t.get("name"): t for t in info.get("tools") or []}
    for t in list(getattr(agent, "tools", None) or []):
        name = getattr(t, "name", None)
        if not name:
            continue
        if getattr(t, "kind", None) == "skill":
            continue  # made from the agent's skills, not a tool it was given
        tinfo = dict(by_name.get(name) or {"name": name})
        kind = getattr(t, "kind", None) or tinfo.get("kind") or "function"
        tinfo["kind"] = kind
        # its arguments, as the model sees them (the Tools catalogue shows them)
        schema = getattr(getattr(t, "spec", None), "params_schema", None)
        if isinstance(schema, dict) and schema:
            tinfo["args"] = _json_safe(schema)
        op_kind, op_type, block_kind = _TOOL_NODE_KIND.get(kind, ("FuncOp", "code", "transform"))
        node: Dict[str, Any] = {
            **blank,
            "id": f"{base}.{name}",
            "name": name,
            "kind": op_kind,
            "op_type": op_type,
            "block_kind": block_kind,
            "part": "tool",
            "tool": tinfo,
            "description": tinfo.get("description") or "",
        }
        target = getattr(t, "target", None)
        fn = getattr(target, "__wrapped__", None)
        if kind == "graph" and fn is not None:
            sub = _tool_graph(target, fn, root, anchors)
            if sub is not None:
                node["graph"] = sub
        elif kind == "op" and fn is not None:
            node.update(_code_of(fn, root))
        elif kind == "function":
            node.update(_code_of(getattr(t, "function", None), root))
        elif kind == "agent" and target is not None:
            sub_info = _agent_info(target)
            if sub_info is not None:
                node["agent"] = sub_info
                node["resource"] = sub_info["model"]
                # an agent that is its own tool, or a ring of them, stops here
                if depth < 3:
                    node["parts"] = _agent_parts(
                        target, sub_info, None, node["id"], root, anchors, depth + 1
                    )
        parts.append(node)
    return parts


def _tool_graph(
    target: Any, fn: Any, root: Path, anchors: Dict[str, int]
) -> Optional[Dict[str, Any]]:
    """A ``@graph`` tool's own graph, built the way an engine would build
    it (every parameter a runtime input). ``None`` when it cannot build."""
    try:
        params = list(inspect.signature(fn).parameters)
        g = target(**{p: None for p in params})
        try:
            g.build()
        except Exception:  # noqa: BLE001 - the unbuilt ops still describe it
            pass
        module = getattr(fn, "__module__", "") or ""
        return _held(g, root, anchors, module)
    except Exception:  # noqa: BLE001 - a tool that cannot build is shown flat
        return None


_SIMPLE_TYPES = {bool: "bool", int: "int", float: "float", str: "str", list: "list", dict: "dict"}


def _type_info(annotation: Any) -> Dict[str, Any]:
    """An annotation as the editor reads it: ``{"type": "bool"|"int"|"float"|
    "str"|"list"|"dict"|"choice"|"any"}``, ``choices`` for a ``Literal``,
    ``optional`` when ``None`` is allowed. A string annotation (``from
    __future__ import annotations``) is read by name."""
    import typing

    if annotation is inspect.Parameter.empty or annotation is None:
        return {"type": "any"}
    if isinstance(annotation, str):
        text = annotation.replace("typing.", "").strip()
        optional = (
            text.startswith("Optional[") or text.endswith("| None") or text.startswith("None |")
        )
        core = (
            text.removeprefix("Optional[").removesuffix("]")
            if text.startswith("Optional[")
            else text
        )
        core = core.replace("| None", "").replace("None |", "").strip()
        if core.startswith("Literal["):
            try:
                import ast as _ast

                choices = list(_ast.literal_eval("[" + core[len("Literal[") : -1] + "]"))
                return {"type": "choice", "choices": choices, "optional": optional}
            except (ValueError, SyntaxError):
                return {"type": "any"}
        base = core.split("[", 1)[0].lower()
        for t in ("bool", "int", "float", "str", "list", "dict"):
            if base == t:
                return {"type": t, "optional": optional}
        return {"type": "any", "optional": optional}
    origin, args = typing.get_origin(annotation), typing.get_args(annotation)
    if origin is typing.Literal:
        return {"type": "choice", "choices": list(args)}
    if origin is typing.Union or str(origin) == "<class 'types.UnionType'>":
        rest = [a for a in args if a is not type(None)]
        info = _type_info(rest[0]) if len(rest) == 1 else {"type": "any"}
        info["optional"] = len(rest) < len(args)
        return info
    if origin in (list, dict):
        return {"type": _SIMPLE_TYPES[origin]}
    return {"type": _SIMPLE_TYPES.get(annotation, "any")}


def _json_default(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return repr(value)


def _signature_of(op: Any) -> Dict[str, inspect.Parameter]:
    """The op function's own parameters (``@op def f(x: int = 1)``)."""
    fn = _slot(op, "core")
    try:
        return dict(inspect.signature(fn).parameters) if callable(fn) else {}
    except (TypeError, ValueError):
        return {}


def _node(op: Any, root: Path, anchors: Dict[str, int], module: str) -> Dict[str, Any]:
    inputs = []
    sig = _signature_of(op)
    for name, param in (_slot(op, "inputs") or {}).items():
        entry: Dict[str, Any] = {
            "name": name,
            "binding": _binding(_slot(param, "value")),
            "required": bool(_slot(param, "required", False)),
        }
        # what the Configure panel needs to edit it as what it is (§4)
        p = sig.get(name)
        info = _type_info(p.annotation) if p is not None else {"type": "any"}
        if info.get("type") == "any":
            declared = _slot(param, "type")
            if declared in _SIMPLE_TYPES:
                info["type"] = _SIMPLE_TYPES[declared]
        entry.update({k: v for k, v in info.items() if v not in (None, False)})
        default = (
            p.default
            if p is not None and p.default is not _insp.Parameter.empty
            else _slot(param, "default")
        )
        if default is not None:
            entry["default"] = _json_default(default)
        desc = _slot(param, "description")
        if desc:
            entry["description"] = str(desc)
        inputs.append(entry)
    node: Dict[str, Any] = {
        "id": op.full_name,
        "name": op.name,
        "kind": type(op).__name__,
        # operonx's OpType (`code`, `llm`, `graph`, `agent`, ...): what an
        # op IS, where `kind` is only its class
        "op_type": _slot(op, "type"),
        # Its kind of block (operonx.core.kinds: `llm`, `graph`, `transform`,
        # ...); null for START, END and PARENT, which are markers
        "block_kind": _slot(op, "kind"),
        "bound": _slot(op, "bound"),
        # Semantics a normal workflow tool does not have, and the reason a
        # viewer must carry them: a generator op is invoked once and its
        # consumers dispatch PER YIELD, so one edge carries many items per
        # run — a diagram that draws it like a batch op lies about the
        # system's central mechanism. Transient marks the ports whose
        # values are evicted once consumed.
        "is_gen": bool(_slot(op, "is_gen", False)),
        "transient": bool(_slot(op, "transient", False)),
        "start": bool(_slot(op, "start", False)),
        "end": bool(_slot(op, "end", False)),
        "inputs": inputs,
        "outputs": sorted((_slot(op, "outputs") or {}).keys()),
        "source": _source_of(op, root, anchors.get(op.name), module),
    }
    # `verb`: which of its kind's verbs a block carries out (operonx 2: `get` on a cache)
    for extra in ("resource", "channel", "verb"):
        value = _slot(op, extra)
        if value is not None:
            node[extra] = _json_safe(value)
    # A store operation (`@LEDGER.reads`, operonx 2): its store, name, verb, tables,
    # parameters and return, so a reader knows which node touches which table.
    if _slot(op, "kind") in ("store", "memory"):
        try:
            node["operation"] = _json_safe(op.operation)
        except Exception:  # noqa: BLE001 — an operation that cannot be read costs its record only
            pass
    boards = _boards_on(op)
    if boards:
        node["boards"] = boards
    # What its function reaches (`operonx.stores`): the stores behind the
    # operations it is or calls, and the things outside.
    touched: Dict[str, List[str]] = {"reads": [], "writes": [], "calls": []}
    # an `http` block calls the Outside declared with its resource (`binance.call(...)`)
    if _slot(op, "kind") == "http" and _slot(op, "resource") is not None:
        resource = str(_slot(op, "resource"))
        touched["calls"] += [
            d["name"] for d in stores_declared(root)["outside"] if d.get("resource") == resource
        ]
    core = _slot(op, "core")
    if callable(core):
        try:
            for _kind, name, how in touched_by(core, root):
                touched[how].append(name)
        except Exception:  # noqa: BLE001 — a function that cannot be read costs its threads, not the extraction
            pass
    for extra in ("reads", "writes", "calls"):
        names = list(dict.fromkeys(touched[extra]))
        if names:
            node[extra] = names
    # The prompts the op asked for by name (`prompt("intake.system")`, operonx ≥ 1.40):
    # which, which version, for which part of its template.
    named = (_slot(op, "_record_attrs") or {}).get("prompts")
    if named:
        node["prompts"] = _json_safe(named)
    agent = _agent_of(op)
    if agent is not None:
        node["agent"] = agent
        node.setdefault("resource", agent["model"])
        node["parts"] = _agent_parts(
            _slot(op, "agent"), agent, _slot(op, "sessions"), op.full_name, root, anchors
        )
    # The serve boundary is not compute: ingress hands the client's frames
    # to the run, egress hands the run's answers back. A viewer that draws
    # them as ordinary ops invites the reader to look for business logic
    # inside a door.
    code_fn = _slot(op, "code_fn")
    # An op that says it is a door (`@op(door="egress")`, operonx >= 1.8)
    # draws as one. A project's own door op keeps its code below; the
    # built-in ingress/egress are recognised by identity on older operonx.
    door = _slot(op, "door")
    builtin_door = getattr(code_fn, "__module__", None) == "operonx.app.serve.ops" and getattr(
        code_fn, "__name__", ""
    ) in ("ingress", "egress")
    if door in ("ingress", "egress"):
        node["serve_role"] = door
    elif builtin_door:
        node["serve_role"] = code_fn.__name__
    if code_fn is not None and not builtin_door:
        # A FuncOp's body IS its documentation — the inspector shows it as
        # a collapsed code block. Bounded so one giant function cannot
        # bloat the IR; the source location is always there for the rest.
        try:
            import inspect

            source = inspect.getsource(code_fn)
            if len(source) <= 8000:
                node["code"] = source
        except (OSError, TypeError):
            pass
    # The op's role in one paragraph: `description=` when the author set
    # one, else the first paragraph of the docstring — the function's for
    # a FuncOp, the graph function's for a GraphOp, the class's for an
    # op class. Rendered on the card and in the inspector, so a reader
    # learns what an op is for without opening its code.
    desc = _describe(op, code_fn)
    if desc:
        node["description"] = desc
    # The outputs that stand for the op — declared at the call site or
    # on the decorator, else the op class's default (operonx ≥ 1.6).
    # Empty here means "nobody said": _subgraph fills it from the
    # dataflow once every node of the graph is known. A door has
    # nothing to say.
    declared = _slot(op, "show_keys", ()) or ()
    node["show_keys"] = [] if node.get("serve_role") else [str(k) for k in declared]
    # A branch's whole meaning is WHICH condition routes WHERE, and the
    # op stores exactly that: `cases` as (ref, target) pairs with their
    # human descriptions ("score >= 90"), plus the else target. Without
    # this a canvas draws identical unlabeled arrows out of every router.
    cases = _slot(op, "cases")
    if cases is not None:
        descriptions = list(_slot(op, "_case_descriptions") or [])
        routes = []
        for i, case in enumerate(list(cases)):
            try:
                _ref, target = case
            except (TypeError, ValueError):
                continue
            routes.append(
                {
                    "condition": descriptions[i] if i < len(descriptions) else "?",
                    "target": getattr(target, "name", None) or str(target),
                }
            )
        default = _slot(op, "default")
        if default is not None:
            routes.append(
                {"condition": "else", "target": getattr(default, "name", None) or str(default)}
            )
        if routes:
            node["routes"] = routes
    if _slot(op, "_ops"):
        node["graph"] = _held(op, root, anchors, module)
    # A lane (`@graph(lane=True)`): one run of it lives at a time. What acts on that run
    # (`reply.stop`, `.hold`, `.resume`) is a node of its own, which names the lane.
    if _slot(op, "_lane") is True:
        node["lane"] = True
    elif _slot(op, "type") == "lane":
        node["acts_on"], node["action"] = _slot(op, "lane"), _slot(op, "action")
    # A node the library added when the graph was built (operonx 2, step 4):
    # the join of a branch, the exit of a check that ends its graph. On the
    # picture it is part of the block it belongs to, `of`.
    hidden = _slot(op, "hidden")
    if isinstance(hidden, dict):
        node["hidden"] = dict(hidden)
    return node


def _literal_params(g: Any) -> Dict[str, List[Any]]:
    """The parameters of the ``@graph`` that built *g* typed ``Literal[...]``,
    with their choices."""
    fn = _slot(g, "_built_by")
    if fn is None:
        return {}
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    out = {}
    for name, p in params.items():
        info = _type_info(p.annotation)
        if info.get("type") == "choice":
            out[name] = list(info["choices"])
    return out


def _build_params(g: Any) -> Dict[str, Any]:
    """The values *g* was built with: its inputs given as plain values (a
    ``@graph`` passes them into its body), not as ``Ref``s or left unset."""
    out = {}
    for name, param in (_slot(g, "inputs") or {}).items():
        value = _slot(param, "value")
        if value is not None and type(value).__name__ not in (_REF, _RUN_VALUE, _BOARD_REF):
            out[name] = value
    return out


def _resource_candidates(g: Any, op: Any, choices: Dict[str, List[Any]]) -> Optional[List[Any]]:
    """Every resource *op* may use, when its resource is a parameter of *g*
    typed ``Literal[...]`` (``V2_SYSTEM_PLAN.md`` §9.4): given as a ``Ref`` to
    it, or as the value *g* was built with."""
    given = _slot((_slot(op, "inputs") or {}).get("resource"), "value")
    if type(given).__name__ == _REF and _slot(given, "_source") is g:
        return choices.get(_slot(given, "var"))
    resource = _slot(op, "resource")
    if isinstance(resource, str):
        for name, value in _build_params(g).items():
            if value == resource and name in choices:
                return choices[name]
    return None


def _held(g: Any, root: Path, anchors: Dict[str, int], module: str) -> Dict[str, Any]:
    """A graph held by a node: its inline copy, and ``source``, the
    ``module:qualname`` of the ``@graph`` that built it (none for a graph the
    library made, such as a loop, or one written ``with GraphOp(...)``).
    The nodes of a graph a ``@graph`` built are bound in that function's body,
    so their ``wired_at`` is read there, not in the body that holds them."""
    fn = _slot(g, "_built_by")
    if fn is not None:
        module, anchors = fn.__module__, {}
        try:
            file = inspect.getsourcefile(fn)
            if file:
                anchors = _anchors_for_module(Path(file)).get(fn.__name__, {})
        except TypeError:
            pass
    out = _subgraph(g, root, anchors, module)
    if fn is not None:
        out["source"] = f"{fn.__module__}:{fn.__qualname__}"
    return out


def _auto_show_keys(node: Dict[str, Any], nodes: List[Dict[str, Any]]) -> List[str]:
    """One output that stands for an op nobody described — from the dataflow.

    Candidates are the op's outputs minus its own input names (a key
    that goes in and comes out is plumbing being passed along) and
    minus ``_``-prefixed keys (``__branch_target__``). Ranked by how
    many ops in the graph output that key (the rarer, the more it is
    THIS op's product), then by how many refs pull it from this op,
    then by name. One key: an auto pick is a guess, and two guesses
    read as a statement. Measured on a real flow the guess is right
    about half the time — declare ``show_keys`` where it is wrong.
    """
    outputs = list(node.get("outputs") or [])
    if not outputs:
        return []
    producers: Dict[str, int] = {}
    consumers: Dict[str, int] = {}
    for other in nodes:
        for key in other.get("outputs") or []:
            producers[key] = producers.get(key, 0) + 1
        for inp in other.get("inputs") or []:
            binding = inp.get("binding") or {}
            if binding.get("kind") == "ref" and binding.get("from") == node["id"]:
                key = binding.get("output")
                consumers[key] = consumers.get(key, 0) + 1
    own_inputs = {i["name"] for i in (node.get("inputs") or [])}
    candidates = [k for k in outputs if k not in own_inputs and not k.startswith("_")]
    pool = candidates or [k for k in outputs if not k.startswith("_")] or outputs
    ranked = sorted(pool, key=lambda k: (producers.get(k, 0), -consumers.get(k, 0), k))
    return [ranked[0]]


def _loop_of(op: Any) -> Optional[Dict[str, Any]]:
    """Loop metadata, if this node is one. Three kinds render differently."""
    mode = _slot(op, "_loop_mode")
    config = _slot(op, "_loop_config")
    if mode is None and config is None:
        return None
    return {
        "mode": mode or "classic",
        "synthetic": bool(_slot(op, "_synthetic", False)),
        # Cycle rewriting DELETES back-edges from _edges, so this is the only
        # record of what the author actually wrote.
        "back_edges": [list(e) for e in (_slot(op, "_back_edges") or [])],
        "until": _json_safe(_slot(config, "until")) if config is not None else None,
        "max_iterations": _slot(config, "max_iterations") if config is not None else None,
    }


def edge_id(src: str, dst: str, route: Optional[int] = None) -> str:
    """A stable edge id: the pair, plus the route index for a branch route."""
    return f"{src}->{dst}" if route is None else f"{src}->{dst}#{route}"


def _expand_branch_edges(
    edges: List[Dict[str, Any]], nodes: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Give every edge an ``id``; split a branch's edge into one per route.

    operonx keeps one edge per (source, target) pair, so a branch whose
    three conditions all route to the same op has ONE edge in ``_edges``
    and the canvas could draw only one wire. Each route is its own
    decision, so each becomes its own edge: same pair, its own ``id``,
    ``route`` index, ``label`` (the condition) and ``kind: "branch"``.
    Only pairs the engine actually wired are expanded — nothing is
    invented — and every non-branch edge passes through as it was.
    """
    routes_of = {n["name"]: n.get("routes") or [] for n in nodes if n.get("routes")}
    out: List[Dict[str, Any]] = []
    for e in edges:
        routes = routes_of.get(e["from"]) or []
        hits = [i for i, r in enumerate(routes) if r.get("target") == e["to"]]
        if not hits:
            out.append({**e, "id": edge_id(e["from"], e["to"])})
            continue
        for i in hits:
            out.append(
                {
                    **e,
                    "id": edge_id(e["from"], e["to"], i),
                    "kind": "branch",
                    "route": i,
                    "label": routes[i].get("condition"),
                }
            )
    return out


def _subgraph(g: Any, root: Path, anchors: Dict[str, int], module: str) -> Dict[str, Any]:
    nodes, loops = [], {}
    choices = _literal_params(g)
    for name, op in (_slot(g, "_ops") or {}).items():
        nodes.append(_node(op, root, anchors, module))
        if choices:
            candidates = _resource_candidates(g, op, choices)
            if candidates:
                nodes[-1]["resource_candidates"] = candidates
        loop = _loop_of(op)
        if loop is not None:
            loops[op.full_name] = loop
    edges = [
        {
            "from": edge.from_node,
            "to": edge.to_node,
            "type": edge.type,
            "soft": bool(edge.soft),
            "origin": _edge_origin(edge),
        }
        for edge in (_slot(g, "_edges") or {}).values()
    ]
    # An op both after a block and its on_error handler is one edge in `_edges`; the
    # picture draws both, the error edge as any other.
    edges += [
        {
            "from": edge.from_node,
            "to": edge.to_node,
            "type": "error",
            "soft": False,
            "origin": _edge_origin(edge),
        }
        for edge in (_slot(g, "_edges") or {}).values()
        if getattr(edge, "also_error", False)
    ]
    edges = _expand_branch_edges(edges, nodes)
    for node in nodes:
        if not node["show_keys"] and not node.get("serve_role"):
            node["show_keys"] = _auto_show_keys(node, nodes)
    out: Dict[str, Any] = {
        "nodes": nodes,
        "edges": edges,
        "entries": list(_slot(g, "entries") or []),
        "exits": list(_slot(g, "exits") or []),
        # `END >> op` (operonx 1.20): the op the runtime calls once after the
        # run, however it ended. Drawn after the END terminal, wired from it.
        "finals": list(_slot(g, "_finals") or []),
    }
    # The author's `member["x"] >> PARENT["y"]` writes — the only edges
    # that genuinely OVERRIDE another op's variable. GraphOp keeps them
    # in _out_vars as {op_name: {src_var: dest_var}}; without this the
    # viewer cannot tell an export from an ordinary downstream pull.
    exports = []
    for op_name, mapping in (_slot(g, "_out_vars") or {}).items():
        for src_var, dest_var in (mapping or {}).items():
            exports.append({"from": op_name.split(".")[-1], "output": src_var, "as": dest_var})
    if exports:
        out["exports"] = exports
    if loops:
        out["loops"] = loops
    rewritten = _slot(g, "_rewritten_from")
    if rewritten:
        out["rewritten_from"] = _json_safe(rewritten)
    return out


# ── building ─────────────────────────────────────────────────────────────


def build_entry(spec: GraphSpec, root: Path) -> Any:
    """Resolve and build one declared graph.

    An entry is a module-level ``@graph``: ``bind`` fixes some of its
    parameters (a variant), every other parameter is a runtime input port,
    wired here to ``PARENT``. A bound plain function (a graph factory) is
    refused, per operonx guide 05.

    The instance is renamed to the manifest label *before* building.
    ``auto_name`` reads the caller's frame, so without this the graph would
    be named after a local variable in this function.
    """
    from operonx.core import PARENT

    target = spec.resolve(root)
    built = _built_graph(target) if spec.obj is not None else None
    if built is not None:
        # Already constructed (a job's `graph=score_call(item=PARENT, …)`):
        # calling it again would *run* it. It is drawn as it is.
        if not built._adj:
            built.build()
        return built
    bound: Dict[str, Any] = {}
    if spec.bind and spec.obj is not None:
        # Handed over by the application: the values are the objects.
        bound = dict(spec.bind)
    elif spec.bind:
        # Each bound reference is used **as-is**, never called. An earlier
        # draft called a zero-argument provider, which is ambiguous the
        # moment a dependency is itself a callable: callbot's
        # `build_mock_chat_pipeline(agent, sink_op)` takes an op *as a
        # value*, and calling it would inject the wrong thing entirely.
        # Projects that need construction expose a module-level instance,
        # which is what callbot already does (`agents.ahamove_hr:AGENT`).
        bound = spec.resolve_bind(root)
        # A @graph takes them as its own parameters: the decorator passes
        # a static value into the body as-is (operonx ≥ 1.7.2), and the
        # rest stay runtime inputs wired to PARENT below.

    if spec.obj is None and not getattr(target, "_operonx_graph", False):
        raise ExtractError(
            f"graph '{spec.name}': {spec.entry} is a plain function, not a @graph; a graph is "
            "defined at module level and its settings are its own parameters, never a "
            "function that builds one (operonx guide 05, lint C7)"
        )
    try:
        params = list(inspect.signature(target).parameters)
    except (TypeError, ValueError) as exc:
        raise ExtractError(f"graph '{spec.name}': entry is not callable — {exc}") from exc
    unknown = set(bound) - set(params)
    if unknown:
        raise ExtractError(
            f"graph '{spec.name}': no parameter {sorted(unknown)}; it takes {params}"
        )

    try:
        instance = target(**{p: PARENT[p] for p in params if p not in bound}, **bound)
    except Exception as exc:  # noqa: BLE001
        raise ExtractError(f"graph '{spec.name}': construction raised {exc!r}") from exc

    instance.name = spec.name
    instance.build()
    return instance


def extract_graph(
    spec: GraphSpec, root: Path, anchors: Dict[str, Dict[str, Dict[str, int]]]
) -> Dict[str, Any]:
    """Build one declared graph and serialise it."""
    instance = build_entry(spec, root)
    module, _, attr = spec.entry.rpartition(":")
    by_graph = anchors.get(module, {})
    # The @graph function name, not the manifest label — the label is ours.
    fn_anchors = by_graph.get(attr, {})
    out = {"name": spec.name, "entry": spec.entry, "inputs": _json_safe(spec.inputs)}
    # What the flow is for: the first paragraph of its @graph function's
    # docstring. A flow nobody described has none, and says so by absence.
    try:
        source = spec.resolve(root)
        if _built_graph(source) is not None:  # its @graph function holds the description
            source = _import(spec.entry, f"graph '{spec.name}' entry", root, spec.src)
        doc = (inspect.getdoc(source) or "").split("\n\n")[0]
    except Exception:  # noqa: BLE001 — a description is never worth failing the extract for
        doc = ""
    if doc.strip():
        out["description"] = " ".join(doc.split())
    # The build parameters it was drawn with (V2_SYSTEM_PLAN.md §9.2): a
    # variant's binding, an ExecOp's params=. None: its shape takes none.
    params = _build_params(instance)
    if params:
        out["params"] = _json_safe(params)
    out.update(_subgraph(instance, root, fn_anchors, module))
    return out


def extract_stores(
    manifest: Manifest,
    graphs: List[Dict[str, Any]],
    used: Sequence[Tuple[Dict[str, str], Any]] = (),
) -> List[Dict[str, Any]]:
    """The project's stores: every name an op reads or writes, with who
    does, and its description when ``operonx.toml`` gives one::

        [stores.inbox]
        description = "News items waiting for the CIO."

    A store is one name across the project, so a flow that writes it and a
    flow that reads it are seen to work together, though neither calls the
    other. A store described and used by no op is listed with no users.

    ``used`` is what the project declares it reaches outside any graph
    (``uses=`` on an entry or on the ``@operon``, :func:`_used`): each named
    operation counts as a reader or writer of the stores it touches, its caller
    the entry (``{"entry": path, "op": name}``) or the project
    (``{"operon": path, "op": name}``)."""
    described: Dict[str, str] = {}
    source = getattr(manifest, "source", None) or Path(manifest.root) / "operonx.toml"
    if source and Path(source).is_file():
        try:  # the module's tomllib: tomli on 3.10, where `import tomllib` fails
            table = tomllib.loads(Path(source).read_text(encoding="utf-8")).get("stores") or {}
            if isinstance(table, dict):
                described = {
                    str(k): " ".join(str((v or {}).get("description") or "").split())
                    for k, v in table.items()
                    if isinstance(v, dict)
                }
        except Exception:  # noqa: BLE001 — the manifest already parsed; a bad [stores] costs its text only
            described = {}
    # A `Store` declared in the project's code says what it is itself.
    found = stores_declared(manifest.root)["stores"]
    for d in found:
        if d["description"] or d["name"] not in described:
            described[d["name"]] = d["description"]
    stores: Dict[str, Dict[str, Any]] = {
        name: {"name": name, "description": text, "readers": [], "writers": []}
        for name, text in described.items()
    }
    # operonx 2: a store declared with its resource names it, and its tables
    for d in found:
        for key in ("resource", "tables", "kind"):
            if key in d:
                stores[d["name"]][key] = d[key]

    def walk(who: Dict[str, str], nodes: List[Dict[str, Any]]) -> None:
        for node in nodes:
            for key, side in (("reads", "readers"), ("writes", "writers")):
                for name in node.get(key) or ():
                    entry = stores.setdefault(
                        name, {"name": name, "description": "", "readers": [], "writers": []}
                    )
                    entry[side].append({**who, "op": node.get("id") or node.get("name")})
            inner = node.get("graph")
            if isinstance(inner, dict):
                walk(who, inner.get("nodes") or [])

    for g in graphs:
        walk({"graph": str(g.get("name"))}, g.get("nodes") or [])
    for jobs, runs, nodes in _job_nodes(manifest, {str(g.get("entry")) for g in graphs}):
        walk({"job": jobs[0], "jobs": jobs, "runs": runs}, nodes)
    # what `uses=` names: read as a node's function is (`touched_by`), the declarer its caller
    for who, obj in used:
        try:
            touched = touched_by(obj, manifest.root)
        except Exception:  # noqa: BLE001 — a function that cannot be read costs its threads only
            continue
        node: Dict[str, Any] = {"id": _use_name(obj)}
        for _kind, name, how in touched:
            if how in ("reads", "writes"):
                node.setdefault(how, []).append(name)
        walk(who, [node])
    return [stores[name] for name in sorted(stores)]


def _use_name(obj: Any) -> str:
    """A ``uses=`` item by name: an entry's path as given, a function as ``module:qualname``."""
    if isinstance(obj, str):
        return obj
    from operonx.app.declare import ref_name

    return ref_name(obj)


def _used(app: Any) -> List[Tuple[Dict[str, str], Any]]:
    """What a project declares it reaches outside any graph (``uses=``), each with who
    declares it: ``({"entry": path}, obj)`` for a service's, ``({"operon": path}, obj)``
    for the ``@operon``'s own (its middleware's). Nothing for a project without a tree."""
    from operonx.app.manifest import ServeSpec

    tree = getattr(app, "tree", None)
    if tree is None:
        return []
    out: List[Tuple[Dict[str, str], Any]] = []
    for e in tree.entries:
        if isinstance(e.obj, ServeSpec):
            out += [({"entry": e.path}, u) for u in e.obj.options.get("uses") or []]
    out += [({"operon": tree.root.path}, u) for u in tree.uses or []]
    return out


def extract_zones(manifest: Manifest, graphs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The project's zones: the groups of flows its ``operonx.toml`` names.

    ``[zones]`` holds one line per zone, the flows it has as names or patterns
    (``*`` and ``?``), read against a flow's name with or without its ``_flow``::

        [zones]
        workbench = ["golden_*", "hotfix_*", "cards"]

    A flow is in the first zone that names it, in the file's order; a flow no
    zone names is in none. Nothing is guessed from folders: without ``[zones]``
    there are no zones, and a picture draws every flow on its own.
    """
    import fnmatch

    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        import tomli as tomllib  # type: ignore[no-redef]

    try:
        raw = tomllib.loads((Path(manifest.root) / "operonx.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    declared_zones = raw.get("zones")
    if not isinstance(declared_zones, dict):
        return []
    names = [str(g.get("name")) for g in graphs]
    taken: set = set()
    zones: List[Dict[str, Any]] = []
    for zone, patterns in declared_zones.items():
        if isinstance(patterns, str):
            patterns = [patterns]
        if not isinstance(patterns, list):
            continue
        flows = []
        for name in names:
            if name in taken:
                continue
            bare = name[: -len("_flow")] if name.endswith("_flow") else name
            if any(
                fnmatch.fnmatchcase(name, str(p)) or fnmatch.fnmatchcase(bare, str(p))
                for p in patterns
            ):
                flows.append(name)
                taken.add(name)
        zones.append({"name": str(zone), "flows": flows})
    return zones


def extract_outside(manifest: Manifest, graphs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What the project reaches outside itself (``Outside``): each with its
    description and the ops that call it, as ``extract_stores`` lists a store's users."""
    things: Dict[str, Dict[str, Any]] = {
        d["name"]: {
            "name": d["name"],
            "description": d["description"],
            "callers": [],
            **({"resource": d["resource"]} if "resource" in d else {}),
        }
        for d in stores_declared(manifest.root)["outside"]
    }

    def walk(who: Dict[str, str], nodes: List[Dict[str, Any]]) -> None:
        for node in nodes:
            for name in node.get("calls") or ():
                entry = things.setdefault(name, {"name": name, "description": "", "callers": []})
                entry["callers"].append({**who, "op": node.get("id") or node.get("name")})
            inner = node.get("graph")
            if isinstance(inner, dict):
                walk(who, inner.get("nodes") or [])

    for g in graphs:
        walk({"graph": str(g.get("name"))}, g.get("nodes") or [])
    for jobs, runs, nodes in _job_nodes(manifest, {str(g.get("entry")) for g in graphs}):
        walk({"job": jobs[0], "jobs": jobs, "runs": runs}, nodes)
    return [things[name] for name in sorted(things)]


def _job_nodes(manifest: Manifest, drawn: set) -> List[Tuple[List[str], str, List[Dict[str, Any]]]]:
    """The ops of each job graph that is not one of the drawn flows, with
    the jobs that run it: a job that seeds a store (an ingest, a backfill)
    is that store's writer, and its graph is in no service. Jobs that run
    the same graph are one entry. A job that cannot be built is left out."""
    if not manifest.app:
        return []
    try:
        from operonx.app import Application

        jobs = list(Application.load(manifest.root / "operonx.toml").jobs)
    except Exception:  # noqa: BLE001 — no application layer, no jobs
        return []
    by_entry: Dict[str, Tuple[List[str], str, List[Dict[str, Any]]]] = {}

    def leaves(job: Any) -> List[Any]:
        """A job of steps is its steps' graphs, each a job of its own."""
        steps = getattr(job, "steps", None)
        return [leaf for step in steps for leaf in leaves(step)] if steps else [job]

    for job in jobs:
        for leaf in leaves(job):
            fn = getattr(leaf, "graph", None)
            label = getattr(fn, "__name__", None) or getattr(fn, "name", None)
            if fn is None or not label:
                continue
            entry = f"{getattr(fn, '__module__', '')}:{label}"
            if entry in drawn or any(str(d).endswith(f":{label}") for d in drawn):
                continue
            if entry in by_entry:
                if str(job.name) not in by_entry[entry][0]:
                    by_entry[entry][0].append(str(job.name))
                continue
            try:
                if getattr(fn, "_operonx_graph", False):
                    spec = GraphSpec(
                        name=str(job.name),
                        entry=entry,
                        bind={},
                        inputs={},
                        src=manifest.src,
                        obj=fn,
                    )
                    nodes = extract_graph(spec, manifest.root, {}).get("nodes") or []
                elif _slot(fn, "_ops") is not None:
                    # a graph already made (a job handed an instance): read as it stands. Calling
                    # it would RUN it — it is an op, not a @graph function.
                    nodes = _subgraph(fn, manifest.root, {}, "").get("nodes") or []
                else:
                    continue
                by_entry[entry] = ([str(job.name)], str(label), nodes)
            except Exception:  # noqa: BLE001
                continue
    return list(by_entry.values())


# ── resources and env ────────────────────────────────────────────────────


def _scan_env(text: str) -> Tuple[List[str], Dict[str, str]]:
    from operonx.core.registry.storage.yaml import env_refs

    required, optional = set(), {}

    def scan(part: str) -> None:
        for ref in env_refs(part):
            if not _ENV_NAME.fullmatch(ref.name):
                continue
            if ref.default is None:
                # ``${VAR}`` has no colon: it must be set
                required.add(ref.name)
            else:
                # ``${VAR:}`` has one: an empty default is still a default. Its own
                # references (``${A:${B:x}/y}``) are read by the same rule.
                optional[ref.name] = ref.default
                scan(ref.default)

    scan(text)
    return sorted(required), dict(sorted(optional.items()))


def _parse_resources(text: str) -> Tuple[List[str], str]:
    """Top-level keys, and the live content to scan for env variables.

    Parsed as YAML rather than scanned line by line. A commented-out block
    looks exactly like a declaration to a scanner — ex16 has both a live
    ``doc:corpus`` and a commented one — and it would equally report
    the ``${PG_DSN}`` inside that dead block as a required variable. Telling
    someone to set a variable nothing reads is the same class of lie as the
    install hints in S12.

    Returns the keys and a re-serialised copy of the parsed document, so the
    env scan sees only what survives parsing. ``pyyaml`` is a base operonx
    dependency, so this costs nothing.
    """
    try:
        import yaml

        loaded = yaml.safe_load(text)
        if isinstance(loaded, dict):
            return [str(k) for k in loaded], yaml.safe_dump(loaded, default_flow_style=False)
    except Exception:  # noqa: BLE001 - malformed file, fall back below
        pass
    # Unparseable: report no keys rather than guessing, but still scan the
    # raw text so a broken file does not silently hide its env contract.
    return [], text


_SECRET_FIELD = re.compile(r"key|token|secret|password|credential", re.IGNORECASE)
# ``api_key_header: X-API-Key`` names a header, it does not hold one —
# fields ABOUT a secret are not the secret
_SECRET_EXEMPT = re.compile(r"header|name|path|file|url|id$", re.IGNORECASE)
_PLACEHOLDER_ONLY = re.compile(r"^\s*\$\{[A-Za-z_][A-Za-z0-9_]*(?::[^}]*)?\}\s*$")


def _resource_fields(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Every scalar field of one declared resource, VERBATIM.

    The declaration is what the viewer shows — ``${VAR:default}`` and all,
    so the reader sees exactly which env knob each field hangs on. The
    one exception: a secret-named field whose value is NOT purely an env
    placeholder is a hardcoded credential, and it leaves as ``•••``.
    """
    fields: Dict[str, Any] = {}
    for key, value in entry.items():
        if key is True:  # YAML 1.1 reads a bare ``on:`` key as true
            key = "on"
        if isinstance(value, str):
            secretish = _SECRET_FIELD.search(str(key)) and not _SECRET_EXEMPT.search(str(key))
            if secretish and not _PLACEHOLDER_ONLY.match(value):
                fields[key] = "•••"
            else:
                fields[key] = value
        elif isinstance(value, (int, float, bool)):
            fields[key] = value
    return fields


def _describe(op: Any, code_fn: Any) -> str:
    """One paragraph for the op: an explicit ``description=`` wins, else
    the first paragraph of the function's docstring (a FuncOp) or of the
    op class's (TTSOp, a classifier). A FuncOp's own ``description`` is
    the docstring's first LINE, so when the docstring continues that
    line the paragraph is used instead. The generic container classes
    describe nothing about this graph, so they are skipped — a GraphOp
    is described by ``description=`` at the call site."""
    import inspect

    explicit = " ".join(str(_slot(op, "description") or "").split())
    doc = ""
    for target in (code_fn, type(op)):
        if target is None:
            continue
        if inspect.isclass(target) and target.__module__.startswith("operonx."):
            continue
        text = (inspect.getdoc(target) or "").strip()
        if text:
            doc = " ".join(text.split("\n\n", 1)[0].split())
            break
    if doc and (not explicit or doc.startswith(explicit)):
        return doc[:400]
    return explicit[:400]


def extract_resources(manifest: Manifest) -> Dict[str, Any]:
    """Declared resource keys, per-resource details, and the env contract.

    Details carry only what a viewer may show: scalar fields with env
    defaults resolved, secret-named fields dropped. An op's ``resource``
    attribute names a SECOND-level entry (``llm.inhouse`` → "inhouse"),
    so details are indexed by both levels — category and name.
    """
    keys: List[str] = []
    required: List[str] = []
    optional: Dict[str, str] = {}
    details: Dict[str, Any] = {}
    for path in manifest.resources.files(manifest.root):
        text = path.read_text(encoding="utf-8")
        found, live = _parse_resources(text)
        keys.extend(found)
        req, opt = _scan_env(live)
        required.extend(req)
        optional.update(opt)
        try:
            import yaml

            loaded = yaml.safe_load(text)
        except Exception:  # noqa: BLE001 - malformed file already handled above
            loaded = None
        if isinstance(loaded, dict):
            for category, group in loaded.items():
                if not isinstance(group, dict):
                    continue
                named = {k: v for k, v in group.items() if isinstance(v, dict)}
                for name, entry in named.items():
                    details[str(name)] = {"category": str(category), **_resource_fields(entry)}
                flat = {k: v for k, v in group.items() if not isinstance(v, dict)}
                if flat:
                    details.setdefault(str(category), {"category": str(category)})
                    details[str(category)].update(_resource_fields(flat))
    return {
        "keys": sorted(set(keys)),
        "details": details,
        "env": {"required": sorted(set(required)), "optional": dict(sorted(optional.items()))},
    }


def extract_dependencies(root: Path) -> Dict[str, Any]:
    """The project's declared dependencies, from its ``pyproject.toml``.

    Declarations only — never a resolved lockfile and never what happens to
    be installed. Those are machine state; the IR stays a function of the
    source so two extractions of the same commit agree byte for byte.
    """
    path = root / "pyproject.toml"
    if not path.exists():
        return {"declared": False}
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError:
        return {"declared": False, "error": "pyproject.toml is not valid TOML"}

    project = raw.get("project") or {}
    extras = project.get("optional-dependencies") or {}
    return {
        "declared": True,
        "name": project.get("name"),
        "requires_python": project.get("requires-python"),
        "dependencies": sorted(project.get("dependencies") or []),
        "extras": {k: sorted(v) for k, v in sorted(extras.items())},
    }


def extract_application(manifest: Manifest) -> Dict[str, Any]:
    """Services and jobs, as the application layer describes them.

    ``operonx.app.Application.describe()`` is plain data and imports
    nothing from the project, so this is cheap and cannot fail on project
    code. A project on an operonx older than 1.7.1 has no application
    layer: its services are listed the old way and it has no jobs, which is
    true.
    """
    fallback = {
        "application": False,
        "services": [s.as_dict() for s in manifest.serves],
        "jobs": [],
        "system": None,
    }
    try:
        from operonx.app import Application
    except ImportError:
        return fallback
    try:
        app = Application.load(manifest.root / "operonx.toml")
        described = app.describe()
    except Exception as exc:  # noqa: BLE001 — reported, never fatal
        return {**fallback, "error": f"{type(exc).__name__}: {exc}"}
    # Where each job keeps its records: the `Job` object says (operonx 1.17
    # places it under the project root; an older one only when it was set).
    try:
        specs = {
            j.name: str(
                j.records() if hasattr(j, "records") else (getattr(j, "record_dir", "") or "")
            )
            for j in app.jobs
        }
    except Exception:  # noqa: BLE001 — records unknown, jobs still listed
        specs = {}
    jobs = []
    for entry in described["jobs"]:
        rd = specs.get(entry["name"])
        # an eval records under evals/ unless it says otherwise
        record_dir = Path(rd) if rd else Path("evals" if entry.get("kind") == "eval" else "jobs")
        if not record_dir.is_absolute():
            record_dir = manifest.root / record_dir
        jobs.append({**entry, "record_dir": str(record_dir)})
    try:
        system = extract_system(app)
    except Exception as exc:  # noqa: BLE001 — reported, never fatal
        system = {"error": f"{type(exc).__name__}: {exc}"}
    try:
        used = _used(app)
    except Exception:  # noqa: BLE001 — the stores keep their graphs' readers and writers
        used = []
    return {
        "application": True,
        "services": described["services"],
        "jobs": jobs,
        "system": system,
        # not in the IR: the objects `uses=` names, for the stores' readers and writers
        "used": used,
    }


def extract_system(app: Any) -> Dict[str, Any]:
    """The system zoom (``V2_SYSTEM_PLAN.md`` §2.5): the project's entries
    and zones, each entry with its address, its graph, its steps, its clock,
    its startup hooks and what it ``uses``. From the tree when the project is
    an ``@operon``; an ``Application`` is one zone, the project itself."""
    from operonx.app.declare import ref_name
    from operonx.app.manifest import ServeSpec

    tree = app.tree
    if tree is not None:
        root = tree.root
        listed = [(e.obj, e.zone.path, e.path) for e in tree.entries]
        zones: List[Dict[str, Any]] = []
        todo = list(root.zones)
        while todo:
            z = todo.pop(0)
            zones.append(
                {
                    "name": z.name,
                    "path": z.path,
                    "parent": z.parent.path if z.parent else None,
                    "source": z.source,
                    "description": z.description,
                }
            )
            todo = list(z.zones) + todo
        name, source = root.path, root.source
    else:
        name, source, zones = app.name, None, []
        listed = [(s, name, f"{name}/{s.name}") for s in app.services if not s.options.get("job")]
        listed += [(j, name, f"{name}/{j.name}") for j in app._jobs.values()]
    paths = {id(obj): path for obj, _zone, path in listed}

    def graph_of(value: Any) -> Optional[str]:
        if value is None or value == "":
            return None
        inner = _built_graph(value)
        if inner is not None:
            fn = _slot(inner, "_built_by")
            return f"{fn.__module__}:{fn.__qualname__}" if fn is not None else inner.name
        return ref_name(value)

    def named(value: Any) -> str:
        return paths.get(id(value)) or ref_name(value)

    def step_of(value: Any) -> Dict[str, Any]:
        """A job's step: its label, what it is, the entry it names (a step that is an
        entry of its own) and the graph it runs (``graph_name`` is filled by
        :func:`extract_project`, which holds the graphs)."""
        from operonx.app.evals.job import Eval

        entry = paths.get(id(value))
        if entry is not None:
            kind = "entry"
        else:
            kind = "eval" if isinstance(value, Eval) else "job"
        runs = getattr(value, "graph", None) if getattr(value, "steps", None) is None else None
        return {
            "label": named(value),
            "kind": kind,
            "entry": entry,
            "graph": graph_of(runs),
            "graph_name": None,
        }

    entries = []
    for obj, zone, path in listed:
        if isinstance(obj, ServeSpec):
            entries.append(
                {
                    "name": obj.name,
                    "path": path,
                    "zone": zone,
                    "kind": "service",
                    "trigger": obj.kind,
                    "graph": graph_of(obj.graph),
                    "app": ref_name(obj.app) if obj.app is not None else None,
                    "steps": [],
                    "schedule": None,
                    "on_startup": [ref_name(h) for h in obj.on_startup],
                    "uses": [named(u) for u in obj.options.get("uses") or []],
                    # its graph's build parameters, one binding per variant
                    "params": None,
                    "variants": _json_safe(dict(obj.variants)) if obj.variants else None,
                }
            )
            continue
        clock = None
        if obj.schedule is not None:
            clock = {**obj.schedule.options, "port": obj.schedule.port}
        entries.append(
            {
                "name": obj.name,
                "path": path,
                "zone": zone,
                "kind": "job",
                "trigger": "schedule" if clock else None,
                "graph": graph_of(obj.graph) if obj.steps is None else None,
                "app": None,
                "steps": [step_of(s) for s in obj.steps or []],
                "schedule": clock,
                "on_startup": [],
                "uses": [],
                # the build parameters its ExecOp passes: JobOp(graph=ExecOp(g, params=...))
                "params": _json_safe(_slot(obj.graph, "_params")) or None
                if obj.steps is None
                else None,
                "variants": None,
            }
        )
    # the threads of the picture its blocks state (§3): a queue's publishers, consumers and
    # the jobs that drain it
    built = [(entry, obj, _entry_graph(obj)) for entry, (obj, _z, _p) in zip(entries, listed)]
    for entry, obj, graph in built:
        entry["items"] = _items_of(obj)
        entry["queues"] = _queue_blocks(graph)
        # and the job records it reads (`runs:<job>`): a step reading the step before it
        entry["runs"] = _runs_blocks(obj, graph, named)
    return {
        "name": name,
        "source": source,
        "zones": zones,
        "entries": entries,
        "queues": _queues(built),
        "runs": _runs(entries),
        # what the project's middleware and hooks reach outside any graph (`@operon(uses=)`)
        "uses": [named(u) for u in (tree.uses if tree is not None else [])],
    }


def _entry_graph(obj: Any) -> Any:
    """The ``GraphOp`` an entry runs: as handed over, or its ``@graph`` built with every
    parameter unset (as a job builds it). ``None`` for steps, an ``asgi`` app, or a graph
    that cannot be built here."""
    value = getattr(obj, "graph", None)
    if value is None or getattr(obj, "steps", None):
        return None
    built = _built_graph(value)
    if built is not None:
        return built
    if callable(value) and getattr(value, "_operonx_graph", False):
        try:
            params = {p: None for p in inspect.signature(value).parameters}
            return value.configure(name=value.__name__)(**params)  # `name` may be a parameter
        except Exception:  # noqa: BLE001 — a graph that cannot be built costs its threads only
            return None
    return None


def _ops_in(graph: Any) -> List[Any]:
    """Every op of *graph*, the graphs it holds included, depth first."""
    out: List[Any] = []
    todo = list((_slot(graph, "_ops") or {}).values())
    while todo:
        op = todo.pop(0)
        out.append(op)
        inner = _slot(op, "_ops")
        if isinstance(inner, dict):
            todo = list(inner.values()) + todo
    return out


def _queue_blocks(graph: Any) -> List[Dict[str, Any]]:
    """The ``queue`` blocks of an entry's graph: ``{queue, resource, verb, op}`` each."""
    if graph is None:
        return []
    return [
        {
            "queue": op.queue.name,
            "resource": op.resource,
            "verb": op.verb,
            "op": op.full_name,
        }
        for op in _ops_in(graph)
        if _slot(op, "kind") == "queue" and _slot(op, "queue") is not None
    ]


def _runs_blocks(obj: Any, graph: Any, named: Any) -> List[Dict[str, Any]]:
    """The reads of a job's record (``RunsOp``, ``runs:<job>``) in an entry's graph and in its
    steps' graphs: ``{job, resource, step, op}`` each, ``step`` naming the step that reads
    (``None`` for the entry's own graph)."""
    found = [(None, graph)]
    found += [(named(s), _entry_graph(s)) for s in getattr(obj, "steps", None) or []]
    return [
        {"job": op.job, "resource": op.resource, "step": step, "op": op.full_name}
        for step, g in found
        if g is not None
        for op in _ops_in(g)
        if type(op).__name__ == "RunsOp" and isinstance(_slot(op, "job"), str)
    ]


def _runs(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each job record an entry reads, with who reads it: the thread "this step reads the
    record of that job"."""
    found: Dict[str, Dict[str, Any]] = {}
    for entry in entries:
        for read in entry["runs"]:
            record = found.setdefault(
                read["job"], {"job": read["job"], "resource": read["resource"], "read_by": []}
            )
            record["read_by"].append(
                {"entry": entry["path"], "step": read["step"], "op": read["op"]}
            )
    return list(found.values())


def _items_of(obj: Any) -> Optional[Dict[str, Any]]:
    """A job's ``items=`` when it is a source the picture draws: a queue (``{queue,
    resource}``). ``None`` otherwise."""
    from operonx.stores import Queue

    items = getattr(obj, "items", None)
    if isinstance(items, Queue):
        return {"queue": items.name, "resource": items.resource}
    return None


def _queues(built: List[Tuple[Dict[str, Any], Any, Any]]) -> List[Dict[str, Any]]:
    """Each queue the entries touch: who publishes to it, who consumes from it inside a run,
    and which jobs drain it. A publisher and a drainer of one queue are the thread
    "this graph hands work to that job"."""
    from operonx.stores import Queue

    found: Dict[str, Dict[str, Any]] = {}

    def queue(q: Any) -> Dict[str, Any]:
        return found.setdefault(
            q.name,
            {
                "name": q.name,
                "resource": q.resource,
                "description": q.description,
                "publishers": [],
                "consumers": [],
                "drained_by": [],
            },
        )

    for entry, obj, graph in built:
        for op in _ops_in(graph) if graph is not None else []:
            if _slot(op, "kind") != "queue" or not isinstance(_slot(op, "queue"), Queue):
                continue
            side = "publishers" if op.verb == "publish" else "consumers"
            queue(op.queue)[side].append({"entry": entry["path"], "op": op.full_name})
        items = getattr(obj, "items", None)
        if isinstance(items, Queue):
            queue(items)["drained_by"].append(entry["path"])
    return list(found.values())


def graph_specs(manifest: Manifest) -> List[GraphSpec]:
    """The graphs to draw. From the file when it declares them; from the
    application object when ``[project] app`` points at one — its
    ``graphs`` carry the objects, so nothing is re-parsed and nothing can
    drift from what production runs. A door's variants are one graph."""
    return [spec for spec, _ in _specs_with_variants(manifest)]


def _built_graph(obj: Any) -> Any:
    """The GraphOp in *obj* when an application handed over a graph already
    built (a job may take one, or an ExecOp around one), else None."""
    from operonx.core import GraphOp

    if isinstance(obj, GraphOp):
        return obj
    from operonx.core import ExecOp

    inner = getattr(obj, "graph", None) if isinstance(obj, ExecOp) else None
    return inner if isinstance(inner, GraphOp) else None


def _graph_function_of(name: str, root: Path) -> Optional[str]:
    """``module:name`` of the project's module-level @graph called *name*,
    among the modules already imported (the application imported it)."""
    import sys

    root = Path(root).resolve()
    found = []
    for mod in list(sys.modules.values()):
        path = getattr(mod, "__file__", None)
        fn = getattr(mod, name, None) if path else None
        if (
            fn is None
            or not getattr(fn, "_operonx_graph", False)
            or getattr(fn, "__module__", None) != mod.__name__
        ):
            continue
        try:
            Path(path).resolve().relative_to(root)
        except ValueError:
            continue
        found.append(f"{mod.__name__}:{name}")
    return found[0] if len(found) == 1 else None


def _specs_with_variants(manifest: Manifest) -> List[Tuple[GraphSpec, List[Tuple[str, GraphSpec]]]]:
    """Each graph to draw, with its variants as ``(name, bound spec)``.

    The application lists a door with variants once per variant
    (``pages_flow[dashboard]``, ``pages_flow[overview]`` …): the same graph,
    each copy with one route bound. Drawn that way a project of 14 flows
    shows 67, and the IR carries every copy. Here a door is ONE graph,
    named as its runs are (``pages_flow``), built unbound so its switch
    shows every route as the condition it is; the variants stay listed.
    A parameter some variant binds is a build parameter: the unbound build
    gives it the graph function's default when it has one (a Python ``if``
    on it takes that branch); one without a default stays a runtime input."""
    if not manifest.app and not manifest.program:
        return [(g, []) for g in manifest.graphs]
    from operonx.app import Application

    app = Application.load(manifest.root / "operonx.toml")
    app.bootstrap()
    seen = {g.name for g in manifest.graphs}
    out: List[Tuple[GraphSpec, List[Tuple[str, GraphSpec]]]] = [(g, []) for g in manifest.graphs]
    doors: Dict[str, List[Tuple[str, GraphSpec]]] = {}
    for ref in app.graphs:
        name, entry, obj = ref.name, ref.entry, ref.graph
        built = _built_graph(obj)
        if built is not None:
            # A graph handed over built is written down as `GraphOp('score_call')`:
            # it is named after itself, and its source is its @graph function.
            obj, name = built, built.name or name
            entry = _graph_function_of(name, manifest.root) or name
            if name in seen:
                continue
        bound = GraphSpec(
            name=name,
            entry=entry,
            bind=dict(ref.bind),
            inputs={},
            src=manifest.src,
            obj=obj,
        )
        base, bracket, rest = ref.name.partition("[")
        if bracket and rest.endswith("]") and ref.bind:
            if base not in doors:
                doors[base] = []
                if base not in seen:
                    seen.add(base)
                    out.append(
                        (
                            GraphSpec(
                                name=base,
                                entry=ref.entry,
                                bind={},
                                inputs={},
                                src=manifest.src,
                                obj=ref.graph,
                            ),
                            doors[base],
                        )
                    )
            doors[base].append((rest[:-1], bound))
        elif ref.name not in seen:
            seen.add(ref.name)
            out.append((bound, []))
    return [
        (replace(spec, bind=_defaults_of(spec, variants)) if variants else spec, variants)
        for spec, variants in out
    ]


def _without_default(spec: GraphSpec, variants: List[Tuple[str, GraphSpec]]) -> List[str]:
    """The parameters some variant binds that the graph function gives no default."""
    if not variants:
        return []
    return sorted({p for _, v in variants for p in v.bind} - set(spec.bind))


def _defaults_of(spec: GraphSpec, variants: List[Tuple[str, GraphSpec]]) -> Dict[str, Any]:
    """The graph function's default of each parameter a variant binds (those that have one)."""
    try:
        params = inspect.signature(spec.obj).parameters
    except (TypeError, ValueError):
        return {}
    named = {p for _, v in variants for p in v.bind}
    return {
        p: params[p].default
        for p in params
        if p in named and params[p].default is not inspect.Parameter.empty
    }


def _name_step_graphs(system: Optional[Dict[str, Any]], graphs: List[Dict[str, Any]]) -> None:
    """Each step's ``graph_name``: the name of the drawn graph its ``graph`` is, the
    ``entry`` of one of *graphs*; ``None`` when no drawn graph is it."""
    if not system:
        return
    by_entry: Dict[str, str] = {}
    for g in graphs:
        by_entry.setdefault(str(g.get("entry")), str(g.get("name")))
    for entry in system.get("entries") or []:
        for step in entry.get("steps") or []:
            step["graph_name"] = by_entry.get(step["graph"]) if step["graph"] else None


def _collecting_skills() -> ContextManager[Any]:
    """While the project is imported, an agent with a broken skill is built
    all the same and says what is wrong in the skill's ``problems``."""
    try:
        from operonx_agents.skills import collecting
    except ImportError:  # no operonx-agents, or one from before skills
        return nullcontext()
    return collecting()


def extract_project(manifest: Manifest) -> Dict[str, Any]:
    """The whole project as one IR document."""
    with _collecting_skills():
        ir = _extract_project(manifest)
    _place_skills(ir["graphs"], manifest.root.resolve().as_posix() + "/")
    return ir


def _place_skills(value: Any, root: str) -> None:
    """Say where each skill's file is from the project, as every other source
    is: the same document wherever the project is checked out."""
    if isinstance(value, list):
        for v in value:
            _place_skills(v, root)
    elif isinstance(value, dict):
        for skill in _agent_skills(value):
            for at in (skill, *(skill.get("problems") or ())):
                at["file"] = str(at.get("file") or "").removeprefix(root)
        for v in value.values():
            _place_skills(v, root)


def _agent_skills(node: Dict[str, Any]) -> List[Dict[str, Any]]:
    agent = node.get("agent")
    skills = agent.get("skills") if isinstance(agent, dict) else None
    return [s for s in skills if isinstance(s, dict)] if isinstance(skills, list) else []


def _extract_project(manifest: Manifest) -> Dict[str, Any]:
    anchors = collect_anchors(manifest.root, manifest.src)
    application = extract_application(manifest)
    graphs = []
    for spec, variants in _specs_with_variants(manifest):
        try:
            g = extract_graph(spec, manifest.root, anchors)
        except ExtractError as exc:
            lacking = _without_default(spec, variants)
            if not lacking:
                raise
            raise ExtractError(
                f"graph '{spec.name}': it does not build with its variants' parameters left "
                f"open ({exc}). {', '.join(lacking)} {'has' if len(lacking) == 1 else 'have'} "
                "no default: give it a default, the value the picture shows"
            ) from exc
        if variants:
            g["variants"] = [name for name, _ in variants]
        graphs.append(g)
    _name_step_graphs(application["system"], graphs)
    return {
        "ir_version": IR_VERSION,
        "project": manifest.name,
        "description": manifest.description,
        "graphs": graphs,
        # What puts work into each graph. Declared rather than derived —
        # the hop from a socket handler to `engine.start()` is not an op
        # and cannot be discovered from the graph. Without it a served
        # pipeline renders as beginning from nowhere.
        "serves": [spec.as_dict() for spec in manifest.serves],
        # The application layer's own account of the same, plus the jobs:
        # the three lists the studio shows per project.
        "application": application["application"],
        "services": application["services"],
        "jobs": application["jobs"],
        # The system zoom (IR 2): entries and zones, from the @operon tree.
        "system": application["system"],
        "resources": extract_resources(manifest),
        "stores": extract_stores(manifest, graphs, application.get("used") or ()),
        "outside": extract_outside(manifest, graphs),
        "zones": extract_zones(manifest, graphs),
        "dependencies": extract_dependencies(manifest.root),
    }
