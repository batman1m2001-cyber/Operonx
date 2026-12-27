"""The B rules: a project's blocks, checked against operonx 2's three rules
(``docs/V2_BLOCKS_PLAN.md`` §2). Warnings in 2.0, so a 1.57 project still loads;
``operonx lint --strict`` makes them fail.

Two sources of facts, one per question:

* **The built graph, the IR** (:func:`lint_ir`, run by ``operonx lint --build``,
  which imports the project): the facts about nodes. Every node's kind (B1), the
  transforms and checks (B2), each block's resource (B3), a flow's doors and what
  streams in it (B9), the hot blocks and the edges between them (B10), what a lane
  cannot take back (B11). A finding is
  placed by the node's ``source`` in the IR.
* **The project's source** (:func:`lint_blocks`, run by every ``operonx lint``): what
  only source shows. How a body is written: B2's I/O calls, a store operation that
  runs its query as SQL (B3), B4's fan on an input, B5, B6. How a thing is spelled:
  an op class's removed ``type`` (B1), a ``Store``/``Outside``/``Queue`` declaration
  and its operations (B3), the names B7 reads a role in, an agent's tool list and a
  composite's ``on:`` (B8). The project is never imported here.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple, Union

from operonx.lint.rules import SKIP_DIRS, Finding, _allowed, _is_script, _is_test_file

__all__ = ["lint_blocks", "lint_ir"]

#: The decorators that make a function a block, and the kind each gives.
_BLOCK_DECORATORS = {"op": "transform", "transform": "transform", "check": "check",
                     "trigger": "trigger", "reply": "reply"}  # fmt: skip
_DOOR_KINDS = {"ingress": "trigger", "egress": "reply"}


def _dec(dec: ast.AST) -> Tuple[str, Optional[ast.Call]]:
    """A decorator's name (``op``, ``reads`` for ``@ledger.reads``) and its call."""
    call = dec if isinstance(dec, ast.Call) else None
    f = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(f, ast.Name):
        return f.id, call
    if isinstance(f, ast.Attribute):
        return f.attr, call
    return "", call


def _kwargs(call: Optional[ast.Call]) -> Dict[str, ast.AST]:
    return {k.arg: k.value for k in call.keywords if k.arg} if call is not None else {}


def _const(node: Optional[ast.AST]) -> object:
    return node.value if isinstance(node, ast.Constant) else None


def _call_name(call: ast.Call) -> str:
    f = call.func
    if isinstance(f, ast.Attribute) and f.attr == "of":
        f = f.value
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return ""


@dataclass
class _Block:
    """A function the project made a block of: ``@op``, ``@transform``, ``@check``, a door."""

    name: str
    path: Path
    fn: ast.AST
    kind: str
    line: int


@dataclass
class _Index:
    """The project, by name: its blocks, graphs, plain functions and classes."""

    root: Path
    files: List[Tuple[Path, Path, str, ast.Module]] = field(default_factory=list)
    blocks: Dict[str, _Block] = field(default_factory=dict)
    graphs: Dict[str, Tuple[Path, ast.AST]] = field(default_factory=dict)
    plain: Dict[str, Tuple[Path, ast.AST]] = field(default_factory=dict)
    classes: Dict[str, Tuple[Path, ast.ClassDef]] = field(default_factory=dict)
    #: ``category:name`` → (file, line) of every key the resources files declare.
    resources: Dict[str, Tuple[Path, int]] = field(default_factory=dict)
    has_resources: bool = False
    #: The categories a config class declares static (``_static = True`` beside its
    #: ``_category``): built once from files, so reading one is reading a constant.
    static: Set[str] = field(default_factory=set)
    #: file → its module-level string constants (``CATEGORY = "agent"``).
    consts: Dict[Path, Dict[str, str]] = field(default_factory=dict)
    #: The project's own top-level modules (``agents`` for ``src/agents/ops.py``).
    modules: Set[str] = field(default_factory=set)
    #: ``module.function`` → (file, def) of each module-level plain function, the module
    #: dotted from the project's root (``src/`` left out) and from its source folder.
    funcs: Dict[str, Tuple[Path, ast.AST]] = field(default_factory=dict)
    #: file → its module's dotted name, and whether it is a package's ``__init__``.
    module_of: Dict[Path, Tuple[str, bool]] = field(default_factory=dict)
    #: file → each name it imports → what the name is (``legs`` → ``pkg.legs``).
    targets: Dict[Path, Dict[str, str]] = field(default_factory=dict)


def _block_of(fn: ast.AST, path: Path) -> Optional[_Block]:
    for dec in getattr(fn, "decorator_list", []):
        name, call = _dec(dec)
        if name not in _BLOCK_DECORATORS or isinstance(getattr(dec, "func", dec), ast.Attribute):
            continue
        options = _kwargs(call)
        kind = _BLOCK_DECORATORS[name]
        door = _const(options.get("door"))
        if name == "op" and door in _DOOR_KINDS:
            kind = _DOOR_KINDS[door]  # type: ignore[index]
        return _Block(fn.name, path, fn, kind, dec.lineno)  # type: ignore[attr-defined]
    return None


def _is_graph(fn: ast.AST) -> bool:
    return any(_dec(d)[0] == "graph" for d in getattr(fn, "decorator_list", []))


