"""``operonx split``: a one-file command-line program laid out by flow, from its source.

    operonx split [DIR]            move the root entry file's code into src/
    operonx split [DIR] --dry-run  print what would be written, write nothing

A coding agent writes a program cheapest as one file (``qc.py``); the project it delivers
keeps the layout (lint C13, C16, C20, C25). This moves the code there with no model call,
deterministically, by ``ast`` and text only:

    <program>.py            the entry: imports, argparse, the commands, ``__main__``
    src/<graph>.py          one file per graph (a flow): its own blocks and helpers, then it
    src/_shared/stores.py   every Store, its ``@S.reads``/``@S.writes``, and what they use
    src/_shared/common.py   what two or more flows, or a flow and the commands, use

1. The entry is the one root ``.py`` :func:`operonx.lint.rules.is_entry_script` accepts.
   Its top-level statements are imports, assignments, functions, classes, a docstring and
   ``if __name__ == "__main__":`` blocks.
2. Refused (exit 2, nothing written; the message names the line): any other top-level
   statement; a function that uses ``global``; a name bound twice; a star-import of a
   module other than operonx; two statements on one line; a moved definition that reads
   ``__file__``; a ``src/`` that already holds ``.py`` files.
3. Name B uses A when A is loaded anywhere in B (body by scope, decorators, defaults,
   annotations); reaching is transitive.
4. Placement. A ``@graph``: ``src/<graph>.py``. A Store, a ``<S>.reads``/``.writes``
   function, and everything they reach: ``src/_shared/stores.py`` (the lowest layer, so
   it imports nothing of the project). ``main`` and what the ``__main__`` block or
   ``main`` reach and no graph does: the entry. A name one graph alone reaches (not
   through another graph or a store): that graph's file. A name two graphs reach, or a
   graph and the commands: ``src/_shared/common.py``; past 250 lines, split by the
   first graph (in source order) that reaches each name: ``src/_shared/<graph>_common.py``.
   A graph's file past 250 lines becomes a folder, by stage: the graph in
   ``src/<graph>/__init__.py``; the blocks it wires, in the order it first names them, in
   runs of at most 150 lines, each run a file named after its first block
   (``src/<graph>/<block>.py``) with what that run alone reaches; what two runs reach in
   ``src/<graph>/common.py``. A graph that wires one run only stays one file.
   A name nothing reaches stays in the entry and is reported. ``_shared`` never imports a
   flow, ``src/`` never imports the entry, and no import cycle: else refused.
5. Each definition's source text is copied by line range (decorators, the comments above
   it, its body), in the original order; code is never regenerated. Each file gets the
   original imports it uses (unused names dropped), then ``from src.<module> import``
   lines for what lives in another file. ``src/`` is imported as a namespace package, as
   generated projects do: no ``__init__.py``.
6. Before writing, the entry is copied to ``.operonx/split/<entry>.orig`` and its graphs
   are built (:func:`operonx.lint.build.check_build`, in a child process). After: every
   file parses, the top-level names are those of the original, each defined once, and
   the same graphs build. Otherwise the original is restored, the files written removed,
   exit 1.
7. One line per file with its line count, ``over 250 lines: <file> (N)`` for any still
   past the limit. ``--dry-run`` prints the same and writes nothing.
"""

from __future__ import annotations

import argparse
import ast
import builtins
import json
import os
import re
import shutil
import subprocess
import symtable
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from operonx.cli.map import GRAPH_DECORATOR, _is_main_guard, _kind, _local_modules, _Names
from operonx.lint.rules import is_entry_script
from operonx.lint.shape import FILE_LINES

__all__ = ["Plan", "SplitError", "main", "plan", "split"]

