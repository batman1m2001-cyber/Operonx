"""The B rules: a project's blocks, checked against operonx 2's three rules
(``docs/V2_BLOCKS_PLAN.md`` §2). Warnings in 2.0, so a 1.57 project still loads;
``operonx lint --strict`` makes them fail.

They are decided from the project's source, as the other rules are: a project-wide
index of its ops, graphs, functions and classes by name, and the keys its
``resources*.yaml`` declare. The project is never imported, so what only the built
graph knows (a kind set at run time, an op reached through a name the index cannot
follow) is not seen: a rule says nothing rather than guess.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

from operonx.lint.rules import SKIP_DIRS, Finding, _allowed, _is_script, _is_test_file

__all__ = ["lint_blocks"]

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
    options: Dict[str, ast.AST]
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
        return _Block(fn.name, path, fn, kind, options, dec.lineno)  # type: ignore[attr-defined]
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
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                block = _block_of(node, path)
                if block is not None:
                    ix.blocks.setdefault(node.name, block)
                elif _is_graph(node):
                    ix.graphs.setdefault(node.name, (path, node))
                elif not node.decorator_list:
                    ix.plain.setdefault(node.name, (path, node))
            elif isinstance(node, ast.ClassDef):
                ix.classes.setdefault(node.name, (path, node))
    for key, path, line in _resource_keys(root):
        ix.has_resources = True
        ix.resources.setdefault(key, (path, line))
    return ix


# ── B1: every op has a kind ─────────────────────────────────────────────────


def _library_kinds() -> Dict[str, str]:
    """The library's op classes by their name, each with its kind."""
    from operonx.core.kinds import KINDS

    return {c.name.rsplit(".", 1)[-1]: k.name for k in KINDS for c in k.classes}


def _class_kind(ix: _Index, name: str, seen: Set[str]) -> Optional[str]:
    """The kind a project op class has: its own ``kind_default``, else its base's;
    ``""`` when it has none, ``None`` when the index cannot say."""
    from operonx.core.kinds import KINDS

    if name in seen:
        return None
    seen.add(name)
    found = ix.classes.get(name)
    if found is None:
        if name == "BaseOp":
            return ""
        return _library_kinds().get(name)
    _, cls = found
    for stmt in cls.body:
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [getattr(stmt, "target", None)]
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and any(
            isinstance(t, ast.Name) and t.id == "kind_default" for t in targets
        ):
            value = _const(stmt.value)
            return value if isinstance(value, str) and value in {k.name for k in KINDS} else ""
    kinds = []
    for base in cls.bases:
        b = base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "")
        if b.endswith("Op"):
            kinds.append(_class_kind(ix, b, seen))
    if any(kinds):
        return next(k for k in kinds if k)
    return "" if kinds and all(k == "" for k in kinds) else None


def _b1(ix: _Index) -> Iterator[Finding]:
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
        if _class_kind(ix, name, set()) == "":
            yield Finding(
                "B1",
                path,
                cls.lineno,
                f"{name} has no kind: set kind_default to one of the kinds `operonx blocks` lists",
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
_SESSION_READS = {"current_session", "current_connection"}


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


def _io_in(fn: ast.AST, imports: Dict[str, str]) -> Iterator[Tuple[int, str]]:
    """Each I/O *fn*'s own body does: (line, what)."""
    seeded = any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "seed"
        for n in ast.walk(fn)
    )
    for n in ast.walk(fn):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""]
            for name in names:
                what = _IO_MODULES.get(name.split(".")[0])
                if what:
                    yield n.lineno, f"imports {name} ({what})"
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        if isinstance(f, ast.Name):
            if f.id == "open":
                yield n.lineno, "opens a file"
            elif f.id in _SESSION_READS:
                yield n.lineno, f"reads the session ({f.id}())"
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
            yield n.lineno, f"reads the clock ({owner}.{f.attr}())"
        elif base == "random" and f.attr in _RANDOM and not seeded:
            yield n.lineno, f"draws unseeded randomness (random.{f.attr}())"
        elif base == "uuid" and f.attr in ("uuid1", "uuid4"):
            yield n.lineno, f"draws unseeded randomness (uuid.{f.attr}())"
        elif f.attr in _FILE_METHODS:
            yield n.lineno, f"touches a file (.{f.attr}())"
        elif f.attr == "get" and base in ("hub", "ResourceHub"):
            yield n.lineno, f"reads the hub ({base}.get())"
        elif base == "ResourceHub":
            yield n.lineno, f"reaches the hub (ResourceHub.{f.attr}())"