def _resource_keys(root: Path) -> Iterator[Tuple[str, Path, int]]:
    """Every ``category:name`` a resources file declares, flat or nested, with its line."""
    for path in sorted(root.rglob("resources*.y*ml")):
        if any(p in SKIP_DIRS for p in path.relative_to(root).parts):
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        nested: Optional[str] = None
        child: Optional[int] = None
        for i, line in enumerate(lines, 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            m = re.match(r"^([A-Za-z_][\w-]*):([^\s:#][^\s#]*?)\s*:", line)
            if m:
                nested = None
                yield f"{m.group(1)}:{m.group(2)}", path, i
                continue
            m = re.match(r"^([A-Za-z_][\w-]*):\s*(#.*)?$", line)
            if m:
                nested, child = m.group(1), None
                continue
            if not line[0].isspace():
                nested = None
                continue
            if nested:
                indent = len(line) - len(line.lstrip())
                child = child or indent
                m = re.match(r"^\s+([^\s:#][^\s:#]*)\s*:", line)
                if m and indent == child:
                    yield f"{nested}:{m.group(1)}", path, i


def _index(root: Path, files: Iterable[Path]) -> _Index:
    ix = _Index(root)
    for path in files:
        rel = path.relative_to(root)
        if _is_test_file(rel) or _is_script(rel):
            continue
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except (SyntaxError, UnicodeDecodeError):
            continue  # E00 is reported by the module rules
        ix.files.append((path, rel, source, tree))
        parts = rel.parts[1:] if rel.parts[0] == "src" and len(rel.parts) > 1 else rel.parts
        ix.modules.add(parts[0].removesuffix(".py"))
        dotted = [p.removesuffix(".py") for p in parts]
        package = dotted[-1] == "__init__"
        dotted = dotted[:-1] if package else dotted
        names = [n for n in {".".join(dotted), ".".join(dotted[1:])} if n]
        ix.module_of[path] = (".".join(dotted), package)
        ix.targets[path] = _targets(tree, ".".join(dotted), package)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _plain(node):
                for name in names:
                    ix.funcs.setdefault(f"{name}.{node.name}", (path, node))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                block = _block_of(node, path)
                if block is not None:
                    ix.blocks.setdefault(node.name, block)
                elif _is_graph(node):
                    ix.graphs.setdefault(node.name, (path, node))
                elif all(_dec(d)[0] in _CACHES for d in node.decorator_list):
                    ix.plain.setdefault(node.name, (path, node))  # a helper, cached or not
            elif isinstance(node, ast.ClassDef):
                ix.classes.setdefault(node.name, (path, node))
        ix.consts[path] = _module_consts(tree)
    for path, cls in ix.classes.values():
        category = _static_category(cls, ix.consts.get(path, {}))
        if category:
            ix.static.add(category)
    for key, path, line in _resource_keys(root):
        ix.has_resources = True
        ix.resources.setdefault(key, (path, line))
    return ix


#: Decorators that leave a function a plain helper: what it reads, its caller reads.
_CACHES = {"lru_cache", "cache"}


def _plain(fn: ast.AST) -> bool:
    """A plain helper: no decorator but a cache's."""
    return all(_dec(d)[0] in _CACHES for d in getattr(fn, "decorator_list", []))


def _targets(tree: ast.Module, module: str, package: bool) -> Dict[str, str]:
    """Each name *tree* imports → the dotted thing it is (``import pkg.legs as legs``,
    ``from pkg import legs``, ``from .legs import positions`` in ``pkg/ops.py``)."""
    out: Dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    out[a.asname] = a.name
                else:
                    out[a.name.split(".")[0]] = a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                here = module.split(".") if package else module.split(".")[:-1]
                here = here[: len(here) - (node.level - 1)] if node.level > 1 else here
                base = ".".join([*here, *([node.module] if node.module else [])])
            for a in node.names:
                if a.name != "*":
                    out[a.asname or a.name] = f"{base}.{a.name}" if base else a.name
    return out


def _callee(ix: _Index, call: ast.Call, fn: ast.AST, path: Path) -> Optional[Tuple[Path, ast.AST]]:
    """The project's plain function *call* (in *fn*, in *path*) runs, resolved as Python
    would: a function *fn* defines, one of its own module, or one its module imports, by
    name or through a module (``legs.positions``). A call it cannot resolve is ``None``."""
    f = call.func
    module = ix.module_of.get(path, ("", False))[0]
    targets = ix.targets.get(path, {})
    if isinstance(f, ast.Name):
        bound = _takes(fn) | {
            n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
        }
        if f.id in bound:  # a parameter or a local: whatever it holds is not known here
            return None
        for d in ast.walk(fn):
            if isinstance(d, (ast.FunctionDef, ast.AsyncFunctionDef)) and d is not fn:
                if d.name == f.id and _plain(d):
                    return path, d
        own = f"{module}.{f.id}"
        dotted = own if own in ix.funcs else targets.get(f.id)
    elif isinstance(f, ast.Attribute):
        attrs: List[str] = []
        head: ast.AST = f
        while isinstance(head, ast.Attribute):
            attrs.append(head.attr)
            head = head.value
        if not isinstance(head, ast.Name) or head.id not in targets:
            return None
        dotted = ".".join([targets[head.id], *reversed(attrs)])
    else:
        return None
    return ix.funcs.get(dotted) if dotted else None


def _module_consts(tree: ast.Module) -> Dict[str, str]:
    """The module's top-level ``NAME = "text"`` assignments."""
    out: Dict[str, str] = {}
    for node in tree.body:
        target = node.targets[0] if isinstance(node, ast.Assign) and node.targets else None
        if isinstance(node, ast.AnnAssign):
            target = node.target
        value = _const(getattr(node, "value", None))
        if isinstance(target, ast.Name) and isinstance(value, str):
            out[target.id] = value
    return out


def _static_category(cls: ast.ClassDef, consts: Dict[str, str]) -> Optional[str]:
    """The category a config class declares static: ``_static = True`` beside its
    ``_category`` (a string, or a module constant)."""
    found: Dict[str, object] = {}
    for node in cls.body:
        target = node.target if isinstance(node, ast.AnnAssign) else None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        if isinstance(target, ast.Name) and target.id in ("_category", "_static"):
            value = getattr(node, "value", None)
            if isinstance(value, ast.Name):
                found[target.id] = consts.get(value.id)
            else:
                found[target.id] = _const(value)
    category = found.get("_category")
    return category if found.get("_static") is True and isinstance(category, str) else None


# ── B1: every op has a kind ─────────────────────────────────────────────────


def _b1(ix: _Index) -> Iterator[Finding]:
    """The source half: an op class that spells a removed op ``type``. Whether a
    node has a kind is the IR's (:func:`_ir_b1`)."""
    from operonx.core.kinds import REMOVED_OP_TYPES

    for name, (path, cls) in ix.classes.items():
        bases = [
            b.attr if isinstance(b, ast.Attribute) else getattr(b, "id", "") for b in cls.bases
        ]
        if not any(b.endswith("Op") for b in bases):
            continue
        for stmt in cls.body:
            if isinstance(stmt, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "type" for t in stmt.targets
            ):
                if _const(stmt.value) in REMOVED_OP_TYPES:
                    yield Finding(
                        "B1",
                        path,
                        stmt.lineno,
                        f"{name}: the op type {_const(stmt.value)!r} has no kind in operonx 2: "
                        "set kind_default to one of `operonx blocks`",
                        severity="warning",
                    )


# ── B2: a transform or a check does no I/O ──────────────────────────────────

#: Modules whose use is I/O: a database, the network, a subprocess.
_IO_MODULES = {
    "sqlite3": "a database", "psycopg": "a database", "psycopg2": "a database",
    "asyncpg": "a database", "redis": "a database", "httpx": "the network",
    "requests": "the network", "urllib": "the network", "aiohttp": "the network",
    "socket": "the network", "subprocess": "a subprocess",
}  # fmt: skip
_CLOCK = {("time", "time"), ("time", "time_ns"), ("time", "monotonic"), ("time", "perf_counter"),
          ("datetime", "now"), ("datetime", "utcnow"), ("datetime", "today"), ("date", "today")}  # fmt: skip
_RANDOM = {"random", "randint", "randrange", "choice", "choices", "shuffle", "sample", "uniform"}
_FILE_METHODS = {"read_text", "write_text", "read_bytes", "write_bytes"}


def _imports(tree: ast.AST) -> Dict[str, str]:
    """local name → the top module it comes from (``AsyncClient`` → ``httpx``)."""
    out: Dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out[(a.asname or a.name).split(".")[0]] = a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                out[a.asname or a.name] = node.module.split(".")[0]
    return out


#: What a block that reads the clock or draws randomness does instead: the run gives both.
_RUN_GIVES = {
    "clock": "take a parameter `now`, which the run gives (an aware datetime, once per run)",
    "random": "take a parameter `seed`, which the run gives (an int, once per run), and draw "
    "from random.Random(seed)",
}


def _takes(fn: ast.AST) -> Set[str]:
    """The names of *fn*'s parameters."""
    a = getattr(fn, "args", None)
    if a is None:
        return set()
    return {x.arg for x in [*a.posonlyargs, *a.args, *a.kwonlyargs]}


def _hub_category(key: Optional[ast.AST], consts: Dict[str, str]) -> Optional[str]:
    """The category of a hub key as written: ``"agent:x"``, ``f"agent:{name}"`` or
    ``f"{CATEGORY}:{name}"`` with ``CATEGORY`` a module constant."""
    text = _const(key)
    if isinstance(text, str):
        return text.partition(":")[0] if ":" in text else None
    if not isinstance(key, ast.JoinedStr) or not key.values:
        return None
    head, rest = key.values[0], key.values[1:]
    if isinstance(head, ast.Constant) and isinstance(head.value, str) and ":" in head.value:
        return head.value.partition(":")[0]
    if isinstance(head, ast.FormattedValue) and isinstance(head.value, ast.Name) and rest:
        nxt = rest[0]
        if isinstance(nxt, ast.Constant) and str(nxt.value).startswith(":"):
            return consts.get(head.value.id)
    return None


def _static_reads(fn: ast.AST, static: Set[str], consts: Dict[str, str]) -> Set[int]:
    """``id`` of each call in *fn* that reads a static category from the hub
    (``ResourceHub.instance().get(f"{CATEGORY}:{name}")``), and of its ``instance()``."""
    out: Set[int] = set()
    if not static:
        return out
    for n in ast.walk(fn):
        f = n.func if isinstance(n, ast.Call) else None
        if not (isinstance(f, ast.Attribute) and f.attr == "get" and n.args):
            continue
        if _hub_category(n.args[0], consts) in static:
            out.add(id(n))
            if isinstance(f.value, ast.Call):
                out.add(id(f.value))
    return out


def _io_in(
    fn: ast.AST,
    imports: Dict[str, str],
    block: bool = False,
    static: Set[str] = frozenset(),
    consts: Optional[Dict[str, str]] = None,
) -> Iterator[Tuple[int, str]]:
    """Each I/O *fn*'s own body does: (line, what). A *block* that takes `now` (or `seed`)
    gets it from the run, so a clock read (a draw) in it is the fallback of a call outside a
    run, not flagged. A hub read of a *static* category is reading a constant: not flagged."""
    takes = _takes(fn) if block else set()
    seeded = "seed" in takes or any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "seed"
        for n in ast.walk(fn)
    )
    constant = _static_reads(fn, set(static), consts or {})
    for n in ast.walk(fn):
        if id(n) in constant:
            continue
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""]
            for name in names:
                what = _IO_MODULES.get(name.split(".")[0])
                if what:
                    yield n.lineno, f"imports {name} ({what})"
        if (
            isinstance(n, ast.Attribute)
            and n.attr == "connection"
            and isinstance(n.value, ast.Call)
            and isinstance(n.value.func, ast.Name)
            and n.value.func.id == "run_context"
        ):
            yield n.lineno, "reads the caller's connection (run_context().connection)"
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        if isinstance(f, ast.Name):
            if f.id == "open":
                yield n.lineno, "opens a file"
            elif imports.get(f.id) in _IO_MODULES:
                yield n.lineno, f"calls {f.id}() ({_IO_MODULES[imports[f.id]]})"
            continue
        if not isinstance(f, ast.Attribute):
            continue
        head = f.value
        while isinstance(head, ast.Attribute):
            head = head.value
        base = head.id if isinstance(head, ast.Name) else ""
        owner = f.value.attr if isinstance(f.value, ast.Attribute) else base
        if imports.get(base, base) in _IO_MODULES and base in imports:
            yield n.lineno, f"calls {base}.{f.attr}() ({_IO_MODULES[imports[base]]})"
        elif (owner, f.attr) in _CLOCK:
            if "now" not in takes:
                yield n.lineno, f"reads the clock ({owner}.{f.attr}())"
        elif base == "random" and f.attr in _RANDOM and not seeded:
            yield n.lineno, f"draws unseeded randomness (random.{f.attr}())"
        elif base == "uuid" and f.attr in ("uuid1", "uuid4") and not seeded:
            yield n.lineno, f"draws unseeded randomness (uuid.{f.attr}())"
        elif f.attr in _FILE_METHODS:
            yield n.lineno, f"touches a file (.{f.attr}())"
        elif f.attr == "get" and base in ("hub", "ResourceHub"):
            yield n.lineno, f"reads the hub ({base}.get())"
        elif base == "ResourceHub":
            yield n.lineno, f"reaches the hub (ResourceHub.{f.attr}())"