SHARED = "src/_shared"
STORES = f"{SHARED}/stores.py"
COMMON = f"{SHARED}/common.py"
#: where the original entry is kept, under the project
ORIG_DIR = Path(".operonx") / "split"
#: the most lines of blocks one stage file of a large graph takes (the file adds its imports)
STAGE_LINES = 150
#: a from-import longer than this is written one name a line
WIDTH = 88
_KNOWN = set(dir(builtins)) | {"__name__", "__file__", "__doc__", "__spec__", "__loader__"}
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_MARK = "@@operonx-split@@"
_DOCS = {
    STORES: "The program's stores, their reads and writes, and what they use.",
    COMMON: "What two or more flows, or a flow and the commands, use.",
}


class SplitError(Exception):
    """The program cannot be split as it is: nothing was written."""


@dataclass
class _Stmt:
    node: ast.stmt
    index: int
    start: int  # first line, decorators included
    end: int
    head: int = 0  # first line with the comments above it
    last: int = 0  # last line with the indented comments after it
    kind: str = ""  # doc, import, main, graph, store, def, class, assign
    names: Tuple[str, ...] = ()
    refs: Set[str] = field(default_factory=set)
    where: str = ""
    graphs: List[str] = field(default_factory=list)  # the graphs that reach it

    @property
    def label(self) -> str:
        return ", ".join(self.names)


@dataclass
class Plan:
    root: Path
    entry: Path
    files: Dict[str, str]  # path relative to root -> text ("\n" line ends)
    newline: str
    unused: List[str]

    def lines(self, rel: str) -> int:
        return self.files[rel].count("\n")

    def over(self) -> List[Tuple[str, int]]:
        return [
            (r, self.lines(r)) for r in self.files if self.files[r].count("\n") + 1 > FILE_LINES
        ]


# -- reading ----------------------------------------------------------------------------


def _split_lines(text: str) -> List[str]:
    lines = re.split(r"\r\n|\r|\n", text)
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _loads(nodes: Sequence[ast.AST]) -> Set[str]:
    """The names loaded in *nodes*, evaluated in the module's scope."""
    loads: Set[str] = set()
    bound: Set[str] = set()
    for n in nodes:
        for x in ast.walk(n):
            if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load):
                loads.add(x.id)
            elif isinstance(x, ast.comprehension):
                bound |= {t.id for t in ast.walk(x.target) if isinstance(t, ast.Name)}
            elif isinstance(x, ast.Lambda):
                a = x.args
                bound |= {p.arg for p in a.posonlyargs + a.args + a.kwonlyargs}
                bound |= {p.arg for p in (a.vararg, a.kwarg) if p is not None}
    return loads - bound


def _outer(node: ast.AST) -> List[ast.AST]:
    """What a def or class evaluates in the module's scope: decorators, defaults, annotations,
    bases."""
    out: List[ast.AST] = list(node.decorator_list)  # type: ignore[attr-defined]
    if isinstance(node, ast.ClassDef):
        return out + node.bases + [k.value for k in node.keywords]
    a = node.args  # type: ignore[attr-defined]
    out += a.defaults + [d for d in a.kw_defaults if d is not None]
    params = a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg]
    out += [p.annotation for p in params if p is not None and p.annotation is not None]
    if node.returns is not None:  # type: ignore[attr-defined]
        out.append(node.returns)  # type: ignore[attr-defined]
    return out


def _globals(table: symtable.SymbolTable) -> Set[str]:
    out = {s.get_name() for s in table.get_symbols() if s.is_referenced() and s.is_global()}
    for child in table.get_children():
        out |= _globals(child)
    return out


def _targets(node: ast.stmt) -> Optional[List[str]]:
    """The names an assignment binds, or None when it assigns into something else."""
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, ast.AnnAssign):
        targets = [node.target]
    else:
        return None
    out: List[str] = []

    def add(t: ast.AST) -> bool:
        if isinstance(t, ast.Name):
            out.append(t.id)
            return True
        if isinstance(t, (ast.Tuple, ast.List)):
            return all(add(e) for e in t.elts)
        if isinstance(t, ast.Starred):
            return add(t.value)
        return False

    return out if all(add(t) for t in targets) else None


