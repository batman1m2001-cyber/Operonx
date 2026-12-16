"""The project's stores: three checks that keep the studio's picture true (``operonx.stores``).

- **C21** SQL lives in a store's own code: a string holding a SQL statement, in
  ``src/``, is inside a function marked ``@<store>.reads`` / ``@<store>.writes``
  or in a store's module: a ``store.py`` (a feature's ``store`` unit, or a
  ``store/`` folder), or any module that declares a ``Store``. And the project
  opens no database connection of its own (``sqlite3.connect``,
  ``psycopg.connect``, a pool, a redis client): the library opens a store's
  backend, from its resource (``docs/V2_SYSTEM_PLAN.md`` §11.2).
- **C22** in a store's module, a function other code can call (its name does not
  start with ``_``) that holds SQL is marked: an op that calls an unmarked one
  shows no thread to the store. And an operation opens no connection: its
  handle is the first parameter, given by the library. And the tables its SQL
  names are among its stores' ``tables=`` (the union, for a function marked by
  several stores): a table outside them is a thread the picture misses
  (a warning).
- **C23** a flow and a store do not share a name: a ``@graph`` function named as
  a ``Store`` is (``ledger``, or ``ledger_flow``). A store is a noun; a flow
  says what it does (``keep_ledger``).

Tests and terminal tools (``scripts/``, ``tools/``) are not checked. Like
:mod:`operonx.lint.rules`, this reads source only (``ast``).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

from operonx.lint.rules import Finding, _allowed, _is_script, _is_test_file

__all__ = ["connections", "lint_stores"]

#: A SQL statement, as it starts. Prose seldom reads "insert into x" or "select … from y where".
_SQL = re.compile(
    r"\b(?:insert\s+(?:or\s+\w+\s+)?into\s+[\w\"`\[]|replace\s+into\s+[\w\"`\[]|delete\s+from\s+[\w\"`\[]"
    r"|update\s+[\w\"`\[.\]]+\s+set\s|create\s+(?:unique\s+)?(?:table|index|view)\s"
    r"|alter\s+table\s|drop\s+table\s|select\s[^;]{0,400}?\sfrom\s+[\w\"`\[(])",
    re.I | re.S,
)
_MARKS = {"reads", "writes"}

#: The tables a SQL statement names: after from / join / into / update / table, a schema dropped.
#: A name straight before "(" is a function (``json_each(x)``), not a table.
_NAMED = re.compile(
    r"(?<!distinct\s)\b(?:from|join|into|update|table(?:\s+if\s+(?:not\s+)?exists)?)\s+"
    r"(?:[\"`\[]?(\w+)[\"`\]]?\.)?[\"`\[]?(\w+)\b[\"`\]]?(?!\()",
    re.I,
)
#: ``extract(year from at)``, ``substring(x from 2)``: a ``from`` inside a call names no table.
_CALL_FROM = re.compile(r"\(\s*\w+\s+from\b", re.I)
#: The names a statement makes for itself: ``with recent as (...)``.
_CTE = re.compile(r"(?:\bwith(?:\s+recursive)?|,)\s+(\w+)\s+as\s*\(", re.I)
#: Words the pattern above can catch that are no table (``do update set``, ``for update skip``).
_NOT_TABLES = frozenset(
    {"set", "select", "values", "lateral", "only", "unnest", "skip", "nowait", "of", "x"}
)
#: The catalogue a statement may read: no store's table.
_CATALOGUE = frozenset({"information_schema", "pg_catalog", "sqlite_master", "sqlite_schema"})

#: The calls that open a database connection or a pool, by the module they come from.
_CONNECTS = frozenset(
    {
        "sqlite3.connect",
        "psycopg.connect",
        "psycopg.Connection.connect",
        "psycopg.AsyncConnection.connect",
        "psycopg2.connect",
        "psycopg_pool.ConnectionPool",
        "psycopg_pool.AsyncConnectionPool",
        "asyncpg.connect",
        "asyncpg.create_pool",
        "operonx.providers.vector_stores._pg.get_pool",
        "operonx.providers.vector_stores._pg.get_sync_pool",
        # redis-py's clients, sync and asyncio, one host or a cluster
        *(
            f"{module}.{call}"
            for module in ("redis", "redis.client", "redis.asyncio", "redis.asyncio.client")
            for call in ("Redis", "StrictRedis", "from_url", "Redis.from_url", "ConnectionPool")
        ),
        *(
            f"{module}.{call}"
            for module in ("redis", "redis.cluster", "redis.asyncio", "redis.asyncio.cluster")
            for call in ("RedisCluster", "RedisCluster.from_url")
        ),
    }
)


def _bound_modules(tree: ast.AST) -> Dict[str, str]:
    """Each name an import binds, anywhere in the module, to what it is:
    ``sqlite3`` → ``sqlite3``, ``ConnectionPool`` → ``psycopg_pool.ConnectionPool``."""
    out: Dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    out[a.asname] = a.name
                else:
                    head = a.name.split(".")[0]
                    out[head] = head
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                out[a.asname or a.name] = f"{node.module}.{a.name}"
    return out


def _opens(call: ast.Call, bound: Dict[str, str]) -> Optional[str]:
    """What *call* opens a connection with (``sqlite3.connect``), or None."""
    parts: List[str] = []
    f: ast.AST = call.func
    while isinstance(f, ast.Attribute):
        parts.append(f.attr)
        f = f.value
    if not isinstance(f, ast.Name) or f.id not in bound:
        return None
    full = ".".join([bound[f.id], *reversed(parts)])
    return full if full in _CONNECTS else None


def connections(tree: ast.AST) -> Iterator[Tuple[Optional[ast.AST], ast.Call, str]]:
    """Each call in a module that opens a database connection or a pool: (the innermost
    function it is in, or None at module level; the call; what it opens with)."""
    bound = _bound_modules(tree)

    def walk(
        node: ast.AST, fn: Optional[ast.AST]
    ) -> Iterator[Tuple[Optional[ast.AST], ast.Call, str]]:
        for child in ast.iter_child_nodes(node):
            inner = child if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            if isinstance(child, ast.Call):
                what = _opens(child, bound)
                if what is not None:
                    yield fn, child, what
            yield from walk(child, inner)

    yield from walk(tree, None)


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


def _tables_named(fn: ast.AST, docstrings: Set[int]) -> Iterator[Tuple[int, str]]:
    """The tables the SQL strings of a function's own body name: (line, table), lower case."""

    def walk(node: ast.AST) -> Iterator[Tuple[int, str]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, (ast.Constant, ast.JoinedStr)) and id(child) not in docstrings:
                text = _text_of(child)
                if text and _SQL.search(text):
                    text = _CALL_FROM.sub("(", text)
                    own = {m.group(1).lower() for m in _CTE.finditer(text)}
                    for m in _NAMED.finditer(text):
                        schema, table = (m.group(1) or "").lower(), m.group(2).lower()
                        if (
                            table in own
                            or table in _NOT_TABLES
                            or schema in _CATALOGUE
                            or table in _CATALOGUE
                            or table.startswith(("sqlite_", "pg_"))
                        ):
                            continue
                        yield child.lineno, table
                if isinstance(child, ast.JoinedStr):
                    continue
            yield from walk(child)

    yield from walk(fn)