def _first_io(ix: _Index, fn: ast.AST, path: Path, imports: Dict[Path, Dict[str, str]],
              seen: Set[int], block: bool = True) -> Optional[Tuple[Path, int, str, List[str]]]:  # fmt: skip
    """The first I/O *fn* does, itself or through the project's plain functions it calls
    (*block*: *fn* is the block, not a helper). *seen* holds the ``id`` of each function
    already followed. A call is followed only to the function it resolves to
    (:func:`_callee`), never to another of the same name."""
    if path not in imports:
        tree = next(t for p, _r, _s, t in ix.files if p == path)
        imports[path] = _imports(tree)
    for line, what in _io_in(fn, imports[path], block, ix.static, ix.consts.get(path)):
        return path, line, what, []
    for n in ast.walk(fn):
        if not isinstance(n, ast.Call):
            continue
        found = _callee(ix, n, fn, path)
        if found is None or id(found[1]) in seen:
            continue
        hpath, helper = found
        seen.add(id(helper))
        got = _first_io(ix, helper, hpath, imports, seen, False)
        if got:
            return got[0], got[1], got[2], [helper.name, *got[3]]  # type: ignore[attr-defined]
    return None


# ── B3: an I/O block names a declared resource of its kind's category ──────

#: The declarations that name a resource, and the category each takes.
_DECLARED = {"Store": "store", "Outside": "http", "Queue": "queue", "Memory": "store"}
#: A declaration that already is the composite a role asks for (B7 leaves it alone).
_COMPOSITE = {"Memory": "memory"}
_EXECUTES = {"execute", "executemany", "executescript", "query", "sql", "fetch", "fetchrow"}


def _current(category: str) -> str:
    from operonx.cli.migrate import RENAMED_CATEGORIES

    return RENAMED_CATEGORIES.get(category, category)


def _categories_of_classes() -> Dict[str, Tuple[str, str]]:
    """An I/O op class's name → (its kind, the category its resource is)."""
    from operonx.core.kinds import KINDS

    return {
        c.name.rsplit(".", 1)[-1]: (k.name, c.category or k.resource_category)
        for k in KINDS
        if k.resource_category
        for c in k.classes
    }