def _operonx_name(expr: ast.AST, names: _Names) -> Optional[str]:
    if isinstance(expr, ast.Name):
        if expr.id in names.origin:
            return names.origin[expr.id]
        return expr.id if expr.id not in names.bound else None  # from operonx import *
    if isinstance(expr, ast.Attribute):
        root = expr.value
        while isinstance(root, ast.Attribute):
            root = root.value
        if isinstance(root, ast.Name) and root.id in names.modules:
            return expr.attr
    return None


def _bindings(node: ast.stmt) -> List[Tuple[str, ast.alias]]:
    if isinstance(node, ast.ImportFrom) and node.module == "__future__":
        return []
    if isinstance(node, ast.Import):
        return [(a.asname or a.name.partition(".")[0], a) for a in node.names]
    return [(a.asname or a.name, a) for a in node.names if a.name != "*"]  # type: ignore[attr-defined]


def _find_entry(root: Path) -> Path:
    found = [p for p in sorted(root.glob("*.py")) if is_entry_script(p)]
    if not found:
        raise SplitError(
            "no entry file: a .py at the root, beside operonx.toml, that ends in "
            'if __name__ == "__main__":'
        )
    if len(found) > 1:
        raise SplitError(
            f"{len(found)} entry files ({', '.join(p.name for p in found)}): one program a time"
        )
    return found[0]