def _first_io(ix: _Index, fn: ast.AST, path: Path, imports: Dict[Path, Dict[str, str]],
              seen: Set[str]) -> Optional[Tuple[Path, int, str, List[str]]]:  # fmt: skip
    """The first I/O *fn* does, itself or through the project's plain functions it calls."""
    if path not in imports:
        tree = next(t for p, _r, _s, t in ix.files if p == path)
        imports[path] = _imports(tree)
    for line, what in _io_in(fn, imports[path]):
        return path, line, what, []
    for n in ast.walk(fn):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            name = n.func.id
            if name in ix.plain and name not in seen:
                seen.add(name)
                hpath, helper = ix.plain[name]
                got = _first_io(ix, helper, hpath, imports, seen)
                if got:
                    return got[0], got[1], got[2], [name, *got[3]]
    return None


def _b2(ix: _Index) -> Iterator[Finding]:
    imports: Dict[Path, Dict[str, str]] = {}
    for block in ix.blocks.values():
        if block.kind not in ("transform", "check"):
            continue
        got = _first_io(ix, block.fn, block.path, imports, {block.name})
        if got is None:
            continue
        path, line, what, chain = got
        through = f" through {', then '.join(f'{c}()' for c in chain)}" if chain else ""
        yield Finding(
            "B2",
            block.path,
            block.line if chain else line,
            f"{block.name} is a {block.kind} and {what}{through}: a {block.kind} does no I/O; "
            "do it in a block of its kind (a store operation, an http or fetch block, a session)",
            severity="warning",
        )


# ── B3: an I/O block names a declared resource of its kind's category ──────

#: The declarations that name a resource, and the category each takes.
_DECLARED = {"Store": "store", "Outside": "http", "Queue": "queue"}
_EXECUTES = {"execute", "executemany", "executescript", "query", "sql", "fetch", "fetchrow"}


def _current(category: str) -> str:
    from operonx.core.registry.config_registry import RENAMED_CATEGORIES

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
    from operonx.core.registry.config_registry import RENAMED_CATEGORIES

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
    """Each function marked ``@<store>.reads`` / ``.writes``: (store, verb, file, function)."""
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


def _b3(ix: _Index) -> Iterator[Finding]:
    classes = _categories_of_classes()
    for path, _rel, _source, tree in ix.files:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _call_name(node)
            if name in classes:
                kind, category = classes[name]
            elif name in _DECLARED:
                kind, category = _DECLARED[name], _DECLARED[name]
            else:
                continue
            key = _const(_kwargs(node).get("resource"))
            if not isinstance(key, str) or ":" not in key:
                continue  # none, or a parameter of the graph: the built graph knows
            given = _current(key.split(":", 1)[0])
            if given != category:
                yield Finding(
                    "B3",
                    path,
                    node.lineno,
                    f"{name}(resource={key!r}): a {kind} block takes a {category}: resource, "
                    f"not a {given}: one",
                    severity="warning",
                )
            elif ix.has_resources and category not in _GIVEN and not _declared(ix, key):
                yield Finding(
                    "B3",
                    path,
                    node.lineno,
                    f"{name}(resource={key!r}): no resources file declares {key}: declare it, "
                    "so the block's resource is known before it runs",
                    severity="warning",
                )
    stores = _stores(ix)
    marked: Dict[str, int] = {}
    queries: Dict[str, int] = {}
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
            if runs:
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
    "cache": ("session", re.compile(r"session|conversation|history|chat_state", re.I)),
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
                f"{key} reads as a {kind}: a {kind} block is built on it "
                f"({kind}: resource, on: {_current(category)}:{name})",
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
            if kind:
                yield Finding(
                    "B7",
                    path,
                    node.lineno,
                    f"{name} here reads as a {kind}: use a {kind} block on a {kind}: resource, "
                    f"which names what it is built on",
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
        if k.tier == "composite" and k.resource_category and k.built_on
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


# ── B9: doors (V2_BLOCK_CONTRACTS.md §2.0) ──────────────────────────────────

_LIBRARY_DOORS = {"ingress": "trigger", "egress": "reply", "EmitOp": "reply"}


def _streams(fn: ast.AST) -> bool:
    return any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(fn))