#: Categories a project gives itself when it is loaded: never in a resources file.
_GIVEN = ("runs",)


def _declared(ix: _Index, key: str) -> bool:
    category, _, name = key.partition(":")
    return any(
        f"{c}:{name}" in ix.resources
        for c in {category, _current(category)}
        | {old for old, new in _renamed().items() if new == _current(category)}
    )


def _renamed() -> Dict[str, str]:
    from operonx.cli.migrate import RENAMED_CATEGORIES

    return dict(RENAMED_CATEGORIES)


def _stores(ix: _Index) -> Dict[str, Tuple[Path, ast.Call]]:
    """The project's ``Store(...)`` declarations, by the name they are bound to."""
    out: Dict[str, Tuple[Path, ast.Call]] = {}
    for path, _rel, _source, tree in ix.files:
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and _call_name(node.value) == "Store"
            ):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        out.setdefault(t.id, (path, node.value))
    return out


def _operations(
    ix: _Index, stores: Dict[str, Tuple[Path, ast.Call]]
) -> Iterator[Tuple[str, str, Path, ast.AST]]:
    """Each function marked ``@<store>.reads`` / ``.writes``: (store, verb, file, function).
    A function marked by several stores is an operation of each, given once for each."""
    for path, _rel, _source, tree in ix.files:
        for node in ast.walk(tree):
            for dec in getattr(node, "decorator_list", []):
                f = dec.func if isinstance(dec, ast.Call) else dec
                if (
                    isinstance(f, ast.Attribute)
                    and f.attr in ("reads", "writes")
                    and isinstance(f.value, ast.Name)
                    and f.value.id in stores
                ):
                    yield f.value.id, f.attr, path, node


def _b3_resource(
    ix: _Index, name: str, kind: str, category: str, key: object, path: Path, line: int
) -> Iterator[Finding]:
    """*name* (a block's class, or a declaration) names *key*: of its category, declared."""
    if not isinstance(key, str) or ":" not in key:
        return  # none, or a parameter of the graph
    given = _current(key.split(":", 1)[0])
    if given != category:
        yield Finding(
            "B3",
            path,
            line,
            f"{name}(resource={key!r}): a {kind} block takes a {category}: resource, "
            f"not a {given}: one",
            severity="warning",
        )
    elif ix.has_resources and category not in _GIVEN and not _declared(ix, key):
        yield Finding(
            "B3",
            path,
            line,
            f"{name}(resource={key!r}): no resources file declares {key}: declare it, "
            "so the block's resource is known before it runs",
            severity="warning",
        )


def _b3(ix: _Index) -> Iterator[Finding]:
    """The source half: the ``Store``/``Outside``/``Queue`` declarations and a store's
    operations as written. A block's own resource is the IR's (:func:`_ir_b3`)."""
    for path, _rel, _source, tree in ix.files:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or _call_name(node) not in _DECLARED:
                continue
            name = _call_name(node)
            kind = _DECLARED[name]
            key = _const(_kwargs(node).get("resource"))
            yield from _b3_resource(ix, name, kind, kind, key, path, node.lineno)
    stores = _stores(ix)
    marked: Dict[str, int] = {}
    queries: Dict[str, int] = {}
    told: Set[int] = set()  # a function marked by several stores is warned of once
    for store, verb, path, fn in _operations(ix, stores):
        marked[store] = marked.get(store, 0) + 1
        args = getattr(fn, "args", None)
        params = {a.arg: a for a in (args.args + args.kwonlyargs)} if args else {}
        if verb == "reads" and "query" in params:
            queries[store] = queries.get(store, 0) + 1
            if queries[store] == 2:
                yield Finding(
                    "B3",
                    path,
                    fn.lineno,  # type: ignore[attr-defined]
                    f"{store} has a second open query read ({fn.name}): a store declares one "  # type: ignore[attr-defined]
                    "query operation; name every other read",
                    severity="warning",
                )
        for pname, arg in params.items():
            text = isinstance(arg.annotation, ast.Name) and arg.annotation.id == "str"
            if not (text or arg.annotation is None) or pname not in ("sql", "query"):
                continue
            runs = any(
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr in _EXECUTES
                and n.args
                and isinstance(n.args[0], ast.Name)
                and n.args[0].id == pname
                for n in ast.walk(fn)
            )
            if runs and id(fn) not in told:
                told.add(id(fn))
                yield Finding(
                    "B3",
                    path,
                    fn.lineno,  # type: ignore[attr-defined]
                    f"{fn.name} runs its {pname} as SQL text: a store's one open read takes a "  # type: ignore[attr-defined]
                    "typed query its backend checks, never a str of SQL",
                    severity="warning",
                )
    for store, n in sorted(marked.items()):
        path, call = stores[store]
        if "resource" not in _kwargs(call):
            yield Finding(
                "B3",
                path,
                call.lineno,
                f"the store {store} has {n} operation(s) and names no resource: give it "
                'resource="store:<name>", a store: resource declared in resources.yaml',
                severity="warning",
            )
    yield from _b3_tables(ix, stores)
    yield from _b3_backends(ix)


#: A table a schema makes: ``create [temp] table [if not exists] <name>``.
_CREATES = re.compile(
    r"\bcreate\s+(?:temp(?:orary)?\s+)?(?:virtual\s+)?table\s+(?:if\s+not\s+exists\s+)?"
    r"([\w\"`\[\].]+)",
    re.I,
)


def _made(schema: str) -> List[str]:
    """The tables a schema's DDL makes, lower case, without quotes or a schema name."""
    return [
        m.group(1).strip('"`[]').split(".")[-1].strip('"`[]').lower()
        for m in _CREATES.finditer(schema)
    ]


def _text_at(node: Optional[ast.AST], tree: ast.AST) -> Optional[str]:
    """A string literal, or a module-level name bound to one (``schema=SCHEMA``)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        for stmt in getattr(tree, "body", []):
            if (
                isinstance(stmt, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == node.id for t in stmt.targets)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
            ):
                return stmt.value.value
    return None


def _b3_tables(ix: _Index, stores: Dict[str, Tuple[Path, ast.Call]]) -> Iterator[Finding]:
    """A store's ``tables=`` are the tables its ``schema=`` makes: the picture shows a
    store's tables from ``tables=``, and the library makes them from ``schema=``."""
    trees = {path: tree for path, _rel, _source, tree in ix.files}
    found: Dict[str, Tuple[Path, ast.Call, Optional[List[str]], List[str]]] = {}
    for store, (path, call) in stores.items():
        options = _kwargs(call)
        schema = _text_at(options.get("schema"), trees[path])
        if schema is None:
            continue
        listed = options.get("tables")
        tables = None
        if listed is None:
            tables = []
        elif isinstance(listed, (ast.List, ast.Tuple)) and all(
            isinstance(_const(e), str) for e in listed.elts
        ):
            tables = [str(_const(e)) for e in listed.elts]
        found[store] = (path, call, tables, _made(schema))
    everywhere = {t for _p, _c, _t, made in found.values() for t in made}
    for store, (path, call, tables, made) in sorted(found.items()):
        if tables is None:
            continue  # not a literal list
        lower = {t.lower() for t in tables}
        for table in made:
            if table not in lower:
                yield Finding(
                    "B3",
                    path,
                    call.lineno,
                    f"the store {store}'s schema= makes the table {table}, which its tables= "
                    "does not list: the picture shows a store's tables from tables=",
                    severity="warning",
                )
        for table in tables:
            if table.lower() not in everywhere:
                yield Finding(
                    "B3",
                    path,
                    call.lineno,
                    f"the store {store} lists the table {table}, which no store's schema= "
                    "makes: add it to the schema, or drop it from tables=",
                    severity="warning",
                )