class _Program:
    """The entry file read: its statements, what each binds and loads, where each goes."""

    def __init__(self, root: Path) -> None:
        self.root = root
        src = root / "src"
        if src.is_dir() and any(src.rglob("*.py")):
            raise SplitError("src/ already holds .py files: the program is already laid out")
        self.entry = _find_entry(root)
        self.rel = self.entry.name
        data = self.entry.read_bytes()
        self.text = data.decode("utf-8-sig")
        self.newline = "\r\n" if "\r\n" in self.text else "\n"
        self.lines = _split_lines(self.text)
        self.tree = ast.parse(data, filename=self.rel)
        self.names = _Names(self.tree, _local_modules(root))
        self.stmts: List[_Stmt] = []
        self._read()

    def _where(self, line: int) -> str:
        return f"{self.rel}:{line}"

    def _read(self) -> None:
        body = self.tree.body
        try:
            tables = symtable.symtable(self.text, self.rel, "exec").get_children()
        except SyntaxError:  # pragma: no cover - ast parsed it
            tables = []
        by_line = {(t.get_name(), t.get_lineno()): t for t in tables}
        bound: Dict[str, List[Tuple[int, str]]] = {}
        for i, node in enumerate(body):
            start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
            s = _Stmt(node, i, start, node.end_lineno or node.lineno)
            if self.stmts and start <= self.stmts[-1].end:
                raise SplitError(f"{self._where(start)}: two statements on one line: one a line")
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                s.kind = "import"
                if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
                    top = (node.module or "").partition(".")[0]
                    if node.level or top != "operonx":
                        raise SplitError(
                            f"{self._where(start)}: from {node.module} import *: name what it "
                            "imports"
                        )
                for name, alias in _bindings(node):
                    form = alias.name.partition(".")[0] if isinstance(node, ast.Import) else ""
                    bound.setdefault(name, []).append((start, form))
            elif (
                i == 0
                and isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                s.kind = "doc"
            elif _is_main_guard(node):
                s.kind = "main"
                s.refs = _loads([node])
            elif isinstance(node, _DEFS):
                for g in ast.walk(node):
                    if isinstance(g, ast.Global):
                        raise SplitError(
                            f"{self._where(g.lineno)}: {node.name} uses global "
                            f"{', '.join(g.names)}: pass it or keep it in an object"
                        )
                s.names = (node.name,)
                kind = _kind(node, self.names)
                s.kind = (
                    "graph"
                    if kind == GRAPH_DECORATOR
                    else "store"
                    if "." in kind
                    else "class"
                    if kind == "class"
                    else "def"
                )
                table = by_line.get((node.name, node.lineno))
                if table is None:
                    same = [t for (n, _), t in by_line.items() if n == node.name]
                    table = same[0] if len(same) == 1 else None
                inner = _globals(table) if table is not None else _loads(node.body)
                s.refs = _loads(_outer(node)) | inner
                bound.setdefault(node.name, []).append((start, ""))
            else:
                targets = _targets(node)
                if not targets:
                    what = type(node).__name__.lower()
                    raise SplitError(
                        f"{self._where(start)}: a top-level {what} statement: only imports, "
                        "assignments to names, functions, classes and the __main__ block "
                        "can be placed"
                    )
                s.kind = "assign"
                s.names = tuple(dict.fromkeys(targets))
                value = node.value  # type: ignore[attr-defined]
                parts = [value] if value is not None else []
                if isinstance(node, ast.AnnAssign):
                    parts.append(node.annotation)
                s.refs = _loads(parts)
                if isinstance(value, ast.Call) and _operonx_name(value.func, self.names) == "Store":
                    s.kind = "store"
                for name in s.names:
                    bound.setdefault(name, []).append((start, ""))
            self.stmts.append(s)
        for name, where in bound.items():
            forms = {f for _, f in where}
            if len(where) > 1 and ("" in forms or len(forms) > 1):
                lines = ", ".join(str(n) for n, _ in where)
                raise SplitError(
                    f"{self._where(where[1][0])}: {name} is bound twice (lines {lines})"
                )
        self._spans()

    def _spans(self) -> None:
        """Each statement's ``head`` (the column-0 comments directly above it) and ``last``
        (indented comments after it, part of its body)."""
        lines = self.lines

        def scan_up(start: int, floor: int) -> Tuple[int, int]:
            j, top = start - 1, start
            while j > floor and (lines[j - 1].startswith("#") or not lines[j - 1].strip()):
                if lines[j - 1].startswith("#"):
                    top = j
                j -= 1
            return top, j

        prev: Optional[_Stmt] = None
        for s in self.stmts:
            if prev is None:
                s.head = s.start  # what is above the first statement is the entry's header
            else:
                s.head, j = scan_up(s.start, prev.end)
                prev.last = max(
                    [prev.end] + [k for k in range(prev.end + 1, j + 1) if lines[k - 1].strip()]
                )
            prev = s
        self.footer = len(lines) + 1
        if prev is not None:
            self.footer, j = scan_up(len(lines) + 1, prev.end)
            prev.last = max(
                [prev.end] + [k for k in range(prev.end + 1, j + 1) if lines[k - 1].strip()]
            )

    # -- placing --------------------------------------------------------------------------

    def place(self) -> List[str]:
        """Set each statement's file; the names nothing reaches (left in the entry)."""
        units = [s for s in self.stmts if s.names]
        owner = {n: s for s in units for n in s.names}
        deps = {
            s.index: [owner[n] for n in sorted(s.refs) if n in owner and owner[n] is not s]
            for s in self.stmts
        }

        def reach(starts: List[_Stmt], stop: Set[int]) -> Dict[int, _Stmt]:
            seen: Dict[int, _Stmt] = {}
            todo = list(starts)
            while todo:
                s = todo.pop()
                if s.index in seen or s.index in stop:
                    continue
                seen[s.index] = s
                todo += deps[s.index]
            return seen

        graphs = [s for s in units if s.kind == "graph"]
        stores = [s for s in units if s.kind == "store"]
        fixed = {s.index for s in graphs + stores}
        support = reach([d for s in stores for d in deps[s.index]], fixed)
        low = fixed | set(support)
        reached = {g.index: reach(deps[g.index], low) for g in graphs}
        main = owner.get("main")
        roots = [d for s in self.stmts if s.kind == "main" for d in deps[s.index]]
        if main is not None:
            roots.append(main)
        command = reach(roots, low)
        unused: List[str] = []
        for s in self.stmts:
            s.graphs = [g.names[0] for g in graphs if s.index in reached[g.index]]
            if s.kind in ("doc", "import", "main") or s is main:
                s.where = self.rel
            elif s.kind == "graph":
                s.where = f"src/{s.names[0]}.py"
            elif s.kind == "store" or s.index in support:
                s.where = STORES
            elif not s.graphs:
                s.where = self.rel
                if s.index not in command:
                    unused.append(s.label)
            elif len(s.graphs) == 1 and s.index not in command:
                s.where = f"src/{s.graphs[0]}.py"
            else:
                s.where = COMMON
        for s in self.stmts:
            if s.where != self.rel and "__file__" in s.refs:
                raise SplitError(
                    f"{self._where(s.start)}: {s.label} reads __file__, which means another "
                    "file once moved: build the path from the project root"
                )
        self.owner = owner
        self.docs: Dict[str, str] = {}
        for g in graphs:
            if self._count(f"src/{g.names[0]}.py") > FILE_LINES:
                self._stage(g, deps)
        if self._count(COMMON) > FILE_LINES:
            for s in self.stmts:
                if s.where == COMMON:
                    s.where = f"{SHARED}/{s.graphs[0]}_common.py"
        self._check_layers()
        return unused

    def _stage(self, g: _Stmt, deps: Dict[int, List[_Stmt]]) -> None:
        """A large graph's file as a folder: the graph, its blocks by stage, what stages share."""
        name = g.names[0]
        rel = f"src/{name}.py"
        inside = {s.index: s for s in self.stmts if s.where == rel and s is not g}
        first: Dict[str, Tuple[int, int]] = {}
        for x in ast.walk(g.node):
            if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load):
                at = (x.lineno, x.col_offset)
                if x.id not in first or at < first[x.id]:
                    first[x.id] = at
        roots: List[_Stmt] = []
        for n in sorted(first, key=lambda n: first[n]):
            s = self.owner.get(n)
            if s is not None and s.index in inside and s not in roots:
                roots.append(s)
        reached: Dict[int, List[int]] = {i: [] for i in inside}
        for r in roots:
            todo, seen = [r], set()
            while todo:
                s = todo.pop()
                if s.index in seen or s.index not in inside:
                    continue
                seen.add(s.index)
                reached[s.index].append(r.index)
                todo += deps[s.index]
        size = {i: s.last - s.head + 3 for i, s in inside.items()}
        runs: List[List[_Stmt]] = []
        lines = 0
        for r in roots:
            if len(reached[r.index]) != 1:
                continue  # another block uses it: shared
            unit = sum(size[i] for i in inside if reached[i] == [r.index])
            if not runs or lines + unit > STAGE_LINES:
                runs.append([])
                lines = 0
            runs[-1].append(r)
            lines += unit
        if len(runs) < 2:
            return
        folder = f"src/{name}"
        taken = {"__init__", "common"}
        file_of: Dict[int, str] = {}
        for run in runs:
            stem = run[0].names[0]
            while stem in taken:
                stem += "_stage"
            taken.add(stem)
            for r in run:
                file_of[r.index] = f"{folder}/{stem}.py"
            self.docs[f"{folder}/{stem}.py"] = (
                f"The {name} flow from {run[0].names[0]} on: {len(run)} block(s) it wires, and what"
                " they alone use."
            )
        g.where = f"{folder}/__init__.py"
        self.docs[g.where] = f"The {name} flow: its graph. Its blocks are the files beside it."
        self.docs[f"{folder}/common.py"] = f"What two or more stages of the {name} flow use."
        for i, s in inside.items():
            only = reached[i][0] if len(reached[i]) == 1 else None
            s.where = (
                file_of.get(only, f"{folder}/common.py")
                if only is not None
                else (f"{folder}/common.py")
            )

    def _count(self, rel: str) -> int:
        if not any(s.where == rel for s in self.stmts):
            return 0
        return self.render(rel).count("\n") + 1

    def _uses(self, rel: str) -> Dict[str, Set[str]]:
        """The files *rel* imports from, and the names it imports from each."""
        out: Dict[str, Set[str]] = {}
        for s in self.stmts:
            if s.where != rel:
                continue
            for n in s.refs:
                o = self.owner.get(n)
                if o is not None and o.where != rel:
                    out.setdefault(o.where, set()).add(n)
        return out

    def files(self) -> List[str]:
        order = [self.rel] + sorted({s.where for s in self.stmts} - {self.rel})
        return order

    def _check_layers(self) -> None:
        edges = {rel: set(self._uses(rel)) for rel in self.files()}
        for rel, used in edges.items():
            if rel == self.rel:
                continue
            if self.rel in used:
                names = ", ".join(sorted(self._uses(rel)[self.rel]))
                raise SplitError(f"{rel} would import {names} from the entry: move it out of main")
            if rel.startswith(SHARED + "/"):
                flows = sorted(u for u in used if not u.startswith(SHARED + "/") and u != self.rel)
                if flows:
                    raise SplitError(f"{rel} would import the flow file {flows[0]}")
        state: Dict[str, int] = {}

        def visit(rel: str, path: List[str]) -> None:
            state[rel] = 1
            for nxt in sorted(edges.get(rel, ())):
                if state.get(nxt) == 1:
                    cycle = path[path.index(nxt) :] + [nxt] if nxt in path else [rel, nxt]
                    raise SplitError("an import cycle: " + " -> ".join(cycle))
                if not state.get(nxt):
                    visit(nxt, path + [nxt])
            state[rel] = 2

        for rel in edges:
            if not state.get(rel):
                visit(rel, [rel])

    # -- writing --------------------------------------------------------------------------

    def _text(self, s: _Stmt, full: bool = True) -> List[str]:
        return self.lines[(s.head if full else s.start) - 1 : s.last if full else s.end]

    def _import_lines(self, s: _Stmt, refs: Set[str], entry: bool, star: bool) -> List[str]:
        node = s.node
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            return self._text(s, entry)
        if isinstance(node, ast.ImportFrom) and node.names[0].name == "*":
            return self._text(s, entry) if star else []
        keep = [a for name, a in _bindings(node) if name in refs]
        if not keep:
            return []
        if len(keep) == len(node.names):  # type: ignore[attr-defined]
            return self._text(s, entry)
        parts = [a.name + (f" as {a.asname}" if a.asname else "") for a in keep]
        lead = self.lines[s.head - 1 : s.start - 1] if entry else []
        if isinstance(node, ast.Import):
            return lead + ["import " + ", ".join(parts)]
        return lead + _from_line("." * node.level + (node.module or ""), parts)

    def render(self, rel: str) -> str:
        entry = rel == self.rel
        items = [s for s in self.stmts if s.where == rel and s.kind not in ("doc", "import")]
        refs: Set[str] = set().union(*(s.refs for s in items)) if items else set()
        known = (
            set(self.owner)
            | _KNOWN
            | {n for s in self.stmts if s.kind == "import" for n, _ in _bindings(s.node)}
        )
        star = bool(refs - known)
        blocks: List[Tuple[int, List[str]]] = []  # (blank lines before, lines)
        first = self.stmts[0] if self.stmts else None
        if entry:
            if first is not None and first.kind == "doc":
                header = self.lines[: first.last]
            else:
                header = self.lines[: (first.start - 1) if first else len(self.lines)]
            while header and not header[-1].strip():
                header.pop()
            if header:
                blocks.append((0, header))
        else:
            doc = (
                _DOCS.get(rel)
                or self.docs.get(rel)
                or (
                    f"Shared code the {Path(rel).stem[: -len('_common')]} flow uses first."
                    if rel.endswith("_common.py")
                    else f"The {Path(rel).stem} flow: its graph, and the blocks and helpers only it uses."
                )
            )
            blocks.append((0, [f'"""{doc}"""']))
        prev: Optional[_Stmt] = None
        group: List[str] = []
        for s in self.stmts:
            if s.kind != "import":
                continue
            got = self._import_lines(s, refs, entry, star)
            if not got:
                continue
            between = self.stmts[prev.index + 1 : s.index] if prev is not None else []
            if prev is not None and (
                any(b.kind != "import" for b in between)
                or any(not x.strip() for x in self.lines[prev.end : s.head - 1])
            ):
                blocks.append((1, group))
                group = []
            group += got
            prev = s
        if group:
            blocks.append((1, group))
        local = self._uses(rel)
        if local:
            out: List[str] = []
            for where in sorted(local):
                module = where[:-3].replace("/", ".")
                if module.endswith(".__init__"):
                    module = module[: -len(".__init__")]
                out += _from_line(module, sorted(local[where], key=_order))
            blocks.append((1, out))
        prev = None
        for s in items:
            if prev is None:
                gap = 2
            elif s.index == prev.index + 1:
                gap = max(0, s.head - prev.last - 1)
            else:
                gap = (
                    2
                    if isinstance(s.node, _DEFS + (ast.If,))
                    or isinstance(prev.node, _DEFS + (ast.If,))
                    else 1
                )
            blocks.append((gap, self._text(s)))
            prev = s
        if entry and self.footer <= len(self.lines):
            blocks.append((1, self.lines[self.footer - 1 :]))
        lines: List[str] = []
        for i, (gap, block) in enumerate(blocks):
            if i:
                lines += [""] * gap
            lines += block
        return "\n".join(lines) + "\n"


