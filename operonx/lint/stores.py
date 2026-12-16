"""The project's stores: four checks that keep the studio's picture true (``operonx.stores``).

- **C21** SQL lives in a store's own code: a string holding a SQL statement, in
  ``src/``, is inside a function marked ``@<store>.reads`` / ``@<store>.writes``
  or in a store's module: a ``store.py`` (a feature's ``store`` unit, or a
  ``store/`` folder), or any module that declares a ``Store``.
- **C22** in a store's module, a function other code can call (its name does not
  start with ``_``) that holds SQL is marked: an op that calls an unmarked one
  shows no thread to the store.
- **C23** a flow and a store do not share a name: a ``@graph`` function named as
  a ``Store`` is (``ledger``, or ``ledger_flow``). A store is a noun; a flow
  says what it does (``keep_ledger``).
- **C24** ``@op(reads=…)`` / ``@op(writes=…)``, the names kept by hand beside the
  code (a warning): declare a ``Store`` and mark the functions that touch it.

Tests and terminal tools (``scripts/``, ``tools/``) are not checked. Like
:mod:`operonx.lint.rules`, this reads source only (``ast``).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

from operonx.lint.rules import Finding, _allowed, _is_script, _is_test_file

__all__ = ["lint_stores"]

#: A SQL statement, as it starts. Prose seldom reads "insert into x" or "select … from y where".
_SQL = re.compile(
    r"\b(?:insert\s+(?:or\s+\w+\s+)?into\s+[\w\"`\[]|replace\s+into\s+[\w\"`\[]|delete\s+from\s+[\w\"`\[]"
    r"|update\s+[\w\"`\[.\]]+\s+set\s|create\s+(?:unique\s+)?(?:table|index|view)\s"
    r"|alter\s+table\s|drop\s+table\s|select\s[^;]{0,400}?\sfrom\s+[\w\"`\[(])",
    re.I | re.S,
)
_MARKS = {"reads", "writes"}


def _is_store_file(rel: Path) -> bool:
    return rel.name == "store.py" or "store" in rel.parts[:-1]


def _marked(fn: ast.AST) -> bool:
    """Does a function carry ``@<name>.reads`` or ``@<name>.writes``, with or without options
    (``@<name>.writes(idempotent=True)``, a store operation of operonx 2)?"""
    for dec in getattr(fn, "decorator_list", ()):
        if isinstance(dec, ast.Call):
            dec = dec.func
        if (
            isinstance(dec, ast.Attribute)
            and dec.attr in _MARKS
            and isinstance(dec.value, ast.Name)
        ):
            return True
    return False


def _docstring_nodes(tree: ast.AST) -> Set[int]:
    out: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None) or []
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                if isinstance(body[0].value.value, str):
                    out.add(id(body[0].value))
    return out


def _text_of(node: ast.AST) -> Optional[str]:
    """A string literal's text; an f-string's, with a word where each value goes."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "x"
            for v in node.values
        )
    return None


def _sql_lines(fn_or_module: ast.AST, docstrings: Set[int], own_only: bool) -> Iterator[int]:
    """The lines of the SQL strings under a node; with *own_only*, not those inside a function nested in it."""

    def walk(node: ast.AST) -> Iterator[int]:
        for child in ast.iter_child_nodes(node):
            if own_only and isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                continue  # a function inside this one is checked as itself
            if isinstance(child, ast.JoinedStr):
                text = _text_of(child)
                if text and _SQL.search(text):
                    yield child.lineno
                continue  # its parts are not strings of their own
            if isinstance(child, ast.Constant) and id(child) not in docstrings:
                text = _text_of(child)
                if text and _SQL.search(text):
                    yield child.lineno
            yield from walk(child)

    yield from walk(fn_or_module)


def _functions(tree: ast.AST) -> Iterator[Tuple[ast.AST, bool]]:
    """Every function, with whether it or a function round it is marked."""

    def walk(node: ast.AST, inside_marked: bool) -> Iterator[Tuple[ast.AST, bool]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                marked = inside_marked or _marked(child)
                yield child, marked
                yield from walk(child, marked)
            else:
                yield from walk(child, inside_marked)

    yield from walk(tree, False)


def _store_names(tree: ast.AST) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.args:
            callee = (
                node.func.attr
                if isinstance(node.func, ast.Attribute)
                else getattr(node.func, "id", None)
            )
            first = node.args[0]
            if (
                callee == "Store"
                and isinstance(first, ast.Constant)
                and isinstance(first.value, str)
            ):
                yield first.value.strip()


def _stores_with_no_resource(tree: ast.AST) -> List[str]:
    """The names bound to a ``Store(...)`` in this module that names no ``resource=``: in operonx 2
    such a store refuses ``@X.reads`` / ``@X.writes``, so C22 cannot ask for the mark alone."""
    out: List[str] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)):
            continue
        call = node.value
        callee = (
            call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", None)
        )
        if callee != "Store" or any(k.arg == "resource" for k in call.keywords):
            continue
        out += [t.id for t in node.targets if isinstance(t, ast.Name)]
    return out