#: Categories that are gone, and what took their place.
_GONE = {"onnx": "a decide: resource with api_type: onnx (DecisionOp verb='classify')"}


def _built_backends() -> Dict[str, Tuple[List[str], Optional[str]]]:
    """category -> (the api_types built for it, the default api_type; None: it has none)."""
    from operonx.providers.auth.config import AuthType
    from operonx.providers.decisions.config import DecisionType
    from operonx.providers.stores.config import StoreType

    return {
        "store": ([t.value for t in StoreType], "sqlite"),
        "decide": ([t.value for t in DecisionType], "openrouter"),
        "auth": ([t.value for t in AuthType], None),
    }


def _b3_backends(ix: _Index) -> Iterator[Finding]:
    """A ``store:``, ``decide:`` or ``auth:`` resource names a backend that is built, and no
    resource is of a category that is gone: the hub refuses either."""
    import yaml

    from operonx.core.registry.storage.yaml import flatten_resources

    backends = _built_backends()
    configs: Dict[Path, Dict[str, object]] = {}
    for key, (path, line) in sorted(ix.resources.items()):
        category = key.split(":", 1)[0]
        if category in _GONE:
            yield Finding(
                "B3",
                path,
                line,
                f"{key}: the {category}: category is gone; use {_GONE[category]}",
            )
            continue
        if path not in configs:
            try:
                configs[path] = flatten_resources(yaml.safe_load(path.read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError, yaml.YAMLError):
                configs[path] = {}
        config = configs[path].get(key)
        beside = config.get("beside") if isinstance(config, dict) else None
        if isinstance(beside, str) and "${" not in beside and not _declared(ix, beside):
            # `beside:` is a hub key on every category, as `rate_limit:` is: it names a resource
            yield Finding(
                "B3",
                path,
                line,
                f"{key}: beside: {beside} is not declared: name the resource whose file this "
                "one sits by",
            )
        if category not in backends:
            continue
        built, default = backends[category]
        api_type = config.get("api_type", default) if isinstance(config, dict) else None
        if isinstance(api_type, str) and "${" not in api_type and api_type not in built:
            yield Finding(
                "B3",
                path,
                line,
                f"{key} names api_type {api_type!r}, which is not "
                f"{'an' if category[0] in 'aeiou' else 'a'} {category} backend: "
                f"{', '.join(built)}",
            )


# ── the graph's wiring ──────────────────────────────────────────────────────


def _branch_chain(call: ast.Call) -> Optional[List[Tuple[Optional[ast.AST], ast.AST]]]:
    """``if_(c1, a).if_(c2, b).else_(d)`` as [(c1, a), (c2, b), (None, d)]; None when not one."""
    arms: List[Tuple[Optional[ast.AST], ast.AST]] = []
    node: ast.AST = call
    while isinstance(node, ast.Call):
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
        if name == "else_" and len(node.args) == 1:
            arms.insert(0, (None, node.args[0]))
        elif name == "if_" and len(node.args) == 2:
            arms.insert(0, (node.args[0], node.args[1]))
        else:
            return None
        if isinstance(f, ast.Name):
            return arms
        node = f.value  # type: ignore[union-attr]
    return None


def _ends(node: ast.AST) -> List[str]:
    """The names one element of a ``>>`` chain stands for."""
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [n for e in node.elts for n in _ends(e)]
    if isinstance(node, ast.Call) and _branch_chain(node):
        return [f"<branch:{node.lineno}:{node.col_offset}>"]
    if isinstance(node, ast.Subscript):
        return _ends(node.value)
    return []


def _chain(node: ast.AST) -> List[ast.AST]:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.RShift):
        return _chain(node.left) + _chain(node.right)
    return [node]


def _edges(fn: ast.AST) -> Set[Tuple[str, str]]:
    """Every edge a graph's body wires, between the names it binds (and START, END);
    a branch is a node of its own, with an edge to each arm."""
    edges: Set[Tuple[str, str]] = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            arms = _branch_chain(n)
            if arms:
                me = f"<branch:{n.lineno}:{n.col_offset}>"
                edges |= {(me, t) for _c, target in arms for t in _ends(target)}
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.BinOp):
            parts = _chain(n.value)
            for a, b in zip(parts, parts[1:]):
                edges |= {(x, y) for x in _ends(a) for y in _ends(b)}
    return edges


def _reach(edges: Set[Tuple[str, str]], start: str) -> Set[str]:
    seen, todo = {start}, [start]
    while todo:
        here = todo.pop()
        for a, b in edges:
            if a == here and b not in seen:
                seen.add(b)
                todo.append(b)
    return seen


# ── B4: a flow is not an action router ──────────────────────────────────────


def _keyed_on(cond: Optional[ast.AST]) -> Optional[Tuple[str, object]]:
    """``action == "x"`` (either side) as ("action", "x")."""
    if not (
        isinstance(cond, ast.Compare) and len(cond.ops) == 1 and isinstance(cond.ops[0], ast.Eq)
    ):
        return None
    left, right = cond.left, cond.comparators[0]
    if isinstance(left, ast.Name) and isinstance(right, ast.Constant):
        return left.id, right.value
    if isinstance(right, ast.Name) and isinstance(left, ast.Constant):
        return right.id, left.value
    return None


def _b4(ix: _Index) -> Iterator[Finding]:
    for name, (path, fn) in ix.graphs.items():
        params = {a.arg for a in fn.args.args + fn.args.kwonlyargs}  # type: ignore[attr-defined]
        edges = _edges(fn)
        for n in ast.walk(fn):
            if not isinstance(n, ast.Call):
                continue
            arms = _branch_chain(n)
            if not arms or len(arms) < 3:
                continue
            keys = [_keyed_on(c) for c, _t in arms if c is not None]
            inputs = {k[0] for k in keys if k}
            if len(inputs) != 1 or None in keys or not inputs <= params:
                continue
            reach = [_reach(edges, t) - {t, "END"} for _c, target in arms for t in _ends(target)]
            if any(a & b for i, a in enumerate(reach) for b in reach[i + 1 :]):
                continue  # the arms meet again: one piece of work with a choice in it
            key = inputs.pop()
            yield Finding(
                "B4",
                path,
                n.lineno,
                f"{name} is an action router: a fan on {key} over {len(arms)} unrelated arms. "
                "A REST controller is not a flow: give each route its own ServiceOp and its "
                "own graph",
                severity="warning",
            )
            break