def _doors_of(ix: _Index, name: str, seen: Set[str]) -> Tuple[List[Tuple[str, Path, int]], bool]:
    """A graph's door nodes at any depth, (kind, file, line), and whether anything in it streams."""
    path, fn = ix.graphs[name]
    doors: List[Tuple[str, Path, int]] = []
    streams = False
    for n in ast.walk(fn):
        if not isinstance(n, ast.Call):
            continue
        callee = _call_name(n)
        if any(k.arg == "stream" and _const(k.value) is True for k in n.keywords):
            streams = True
        if callee in _LIBRARY_DOORS:
            doors.append((_LIBRARY_DOORS[callee], path, n.lineno))
            streams = streams or callee == "EmitOp"
        elif callee in ix.blocks:
            block = ix.blocks[callee]
            if block.kind in ("trigger", "reply"):
                doors.append((block.kind, path, n.lineno))
            if _const(block.options.get("transient")) is True or _streams(block.fn):
                streams = True
        elif callee in ix.graphs and callee not in seen:
            seen.add(callee)
            more, s = _doors_of(ix, callee, seen)
            doors += more
            streams = streams or s
    return doors, streams


def _b9(ix: _Index) -> Iterator[Finding]:
    called = {
        n.func.id
        for _path, fn in ix.graphs.values()
        for n in ast.walk(fn)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    for name, (path, fn) in ix.graphs.items():
        if name in called:
            continue  # a part of a flow: judged with the flow
        doors, streams = _doors_of(ix, name, {name})
        kinds = {d[0] for d in doors}
        if "trigger" in kinds and "reply" not in kinds:
            yield Finding(
                "B9",
                path,
                fn.lineno,  # type: ignore[attr-defined]
                f"{name} takes items in through a trigger and has no reply: a stream flow "
                "has one reply for each kind of answer",
                severity="warning",
            )
        elif kinds == {"reply"} and not streams:
            for _kind, where, line in doors:
                yield Finding(
                    "B9",
                    where,
                    line,
                    f"{name} is one-shot (one input, one answer) and has a reply door: a "
                    "one-shot flow has no door node; its outputs are the answer",
                    severity="warning",
                )


# ── B10: nothing between two hot blocks (V2_BLOCK_CONTRACTS.md §1.8) ────────


def _hot_nodes(ix: _Index, fn: ast.AST) -> Tuple[Set[str], Dict[str, int]]:
    """The names a graph binds to a hot block (``transient=True``; the library's
    ``ingress``), and the line each name is bound on."""
    hot: Set[str] = set()
    lines: Dict[str, int] = {}
    for n in ast.walk(fn):
        if not (isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)):
            continue
        callee = _call_name(n.value)
        block = ix.blocks.get(callee)
        is_hot = (
            callee == "ingress"
            or _const(_kwargs(n.value).get("transient")) is True
            or (block is not None and _const(block.options.get("transient")) is True)
        )
        for t in n.targets:
            if isinstance(t, ast.Name):
                lines.setdefault(t.id, n.lineno)
                if is_hot:
                    hot.add(t.id)
    return hot, lines


def _b10(ix: _Index) -> Iterator[Finding]:
    for name, (path, fn) in ix.graphs.items():
        hot, lines = _hot_nodes(ix, fn)
        if len(hot) < 2:
            continue
        edges = _edges(fn)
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
                if b in flagged or b not in lines:
                    continue
                if any(c in hot for c in succ.get(b, ())) or any(
                    c in hot for x in cold_reach(b) for c in succ.get(x, ())
                ):
                    flagged.add(b)
                    yield Finding(
                        "B10",
                        path,
                        lines[b],
                        f"{b} sits between hot blocks in {name} (after {a}): nothing is put "
                        "between two hot blocks; do its work inside one of them",
                        severity="warning",
                    )


# ── the rules, over the project ─────────────────────────────────────────────

_RULES = (_b1, _b2, _b3, _b4, _b5, _b6, _b7, _b8, _b9, _b10)


def lint_blocks(root: Path, files: Iterable[Path]) -> List[Finding]:
    """The B rules for the project at *root*, over its Python *files*."""
    ix = _index(Path(root), files)
    found: List[Finding] = []
    for rule in _RULES:
        found.extend(rule(ix))
    sources = {path: source for path, _rel, source, _tree in ix.files}
    allow = {path: _allowed(source) for path, source in sources.items()}
    return [f for f in found if f.rule not in allow.get(f.file, {}).get(f.line, ())]