def _is_graph(dec: ast.AST) -> bool:
    target = dec.func if isinstance(dec, ast.Call) else dec
    return (
        target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)
    ) == "graph"


def _is_op(dec: ast.AST) -> bool:
    return (
        isinstance(dec, ast.Call)
        and (
            dec.func.attr if isinstance(dec.func, ast.Attribute) else getattr(dec.func, "id", None)
        )
        == "op"
    )


def lint_stores(root: Path, files: Iterable[Path]) -> List[Finding]:
    """C21–C24 for the project at *root*, over its Python *files*."""
    root = Path(root)
    parsed: List[Tuple[Path, Path, str, ast.AST]] = []
    for path in files:
        rel = path.relative_to(root)
        if _is_test_file(rel) or _is_script(rel):
            continue
        try:
            source = path.read_text(encoding="utf-8")
            parsed.append((path, rel, source, ast.parse(source)))
        except (SyntaxError, UnicodeDecodeError):
            continue  # E00 is reported by the module rules

    stores: Dict[str, None] = {}
    for _path, _rel, _source, tree in parsed:
        stores.update(dict.fromkeys(_store_names(tree)))

    out: List[Finding] = []
    for path, rel, source, tree in parsed:
        found: List[Finding] = []
        in_src = rel.parts[0] == "src"
        # a store's module: a `store.py`, or any module that declares a Store (its schema is there too)
        store_file = _is_store_file(rel) or any(True for _ in _store_names(tree))
        docstrings = _docstring_nodes(tree)
        bare = _stores_with_no_resource(tree)
        if in_src:
            covered: Set[int] = set()
            for fn, marked in _functions(tree):
                lines = list(_sql_lines(fn, docstrings, own_only=True))
                covered.update(lines)
                if not lines or marked:
                    continue
                if not store_file:
                    found.append(
                        Finding(
                            "C21",
                            path,
                            lines[0],
                            f"SQL in {fn.name}(): keep it in the feature's store.py, in a function marked "
                            "@<store>.reads or @<store>.writes",
                        )
                    )
                elif not fn.name.startswith("_"):
                    found.append(
                        Finding(
                            "C22",
                            path,
                            fn.lineno,
                            f"{fn.name}() holds SQL and is not marked: add @<store>.reads or @<store>.writes, "
                            "or an op that calls it shows no thread to the store"
                            if not bare
                            else f"{fn.name}() holds SQL and is not an operation of {bare[0]}, which names "
                            f'no resource and so refuses @{bare[0]}.reads / .writes: give it resource="store:<name>" '
                            f"(declared in resources.yaml) and make {fn.name}(db, ...) its operation, "
                            "called with keywords",
                        )
                    )
            if not store_file:
                for line in _sql_lines(tree, docstrings, own_only=False):
                    if line not in covered:
                        found.append(
                            Finding(
                                "C21",
                                path,
                                line,
                                "SQL at module level: keep it in the feature's store.py",
                            )
                        )
                        covered.add(line)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if _is_graph(dec):
                    bare = node.name[: -len("_flow")] if node.name.endswith("_flow") else node.name
                    if node.name in stores or bare in stores:
                        found.append(
                            Finding(
                                "C23",
                                path,
                                node.lineno,
                                f"the flow {node.name} and the store {bare if bare in stores else node.name} share a "
                                "name: a store is a noun, a flow says what it does (keep_…, fetch_…, show_…)",
                            )
                        )
                elif _is_op(dec):
                    old = [k.arg for k in dec.keywords if k.arg in _MARKS]
                    if old:
                        found.append(
                            Finding(
                                "C24",
                                path,
                                dec.lineno,
                                f"@op({', '.join(f'{k}=' for k in old)}) is kept by hand: declare a Store and mark "
                                "the functions that touch it (operonx.stores); the op then declares nothing",
                                severity="warning",
                            )
                        )
        allow = _allowed(source)
        out += [f for f in found if f.rule not in allow.get(f.line, ())]
    return out