# ── B5: no node only forwards a constant or a None ─────────────────────────


def _constant(node: Optional[ast.AST]) -> bool:
    if node is None or isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.Dict):
        return all(k is not None and _constant(k) for k in node.keys) and all(
            _constant(v) for v in node.values
        )
    if isinstance(node, (ast.List, ast.Tuple)):
        return all(_constant(e) for e in node.elts)
    return False


def _only_a_constant(fn: ast.AST) -> bool:
    body = list(fn.body)  # type: ignore[attr-defined]
    if body and isinstance(body[0], ast.Expr) and isinstance(_const(body[0].value), str):
        body = body[1:]
    if not body:
        return True
    if len(body) != 1:
        return False
    stmt = body[0]
    if isinstance(stmt, ast.Pass) or (
        isinstance(stmt, ast.Expr) and _const(stmt.value) is Ellipsis
    ):
        return True
    return isinstance(stmt, ast.Return) and _constant(stmt.value)


def _used_in_graphs(ix: _Index) -> Set[str]:
    return {
        n.func.id
        for _path, fn in ix.graphs.values()
        for n in ast.walk(fn)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }


def _b5(ix: _Index) -> Iterator[Finding]:
    used = _used_in_graphs(ix)
    for block in ix.blocks.values():
        if block.kind != "transform" or block.name not in used or not _only_a_constant(block.fn):
            continue
        yield Finding(
            "B5",
            block.path,
            block.line,
            f"{block.name} only gives a constant or a None: glue belongs to the block. Pass "
            "the value as the next block's parameter default, or let the block that needs it "
            "say it",
            severity="warning",
        )


# ── B6: a graph's shape does not depend on config read in its body ─────────

_CONFIG = re.compile(r"config|settings", re.I)


def _reads_env(node: ast.AST) -> bool:
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if name in ("getenv", "env"):
                return True
        if isinstance(n, ast.Attribute) and n.attr == "environ":
            return True
    return False


def _names(node: ast.AST) -> Set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _config_names(tree: ast.Module) -> Set[str]:
    """The module's names that hold config or the environment."""
    out: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for a in node.names:
                if _CONFIG.search(a.name) or _CONFIG.search(node.module or ""):
                    out.add(a.asname or a.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                if _CONFIG.search(a.name):
                    out.add((a.asname or a.name).split(".")[0])
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and (_reads_env(stmt.value) or _names(stmt.value) & out):
            out |= {t.id for t in stmt.targets if isinstance(t, ast.Name)}
    return out


def _b6(ix: _Index) -> Iterator[Finding]:
    trees = {path: tree for path, _rel, _source, tree in ix.files}
    for name, (path, fn) in ix.graphs.items():
        a = fn.args  # type: ignore[attr-defined]
        params = {x.arg for x in a.args + a.kwonlyargs}
        tainted = _config_names(trees[path]) - params
        assigns = sorted(
            (n for n in ast.walk(fn) if isinstance(n, (ast.Assign, ast.AnnAssign))),
            key=lambda n: (n.lineno, n.col_offset),
        )
        for n in assigns:
            if n.value is not None and (_reads_env(n.value) or _names(n.value) & tainted):
                targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                tainted |= {x for t in targets for x in _names(t)} - params
        seen: Set[int] = set()
        for n in ast.walk(fn):
            if isinstance(n, (ast.If, ast.IfExp, ast.While)):
                test = n.test
            elif isinstance(n, (ast.For, ast.AsyncFor)):
                test = n.iter
            elif isinstance(n, ast.comprehension) and n.ifs:
                test = n.ifs[0]
            else:
                continue
            if (_reads_env(test) or _names(test) & tainted) and test.lineno not in seen:
                seen.add(test.lineno)
                read = sorted(_names(test) & tainted) or ["the environment"]
                yield Finding(
                    "B6",
                    path,
                    test.lineno,
                    f"the shape of {name} depends on {', '.join(read)}, read from config or the "
                    "environment in its body: make it a parameter of the graph, passed as a build "
                    "parameter by its ExecOp (ExecOp(graph, params={...}))",
                    severity="warning",
                )


# ── B7: a primitive used for a role that has a composite kind ──────────────

#: primitive category → (the composite kind its role has, the words that name the role)
_ROLES = {
    "http": ("notify", re.compile(r"slack|telegram|discord|teams|notif|alert|e?mail|sms|zalo|push", re.I)),
    "queue": ("notify", re.compile(r"notif|alert|e?mail|sms", re.I)),
    "store": ("memory", re.compile(r"memory|memories|recall|remember", re.I)),
}  # fmt: skip


def _b7(ix: _Index) -> Iterator[Finding]:
    def role(category: str, words: str) -> Optional[str]:
        found = _ROLES.get(_current(category))
        return found[0] if found and found[1].search(words) else None

    for key, (path, line) in sorted(ix.resources.items()):
        category, _, name = key.partition(":")
        kind = role(category, name)
        if kind:
            yield Finding(
                "B7",
                path,
                line,
                f"{key} reads as a {kind}: "
                + (
                    f'declare it Memory("{name}", resource="{key}") (operonx_agents.memory), '
                    "a store the library writes"
                    if kind == "memory"
                    else f"a {kind} block is built on it ({kind}: resource, on: "
                    f"{_current(category)}:{name})"
                ),
                severity="warning",
            )
    classes = _categories_of_classes()
    for path, _rel, _source, tree in ix.files:
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)):
                continue
            name = _call_name(node.value)
            category = classes.get(name, (None, _DECLARED.get(name)))[1]
            key = _const(_kwargs(node.value).get("resource"))
            if not category:
                continue
            if isinstance(key, str) and key in ix.resources and role(*key.split(":", 1)):
                continue  # a declared key is said once, at its declaration
            words = " ".join(
                [*(t.id for t in node.targets if isinstance(t, ast.Name)), str(key or "")]
            )
            kind = role(category, words)
            if kind and _COMPOSITE.get(name) != kind:
                yield Finding(
                    "B7",
                    path,
                    node.lineno,
                    f"{name} here reads as a {kind}: "
                    + (
                        'declare it Memory(name, resource="store:<name>") '
                        "(operonx_agents.memory), a store the library writes"
                        if kind == "memory"
                        else f"use a {kind} block on a {kind}: resource, which names what it "
                        "is built on"
                    ),
                    severity="warning",
                )


# ── B8: an agent's tools are blocks; a composite names what it stands on ──


def _entries(root: Path) -> Dict[str, dict]:
    """Every resources file entry, ``category:name`` → its fields."""
    import yaml

    out: Dict[str, dict] = {}
    for path in sorted(root.rglob("resources*.y*ml")):
        if any(p in SKIP_DIRS for p in path.relative_to(root).parts):
            continue
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        for key, value in raw.items() if isinstance(raw, dict) else ():
            if ":" in str(key):
                out.setdefault(str(key), value if isinstance(value, dict) else {})
            elif isinstance(value, dict):
                for name, entry in value.items():
                    if isinstance(entry, dict):
                        out.setdefault(f"{key}:{name}", entry)
    return out