def _owners(fn: ast.AST) -> List[str]:
    """The names of the stores whose marks a function carries, top mark first."""
    out: List[str] = []
    for dec in getattr(fn, "decorator_list", ()):
        f = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(f, ast.Attribute) and f.attr in _MARKS and isinstance(f.value, ast.Name):
            out.append(f.value.id)
    return out


def _store_tables(tree: ast.AST) -> Iterator[Tuple[str, Optional[List[str]]]]:
    """Each name bound to a ``Store(...)`` here, with its ``tables=`` (None when it lists none
    as written text)."""
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)):
            continue
        call = node.value
        callee = (
            call.func.attr
            if isinstance(call.func, ast.Attribute)
            else getattr(call.func, "id", None)
        )
        if callee != "Store":
            continue
        listed = next((k.value for k in call.keywords if k.arg == "tables"), None)
        tables: Optional[List[str]] = None
        if isinstance(listed, (ast.List, ast.Tuple)) and all(
            isinstance(e, ast.Constant) and isinstance(e.value, str) for e in listed.elts
        ):
            tables = [str(e.value).lower() for e in listed.elts]  # type: ignore[attr-defined]
        for t in node.targets:
            if isinstance(t, ast.Name):
                yield t.id, tables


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
            call.func.attr
            if isinstance(call.func, ast.Attribute)
            else getattr(call.func, "id", None)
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


def lint_stores(root: Path, files: Iterable[Path]) -> List[Finding]:
    """C21–C23 for the project at *root*, over its Python *files*."""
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
    tables_of: Dict[str, Optional[List[str]]] = {}  # a Store's bound name -> its tables=
    for _path, _rel, _source, tree in parsed:
        stores.update(dict.fromkeys(_store_names(tree)))
        for bound, tables in _store_tables(tree):
            tables_of.setdefault(bound, tables)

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
            operations = {id(fn) for fn, marked in _functions(tree) if marked}
            for fn, call, what in connections(tree):
                if fn is not None and id(fn) in operations:
                    found.append(
                        Finding(
                            "C22",
                            path,
                            call.lineno,
                            f"the store operation {fn.name}() opens its own connection ({what}): "  # type: ignore[attr-defined]
                            "its handle is its first parameter, db, opened by the library on the "
                            "store's resource",
                        )
                    )
                else:
                    where = f"{fn.name}()" if fn is not None else "module level"  # type: ignore[attr-defined]
                    found.append(
                        Finding(
                            "C21",
                            path,
                            call.lineno,
                            f"{where} opens a database connection ({what}): the library opens a "
                            "store's backend from its resource (store:<name> in resources.yaml); "
                            "make the code an operation of a Store, @<store>.reads / .writes",
                        )
                    )
            for fn, marked in _functions(tree):
                owners = _owners(fn)
                listed = [tables_of.get(o) for o in owners]
                if owners and all(listed):
                    union = {t for tables in listed for t in tables or ()}
                    told: Set[str] = set()
                    for line, table in _tables_named(fn, docstrings):
                        if table in union or table in told:
                            continue
                        told.add(table)
                        found.append(
                            Finding(
                                "C22",
                                path,
                                line,
                                f"{fn.name}() names the table {table}, which the tables= of "  # type: ignore[attr-defined]
                                f"{' and '.join(owners)} do not list: the picture draws no thread "
                                "to the store that holds it. Mark the function with that store "
                                "too (@<store>.reads / .writes, stacked, on one resource), or "
                                "list the table in tables=",
                                severity="warning",
                            )
                        )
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
        allow = _allowed(source)
        out += [f for f in found if f.rule not in allow.get(f.line, ())]
    return out