def _order(name: str) -> Tuple[int, str]:
    """isort's order by type: CONSTANTS, then Classes, then the rest."""
    return (0 if name.isupper() else 1 if name[:1].isupper() else 2, name)


def _from_line(module: str, parts: List[str]) -> List[str]:
    one = f"from {module} import {', '.join(parts)}"
    if len(one) <= WIDTH:
        return [one]
    return [f"from {module} import ("] + [f"    {p}," for p in parts] + [")"]


def plan(root: Path) -> Plan:
    """What splitting the program at *root* writes; raises :class:`SplitError` when it cannot."""
    root = Path(root).resolve()
    program = _Program(root)
    unused = program.place()
    files = {rel: program.render(rel) for rel in program.files()}
    return Plan(root, program.entry, files, program.newline, unused)


# -- checking ---------------------------------------------------------------------------

_BUILD = f"""
import json, logging, sys
from pathlib import Path
from operonx.core.loggings import LOGGER
from operonx.lint.build import check_build
LOGGER.setLevel(logging.CRITICAL)
reports = check_build(Path(sys.argv[1]))
print("\\n{_MARK}" + json.dumps({{r.graph: [r.ok, r.error or ""] for r in reports}}))
"""


def _built(root: Path) -> Dict[str, Tuple[bool, str]]:
    """``{graph: (ok, error)}``: the program's graphs built offline, in a child process (the
    program's modules are imported fresh each time)."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    try:
        done = subprocess.run(
            [sys.executable, "-c", _BUILD, str(root)],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
        )
    except subprocess.TimeoutExpired:
        return {"application": (False, "the build check took over 600 s")}
    for line in reversed(done.stdout.splitlines()):
        if line.startswith(_MARK):
            return {k: (bool(v[0]), str(v[1])) for k, v in json.loads(line[len(_MARK) :]).items()}
    why = (done.stderr.strip().splitlines() or ["no output"])[-1]
    return {"application": (False, f"the build check did not run: {why}")}


def _defined(tree: ast.Module) -> List[str]:
    out: List[str] = []
    for node in tree.body:
        if isinstance(node, _DEFS):
            out.append(node.name)
        else:
            out += list(dict.fromkeys(_targets(node) or []))
    return out


def _verify(p: Plan, before: Dict[str, Tuple[bool, str]], original: bytes) -> Optional[str]:
    """Why the written split is wrong, or None."""
    names: Counter = Counter()
    for rel in p.files:
        try:
            tree = ast.parse((p.root / rel).read_bytes(), filename=rel)
        except SyntaxError as exc:
            return f"{rel} does not parse (line {exc.lineno})"
        names.update(_defined(tree))
    want = Counter(_defined(ast.parse(original)))
    if names != want:
        lost = sorted((want - names).elements())
        extra = sorted((names - want).elements())
        return f"the names differ: lost {lost or '-'}, defined again {extra or '-'}"
    after = _built(p.root)
    was = {k: v[0] for k, v in before.items()}
    now = {k: v[0] for k, v in after.items()}
    if was != now:
        broke = sorted(k for k in now if not now[k] and was.get(k)) or sorted(set(was) ^ set(now))
        first = next((after[k][1] for k in broke if k in after and after[k][1]), "")
        return f"the graphs do not build as before: {', '.join(broke) or 'a different set'}" + (
            f" ({first})" if first else ""
        )
    return None


def _write(path: Path, text: str, newline: str) -> None:
    path.write_bytes(text.replace("\n", newline).encode("utf-8"))


def split(root: Path, dry_run: bool = False) -> int:
    """Split the program at *root*, printing what is written; the exit status."""
    try:
        p = plan(root)
    except SplitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if len(p.files) == 1:
        print(f"nothing to split: {p.entry.name} defines no graph and no store")
        return 0
    for rel in p.files:
        print(f"{rel}: {p.lines(rel)} lines")
    for rel, n in p.over():
        print(f"over {FILE_LINES} lines: {rel} ({n})")
    if p.unused:
        print(f"kept in {p.entry.name}, used by nothing: {', '.join(p.unused)}")
    if dry_run:
        print("dry run: nothing written")
        return 0
    before = _built(p.root)
    if len(before) == 1 and "application" in before and not before["application"][0]:
        print(f"note: the program does not load before the split: {before['application'][1]}")
    original = p.entry.read_bytes()
    keep = p.root / ORIG_DIR / (p.entry.name + ".orig")
    keep.parent.mkdir(parents=True, exist_ok=True)
    keep.write_bytes(original)
    made: List[Path] = []
    dirs: List[Path] = []
    try:
        for rel in p.files:
            path = p.root / rel
            for d in reversed(path.relative_to(p.root).parents):
                if str(d) != "." and not (p.root / d).exists():
                    (p.root / d).mkdir()
                    dirs.append(p.root / d)
            if rel != p.entry.name:
                made.append(path)
            _write(path, p.files[rel], p.newline)
        why = _verify(p, before, original)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        why = f"{type(exc).__name__}: {exc}"
    if why:
        p.entry.write_bytes(original)
        for path in made:
            path.unlink(missing_ok=True)
        for d in reversed(dirs):
            shutil.rmtree(d, ignore_errors=True)
        print(f"error: {why}; {p.entry.name} restored, nothing else kept", file=sys.stderr)
        return 1
    ok = sum(1 for v in before.values() if v[0])
    print(f"build: {ok} of {len(before)} graph(s) build, as before")
    print(f"the original: {keep.relative_to(p.root).as_posix()}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="operonx split",
        description="Lay a one-file command-line program out by flow: each graph in "
        "src/<graph>.py, the stores and shared code in src/_shared/, the commands left in "
        "the entry. Read from the source, no model; checked by building the graphs.",
    )
    parser.add_argument("dir", nargs="?", default=".", help="the project (default: here)")
    parser.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")
    args = parser.parse_args(argv)
    root = Path(args.dir)
    if not root.is_dir():
        print(f"error: {args.dir} is not a directory", file=sys.stderr)
        return 2
    try:  # plain text on any console code page
        sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass
    return split(root, dry_run=args.dry_run)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