def _b8(ix: _Index) -> Iterator[Finding]:
    from operonx.core.kinds import KINDS

    for path, _rel, _source, tree in ix.files:
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and _call_name(node) in ("Agent", "AgentOp")):
                continue
            tools = _kwargs(node).get("tools")
            for t in getattr(tools, "elts", []):
                bad = "a lambda" if isinstance(t, ast.Lambda) else None
                if isinstance(t, ast.Name) and t.id in ix.plain:
                    bad = f"{t.id}, a plain function"
                if bad:
                    yield Finding(
                        "B8",
                        path,
                        t.lineno,
                        f"the agent's tool {bad}: a tool is a block of a known kind, a flow, or "
                        "a @tool",
                        severity="warning",
                    )
    categories = {k.name: k.resource_category for k in KINDS}
    composites = {
        k.resource_category: (k.name, {categories[b] for b in k.built_on if categories.get(b)})
        for k in KINDS
        if k.tier == "composite"
        and k.resource_category
        and k.built_on
        # a composite on its base's own resource (memory on store:) names no `on:`
        and k.resource_category not in {categories.get(b) for b in k.built_on}
    }
    entries = _entries(ix.root)
    for key, (path, line) in sorted(ix.resources.items()):
        category = _current(key.split(":", 1)[0])
        if category not in composites or category in ("agent", "auth"):
            continue  # an agent is built in code; an auth resource names its api_type
        kind, on = composites[category]
        entry = entries.get(key, {})
        stands = entry.get("on", entry.get(True))
        if not isinstance(stands, str):
            yield Finding(
                "B8",
                path,
                line,
                f"{key} names no on: a {kind} is built on one of {', '.join(sorted(on))}: "
                f"on: <{'|'.join(sorted(on))}>:<name>",
                severity="warning",
            )
        elif _current(stands.split(":", 1)[0]) not in on:
            yield Finding(
                "B8",
                path,
                line,
                f"{key} stands on {stands}: a {kind} is built on {', '.join(sorted(on))}",
                severity="warning",
            )


# ── the rules that read the built graph (the IR) ────────────────────────────

_Function = Union[ast.FunctionDef, ast.AsyncFunctionDef]


class _Built:
    """The project's IR, and the project files its nodes' ``source`` points into."""

    def __init__(self, ir: dict, ix: _Index, src: Sequence[str]) -> None:
        self.ir = ir
        self.ix = ix
        self.files = {p.resolve(): (p, tree) for p, _rel, _source, tree in ix.files}
        # `defined_at` is relative to the project, `wired_at` to the import root of its module
        self.bases = {"defined_at": [ix.root], "wired_at": [ix.root / s for s in src or (".",)]}

    def _file(self, rel: str, which: str) -> Optional[Tuple[Path, ast.Module]]:
        for base in self.bases[which]:
            found = self.files.get((base / rel).resolve())
            if found is not None:
                return found
        return None

    def at(self, node: dict, which: str) -> Optional[Tuple[Path, int]]:
        """The project file and line of a node's ``defined_at`` or ``wired_at``."""
        where = (node.get("source") or {}).get(which) or {}
        rel, line = where.get("file"), where.get("line")
        found = self._file(rel, which) if isinstance(rel, str) and isinstance(line, int) else None
        return (found[0], line) if found is not None else None

    def function(self, path: Path, line: int) -> Optional[_Function]:
        """The function defined at *line* of *path* (its first decorator's line)."""
        for n in ast.walk(self.files[path.resolve()][1]):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and line in (
                n.lineno,
                n.decorator_list[0].lineno if n.decorator_list else n.lineno,
            ):
                return n
        return None

    def graph_at(self, graph: dict) -> Optional[Tuple[Path, int]]:
        """The file and ``def`` line of the ``@graph`` a flow of the IR is (its ``entry``)."""
        module, _, name = str(graph.get("entry") or "").rpartition(":")
        found = self._file(module.replace(".", "/") + ".py", "wired_at") if module else None
        for n in found[1].body if found is not None else ():
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name:
                return found[0], n.lineno  # type: ignore[index]
        return None


def _flow_name(graph: dict) -> str:
    """A flow of the IR by its ``@graph`` function's name, as the source names it."""
    entry = str(graph.get("entry") or "")
    return entry.rpartition(":")[2] if ":" in entry else str(graph.get("name"))


def _levels(graph: dict, name: str) -> Iterator[Tuple[str, dict]]:
    """*graph* and every graph its nodes hold, each with the name of the ``@graph`` that
    built it; a ``with GraphOp(...)`` block goes by the name of the graph it is written in."""
    yield name, graph
    for node in graph.get("nodes") or []:
        held = node.get("graph")
        if isinstance(held, dict):
            source = held.get("source")
            yield from _levels(held, source.rpartition(":")[2] if isinstance(source, str) else name)


def _nodes(built: _Built) -> Iterator[dict]:
    """Every node of every flow, at any depth."""
    for graph in built.ir.get("graphs") or []:
        for _name, level in _levels(graph, _flow_name(graph)):
            yield from level.get("nodes") or []


def _ir_b1(built: _Built) -> Iterator[Finding]:
    """B1: a node with no kind, placed at its op class."""
    from operonx.core.kinds import KINDS

    kinds = {k.name for k in KINDS}
    seen: Set[str] = set()
    for node in _nodes(built):
        name = str(node.get("kind"))
        if node.get("block_kind") in kinds or name in seen:
            continue
        where = built.at(node, "defined_at")
        if where is None:
            continue  # a class of the library's, or one outside the project
        seen.add(name)
        yield Finding(
            "B1",
            *where,
            f"{name} has no kind: set kind_default to one of the kinds `operonx blocks` lists",
            severity="warning",
        )


def _ir_b2(built: _Built) -> Iterator[Finding]:
    """B2: the transforms and checks are the IR's; the I/O their bodies do is read in source."""
    imports: Dict[Path, Dict[str, str]] = {}
    seen: Set[Tuple[Path, int]] = set()
    for node in _nodes(built):
        kind = node.get("block_kind")
        where = built.at(node, "defined_at") if kind in ("transform", "check") else None
        if where is None or where in seen:
            continue
        seen.add(where)
        path, at = where
        fn = built.function(path, at)
        got = _first_io(built.ix, fn, path, imports, {id(fn)}) if fn is not None else None
        if fn is None or got is None:
            continue
        _path, line, what, chain = got
        through = f" through {', then '.join(f'{c}()' for c in chain)}" if chain else ""
        if what.startswith("reads the clock"):
            fix = _RUN_GIVES["clock"]
        elif what.startswith("draws unseeded"):
            fix = _RUN_GIVES["random"]
        else:
            fix = (
                f"a {kind} does no I/O; do it in a block of its kind (a store operation, an "
                "http or fetch block, an @op with a board)"
            )
        yield Finding(
            "B2",
            path,
            at if chain else line,
            f"{fn.name} is a {kind} and {what}{through}: {fix}",
            severity="warning",
        )


