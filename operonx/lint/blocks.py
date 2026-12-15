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


# ── the rules, over the project ─────────────────────────────────────────────

_RULES = (_b1,)


def lint_blocks(root: Path, files: Iterable[Path]) -> List[Finding]:
    """The B rules for the project at *root*, over its Python *files*."""
    ix = _index(Path(root), files)
    found: List[Finding] = []
    for rule in _RULES:
        found.extend(rule(ix))
    sources = {path: source for path, _rel, source, _tree in ix.files}
    allow = {path: _allowed(source) for path, source in sources.items()}
    return [f for f in found if f.rule not in allow.get(f.file, {}).get(f.line, ())]