def _ir_b3(built: _Built) -> Iterator[Finding]:
    """B3: each I/O block's resource, as the built graph holds it."""
    classes = _categories_of_classes()
    for node in _nodes(built):
        name, key, agent = str(node.get("kind")), node.get("resource"), node.get("agent")
        if name not in classes or (isinstance(agent, dict) and key == agent.get("model")):
            continue  # an agent with no resource of its own is drawn with its model's
        where = built.at(node, "wired_at")
        if where is not None:
            kind, category = classes[name]
            yield from _b3_resource(built.ix, name, kind, category, key, *where)


def _ir_b9(built: _Built) -> Iterator[Finding]:
    """B9: a flow's doors at any depth, and whether anything in it streams."""
    for graph in built.ir.get("graphs") or []:
        name = _flow_name(graph)
        nodes = [n for _name, level in _levels(graph, name) for n in level.get("nodes") or []]
        doors = [n for n in nodes if n.get("block_kind") in ("trigger", "reply")]
        kinds = {n["block_kind"] for n in doors}
        streams = any(
            n.get("is_gen") or n.get("transient") or n.get("kind") == "EmitOp" for n in nodes
        )
        if "trigger" in kinds and "reply" not in kinds:
            where = built.graph_at(graph)
            if where is not None:
                yield Finding(
                    "B9",
                    *where,
                    f"{name} takes items in through a trigger and has no reply: a stream flow "
                    "has one reply for each kind of answer",
                    severity="warning",
                )
        elif kinds == {"reply"} and not streams:
            for door in doors:
                where = built.at(door, "wired_at")
                if where is not None:
                    yield Finding(
                        "B9",
                        *where,
                        f"{name} is one-shot (one input, one answer) and has a reply door: a "
                        "one-shot flow has no door node; its outputs are the answer",
                        severity="warning",
                    )


def _ir_b10(built: _Built) -> Iterator[Finding]:
    """B10: on each graph, a node an edge from a hot block (``transient=True``; the
    library's ingress) reaches before another hot block that is not a reply.

    A hot reply (the call bot's ``play``, a stream of audio) is hot inside: its pacing is per
    chunk it sends, but what reaches it comes once per turn. The blocks before it run per
    segment or per turn, so they sit on no hot edge."""
    for graph in built.ir.get("graphs") or []:
        for name, level in _levels(graph, _flow_name(graph)):
            nodes = level.get("nodes") or []
            hot = {n["name"] for n in nodes if n.get("transient")}
            closing = {
                n["name"] for n in nodes if n["name"] in hot and n.get("block_kind") != "reply"
            }
            if len(hot) < 2 or not closing:
                continue
            where = {n["name"]: built.at(n, "wired_at") for n in nodes}
            edges = {(e["from"], e["to"]) for e in level.get("edges") or []}
            edges |= {("START", n) for n in level.get("entries") or []}
            edges |= {(n, "END") for n in level.get("exits") or []}
            succ: Dict[str, Set[str]] = {}
            for a, b in edges:
                succ.setdefault(a, set()).add(b)

            def cold_reach(start: str) -> Set[str]:
                """The cold nodes reached from *start* through cold nodes only."""
                seen: Set[str] = set()
                todo = [b for b in succ.get(start, ()) if b not in hot]
                while todo:
                    here = todo.pop()
                    if here in seen or here in ("START", "END"):
                        continue
                    seen.add(here)
                    todo += [b for b in succ.get(here, ()) if b not in hot]
                return seen

            flagged: Set[str] = set()
            for a in sorted(hot):
                for b in sorted(cold_reach(a)):
                    if b in flagged or where.get(b) is None:
                        continue
                    if any(c in closing for c in succ.get(b, ())) or any(
                        c in closing for x in cold_reach(b) for c in succ.get(x, ())
                    ):
                        flagged.add(b)
                        yield Finding(
                            "B10",
                            *where[b],  # type: ignore[misc]
                            f"{b} sits between hot blocks in {name} (after {a}): nothing is put "
                            "between two hot blocks; do its work inside one of them",
                            severity="warning",
                        )


#: What a cut run cannot take back: a kind's verbs that change something outside the run.
_KEPT = {
    "store": ("write",),
    "queue": ("publish",),
    "blob": ("put", "drop"),
    "cache": ("set", "drop"),
    "memory": ("keep", "forget"),
    "notify": ("send",),
}


def _ir_b11(built: _Built) -> Iterator[Finding]:
    """B11: a block inside a lane that changes something outside the run. A newer item cuts
    the run at any moment: what the block wrote stays, or was never written."""
    for lane in [n for n in _nodes(built) if n.get("lane") is True]:
        for _name, level in _levels(lane.get("graph") or {}, lane["name"]):
            for node in level.get("nodes") or []:
                kind = str(node.get("block_kind"))
                if node.get("verb", "send") not in _KEPT.get(kind, ()):
                    continue
                where = built.at(node, "wired_at")
                if where is not None:
                    yield Finding(
                        "B11",
                        *where,
                        f"{node['name']} ({kind}) is inside the lane {lane['name']}: a newer item "
                        "cuts the run there at any moment, and what it did is not taken back. Put "
                        "it after the lane",
                        severity="warning",
                    )


# ── the rules, over the project ─────────────────────────────────────────────

_RULES = (_b1, _b3, _b4, _b5, _b6, _b7, _b8)
_IR_RULES = (_ir_b1, _ir_b2, _ir_b3, _ir_b9, _ir_b10, _ir_b11)


def _unless_allowed(ix: _Index, found: List[Finding]) -> List[Finding]:
    """*found*, less what an ``# operonx: allow`` comment opts out of on its line."""
    allow = {path: _allowed(source) for path, _rel, source, _tree in ix.files}
    return [f for f in found if f.rule not in allow.get(f.file, {}).get(f.line, ())]


def lint_blocks(root: Path, files: Iterable[Path]) -> List[Finding]:
    """The B rules decided from source, for the project at *root*, over its Python *files*."""
    ix = _index(Path(root), files)
    found: List[Finding] = []
    for rule in _RULES:
        found.extend(rule(ix))
    return _unless_allowed(ix, found)


def lint_ir(
    ir: dict, root: Path, files: Iterable[Path], src: Sequence[str] = (".",)
) -> List[Finding]:
    """The B rules decided from the built graph: *ir* is the project's IR
    (:func:`operonx.ir.extract.extract_project`), *files* its Python files and *src* its
    import roots (``[project] src``), which a node's ``wired_at`` is relative to."""
    ix = _index(Path(root), files)
    built = _Built(ir, ix, src)
    found: List[Finding] = []
    for rule in _IR_RULES:
        found.extend(sorted(set(rule(built)), key=lambda f: (str(f.file), f.line, f.message)))
    return _unless_allowed(ix, found)
