"""``operonx migrate``: what a 1.57 project must change for operonx 2.

    operonx migrate [PATH]           report: every rewrite it would make and every change
                                     to make by hand, each with file:line
    operonx migrate --write [PATH]   apply the mechanical rewrites; report the rest

It reads the project's files and never imports them. The rewrites are renames only
(``V2_BLOCKS_PLAN.md`` §4), each found with a parser and edited at its exact span, so
formatting and comments survive:

- ``Operon(graph, ...)`` is ``ExecOp(graph, ...)``, and its import;
- ``@op(door="ingress" | "egress")`` is ``@trigger`` / ``@reply``;
- the resource categories renamed in 2 (:data:`RENAMED_CATEGORIES`), in ``resources.yaml``
  and in a resource string in code;
- the transport's session names are connection names (:data:`_CONNECTION_NAMES`);
- ``[[queue]]`` is ``[[review]]`` and the review list's names (``operonx.app.evals.reviews``);
- the playground's ``Codec`` names are ``PlayCodec`` names;
- ``Service(`` is ``ServiceOp(`` and ``Job(`` is ``JobOp(``, from ``operonx.app``, in a file
  where every use is a call 2.0 takes as it is;
- the 1.7.1 import paths ``operonx.core.manifest`` / ``operonx.core.serve`` are
  ``operonx.app.manifest`` / ``operonx.app.serve``;
- the ``operonx-run`` / ``-serve`` / ``-play`` scripts are ``operonx run`` / ``serve`` /
  ``play``, in a Dockerfile, a compose file, a shell script, a Procfile or a Makefile;
- a call of a store operation (``@<store>.reads`` / ``.writes``) with positional arguments
  is a call with keywords, the operation's own parameter names (without the handle, on a
  ``Store`` with ``resource=``).

Everything else is reported with what to write instead: ``[[serve]]`` blocks,
``Application(services=, jobs=)``, a ``Service``'s ``session=`` / ``on_session=`` /
``on_close=``, ``Job`` used as a class (``isinstance``, a base),
``LLMOp(on_failure=)`` and reads of an llm's ``error``,
``@<store>.reads`` / ``.writes`` on a ``Store`` with no ``resource=``, ops with ``reads=`` /
``writes=``, every function that opens a database connection of its own (``sqlite3.connect``,
``psycopg.connect``, a pool: the library opens a store's backend), a service on a
``schedule(...)``, ``hub.keycloak()`` / ``hub.oauth2()`` and
``_keycloak_provider``, the providers' ``*_plugin`` modules, langfuse's ``parent_strategy``,
an embedding ``base_url`` that names the endpoint, and every finding of the B lint rules
(``operonx lint``). Running it twice changes nothing the second time.
"""

from __future__ import annotations

import argparse
import ast
import importlib
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

__all__ = ["Change", "main", "migrate"]

#: The playground's codecs, renamed in 2 (no old name is kept).
_PLAY_CODECS = {
    "Codec": "PlayCodec",
    "JsonCodec": "JsonPlayCodec",
    "TextCodec": "TextPlayCodec",
    "PcmCodec": "PcmPlayCodec",
}
#: The review list's names (``operonx.app.evals.queues`` is ``.reviews``).
_REVIEW_NAMES = {
    "QueueSpec": "ReviewSpec",
    "QueueItem": "ReviewItem",
    "queue_items": "review_items",
    "queue_agreement": "review_agreement",
}
_OLD_REVIEW_MODULE = "operonx.app.evals.queues"
#: The resource categories of 1.57 and their 2.0 names. Kept here only: operonx 2 reads
#: none of the old names, so this file is what knows them.
RENAMED_CATEGORIES: Dict[str, str] = {
    "embedding": "embed",
    "reranking": "rerank",
    "decision": "decide",
    "vector_store": "vector",
    "doc_store": "doc",
    "keycloak": "auth",
    "oauth2": "auth",
}
#: The transport's 1.57 "session" names, "connection" in operonx 2 (``V2_SYSTEM_PLAN.md`` §9.9).
_CONNECTION_NAMES = {
    "Session": "Connection",
    "BoundedSession": "BoundedConnection",
    "HttpSession": "HttpConnection",
    "WebSocketSession": "WebSocketConnection",
    "MemorySession": "MemoryConnection",
    "QueuedSession": "QueuedConnection",
    "JobSession": "JobConnection",
    "PlaySession": "PlayConnection",
    "serve_session": "serve_connection",
}
#: The application layer's 1.7.1 import paths (``operonx.core.*``), gone in operonx 2.
_MOVED_MODULES = {
    "operonx.core.manifest": "operonx.app.manifest",
    "operonx.core.serve": "operonx.app.serve",
}
#: Where a deployment starts the server: the ``operonx-<command>`` scripts are gone in 2.
_SCRIPT_FILES = (
    "Dockerfile*",
    "*.dockerfile",
    "docker-compose*.yml",
    "docker-compose*.yaml",
    "compose*.yml",
    "compose*.yaml",
    "*.sh",
    "Procfile",
    "Makefile",
)
_DOORS = {"ingress": "trigger", "egress": "reply"}


@dataclass(frozen=True)
class Change:
    """One thing to change: a rewrite ``--write`` makes, or a report to act on by hand."""

    kind: str
    file: Path
    line: int
    message: str
    rewrite: bool


def _is_module(*names: str) -> Callable[[str], bool]:
    def match(module: str) -> bool:
        return any(module == n or module.startswith(n + ".") for n in names)

    return match


# ── exact spans ─────────────────────────────────────────────────────────────


class _Source:
    """A file's bytes, with the edits made to it at exact spans."""

    def __init__(self, path: Path, data: bytes) -> None:
        self.path = path
        self.data = data
        self.starts = [0]
        for i, b in enumerate(data):
            if b == 0x0A:
                self.starts.append(i + 1)
        self.edits: Dict[Tuple[int, int], bytes] = {}
        self.newline = b"\r\n" if b"\r\n" in data else b"\n"

    def at(self, line: int, col: int) -> int:
        return self.starts[line - 1] + col

    def span(self, node: ast.AST) -> Tuple[int, int]:
        return (
            self.at(node.lineno, node.col_offset),  # type: ignore[attr-defined]
            self.at(node.end_lineno, node.end_col_offset),  # type: ignore[attr-defined]
        )

    def text(self, start: int, end: int) -> str:
        return self.data[start:end].decode("utf-8")

    def edit(self, start: int, end: int, new: str) -> None:
        self.edits[(start, end)] = new.encode("utf-8")

    def result(self) -> bytes:
        out, last = [], 0
        for (start, end), new in sorted(self.edits.items()):
            if start < last:  # overlapping: the first edit wins
                continue
            out.append(self.data[last:start])
            out.append(new)
            last = end
        out.append(self.data[last:])
        return b"".join(out)


def _dotted(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _dotted(node.value)
        return f"{head}.{node.attr}" if head else None
    return None


def _call_name(call: ast.Call) -> str:
    f = call.func
    if isinstance(f, ast.Attribute) and f.attr == "of":
        f = f.value
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return ""


def _remove_alias(src: _Source, stmt: ast.ImportFrom, alias: ast.alias) -> None:
    """Take one name out of a ``from ... import`` that keeps others."""
    i = stmt.names.index(alias)
    start, end = src.span(alias)
    if i + 1 < len(stmt.names):
        end = src.span(stmt.names[i + 1])[0]
    else:
        start = src.span(stmt.names[i - 1])[1]
    src.edit(start, end, "")


# ── renames of imported names ───────────────────────────────────────────────


def _rename_imported(
    tree: ast.AST,
    src: _Source,
    modules: Callable[[str], bool],
    table: Dict[str, str],
    kind: str,
    out: List[Change],
) -> None:
    """Rename *table*'s names imported from *modules*: the import, each use, and
    ``module.Name`` where ``module`` is one of them."""
    bound: Dict[str, str] = {}
    module_names: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            here = {a.name for a in node.names}
            for a in node.names:
                if modules(node.module) and a.name in table:
                    new = table[a.name]
                    if new in here and a.asname is None:
                        _remove_alias(src, node, a)
                    else:
                        start, _ = src.span(a)
                        src.edit(start, start + len(a.name.encode()), new)
                    if a.asname is None:
                        bound[a.name] = new
                    out.append(Change(kind, src.path, a.lineno, f"{a.name} is {new}", True))
                elif modules(f"{node.module}.{a.name}"):
                    module_names.add(a.asname or a.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                if modules(a.name):
                    module_names.add(a.asname or a.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in bound:
            start, end = src.span(node)
            src.edit(start, end, bound[node.id])
            out.append(Change(kind, src.path, node.lineno, f"{node.id} is {bound[node.id]}", True))
        elif (
            isinstance(node, ast.Attribute)
            and node.attr in table
            and _dotted(node.value) in module_names
        ):
            _, end = src.span(node)
            src.edit(end - len(node.attr.encode()), end, table[node.attr])
            out.append(
                Change(kind, src.path, node.lineno, f"{node.attr} is {table[node.attr]}", True)
            )


def _review_module(tree: ast.AST, src: _Source, out: List[Change]) -> None:
    """``from operonx.app.evals.queues import ...`` reads from ``.reviews``."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == _OLD_REVIEW_MODULE:
            start, end = src.span(node)
            m = re.match(
                rb"from\s+(operonx\s*\.\s*app\s*\.\s*evals\s*\.\s*queues)\b", src.data[start:end]
            )
            if m:
                src.edit(start + m.start(1), start + m.end(1), "operonx.app.evals.reviews")
                out.append(
                    Change(
                        "review",
                        src.path,
                        node.lineno,
                        "operonx.app.evals.queues is .reviews",
                        True,
                    )
                )


def _moved_modules(tree: ast.AST, src: _Source, out: List[Change]) -> None:
    """``from operonx.core.serve... import`` reads from ``operonx.app.serve...``."""
    for node in ast.walk(tree):
        if not isinstance(node, (ast.ImportFrom, ast.Import)):
            continue
        names = (
            [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else [a.name for a in node.names]
        )
        for module in names:
            old = next((o for o in _MOVED_MODULES if _is_module(o)(module)), None)
            if old is None:
                continue
            new = _MOVED_MODULES[old] + module[len(old) :]
            if isinstance(node, ast.Import) or node.level:
                out.append(
                    Change("moved-module", src.path, node.lineno, f"{module} is {new}", False)
                )
                continue
            start, end = src.span(node)
            pattern = (
                rb"from\s+("
                + rb"\s*\.\s*".join(re.escape(p.encode()) for p in module.split("."))
                + rb")\b"
            )
            m = re.match(pattern, src.data[start:end])
            if m:
                src.edit(start + m.start(1), start + m.end(1), new)
                out.append(
                    Change("moved-module", src.path, node.lineno, f"{module} is {new}", True)
                )


# ── doors ───────────────────────────────────────────────────────────────────


def _doors(tree: ast.AST, src: _Source, out: List[Change]) -> None:
    """``@op(door="ingress")`` is ``@trigger``; ``door="egress"`` is ``@reply``."""
    op_imports: List[Tuple[ast.ImportFrom, ast.alias]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            if _is_module("operonx")(node.module):
                op_imports += [(node, a) for a in node.names if a.name == "op" and a.asname is None]
    if not op_imports:
        return
    rewritten: Set[int] = set()
    needed: List[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not (
                isinstance(dec, ast.Call) and isinstance(dec.func, ast.Name) and dec.func.id == "op"
            ):
                continue
            door = next((k for k in dec.keywords if k.arg == "door"), None)
            if door is None or not isinstance(door.value, ast.Constant):
                continue
            new = _DOORS.get(door.value.value)
            if new is None:
                continue
            taken = [k.arg for k in dec.keywords if k.arg in ("reads", "writes", "session")]
            if taken:
                out.append(
                    Change(
                        "door",
                        src.path,
                        dec.lineno,
                        f'@op(door="{door.value.value}", {taken[0]}=...) on {node.name}: a door '
                        f"names no store; when it is the caller's connection write @{new}, else "
                        "it is a store operation (@<store>.writes)",
                        False,
                    )
                )
                continue
            rest = [*dec.args, *[k for k in dec.keywords if k is not door]]
            if not rest:
                start, end = src.span(dec)
                src.edit(start, end, new)
            else:
                start, end = src.span(dec.func)
                src.edit(start, end, new)
                d_start, d_end = src.span(door)
                after = [src.span(n)[0] for n in rest if src.span(n)[0] > d_start]
                if after:
                    src.edit(d_start, min(after), "")
                else:
                    src.edit(max(src.span(n)[1] for n in rest), d_end, "")
            rewritten.add(id(dec.func))
            if new not in needed:
                needed.append(new)
            out.append(
                Change(
                    "door", src.path, dec.lineno, f'@op(door="{door.value.value}") is @{new}', True
                )
            )
    if not needed:
        return
    have = {
        a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names
    }
    needed = [n for n in needed if n not in have]
    if not needed:
        return
    stmt, alias = op_imports[0]
    still = any(
        isinstance(n, ast.Name) and n.id == "op" and id(n) not in rewritten for n in ast.walk(tree)
    )
    try:
        exports = importlib.import_module(stmt.module or "")
        here = all(hasattr(exports, n) for n in needed)
    except Exception:  # noqa: BLE001 — an operonx module this version lacks
        here = False
    start, end = src.span(alias)
    if here:
        src.edit(start, end, ", ".join((["op"] if still else []) + needed))
    else:
        if not still and len(stmt.names) > 1:
            _remove_alias(src, stmt, alias)
        line_end = src.span(stmt)[1]
        nl = src.newline.decode()
        src.edit(line_end, line_end, f"{nl}from operonx import {', '.join(needed)}")


# ── the 1.x entries ─────────────────────────────────────────────────────────

#: ``Service`` and ``Job``, as 1.57 exported them, and their 2.0 names (``operonx.app``).
_ENTRIES = {"Service": "ServiceOp", "Job": "JobOp"}
_ENTRY_MODULES = _is_module("operonx")
#: A service's hooks, gone in 2.0, and what to write instead.
_HOOKS = {
    "on_session": "the graph's parameters are the connection's data (its query, bound and "
    "refused by the door), and its first op opens what a run needs",
    "on_close": "`END >> op` in the graph runs once however the run ended",
    "session": "a websocket is one run per connection, an http door one per request",
}


def _in_strings(src: _Source) -> Set[int]:
    """The lines that continue one string token (a triple-quoted string): its text, not code."""
    import io
    import tokenize

    lines: Set[int] = set()
    opened: List[int] = []
    try:
        for tok in tokenize.tokenize(io.BytesIO(src.data).readline):
            name = tokenize.tok_name[tok.type]
            if name == "FSTRING_START":
                opened.append(tok.start[0])
            elif name == "FSTRING_END" and opened:
                lines.update(range(opened.pop() + 1, tok.end[0] + 1))
            elif tok.type == tokenize.STRING and tok.end[0] > tok.start[0]:
                lines.update(range(tok.start[0] + 1, tok.end[0] + 1))
    except (tokenize.TokenError, SyntaxError):
        pass
    return lines


def _realign(src: _Source, call: ast.Call, delta: int) -> None:
    """The lines of *call* aligned on its open parenthesis move with it when its name
    grows by *delta* (``Job(`` to ``JobOp(``). Only when the first line after the name's
    is aligned there; a line inside a multi-line string is never touched."""
    first = call.func.end_lineno + 1  # type: ignore[attr-defined]
    if delta <= 0 or call.end_lineno < first:  # type: ignore[attr-defined]
        return
    col = call.func.end_col_offset + 1  # type: ignore[attr-defined]

    def indent(line: int) -> int:
        start = src.starts[line - 1]
        end = src.starts[line] if line < len(src.starts) else len(src.data)
        text = src.data[start:end]
        return len(text) - len(text.lstrip(b" ")) if text.strip() else -1

    if indent(first) != col:
        return
    inside = _in_strings(src)
    for line in range(first, call.end_lineno + 1):  # type: ignore[attr-defined]
        if line not in inside and indent(line) >= col:
            at = src.starts[line - 1]
            src.edit(at, at, " " * delta)


def _entries(tree: ast.AST, src: _Source, out: List[Change]) -> None:
    """``Service(`` is ``ServiceOp(`` and ``Job(`` is ``JobOp(``, imported from
    ``operonx.app``: a rename when every use of the name in the file is a call
    that 2.0 takes as it is. A ``Service`` with ``session=`` / ``on_session=`` /
    ``on_close=``, or a use that is not a call (``isinstance``, a subclass), is
    reported and the file's name is left as it is."""
    imports: Dict[str, List[Tuple[ast.ImportFrom, ast.alias]]] = {}
    modules: Set[str] = set()  # local names of ``operonx.app`` as a module: ``app.Service(``
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                if _ENTRY_MODULES(node.module) and a.name in _ENTRIES:
                    imports.setdefault(a.name, []).append((node, a))
                elif node.module == "operonx" and a.name == "app":
                    modules.add(a.asname or a.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "operonx.app" and a.asname:
                    modules.add(a.asname)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    for old, new in _ENTRIES.items():
        bound = {a.asname or a.name: (stmt, a) for stmt, a in imports.get(old, [])}
        named = [
            n.func
            for n in calls
            if isinstance(n.func, ast.Attribute)
            and n.func.attr == old
            and _dotted(n.func.value) in modules
        ]
        if not bound and not named:
            continue
        safe, blocked = [], False
        call_of = {id(n.func): n for n in calls}
        uses = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id in bound]
        for use in uses + named:
            call = call_of.get(id(use))
            if call is None:
                out.append(
                    Change(
                        "entry",
                        src.path,
                        use.lineno,
                        f"{old} is not public in operonx 2: an entry is {new}(...) in the "
                        f"project's @operon; the base class is operonx.app.jobs.job.Job"
                        if old == "Job"
                        else f"{old} is not public in operonx 2: an entry is {new}(...)",
                        False,
                    )
                )
                blocked = True
                continue
            hooks = [k for k in call.keywords if k.arg in _HOOKS]
            for k in hooks:
                out.append(
                    Change(
                        "service-hook",
                        src.path,
                        k.value.lineno,
                        f"{old}({k.arg}=) is gone in operonx 2: {_HOOKS[k.arg]}",
                        False,
                    )
                )
            blocked = blocked or bool(hooks)
            safe.append(use)
        if blocked:
            continue  # the file is changed by hand first; then the rename is safe
        for use in safe:
            if isinstance(use, ast.Name) and use.id != old:
                continue  # ``Service as S``: the import is renamed, ``S(`` stays
            start, end = src.span(use)
            src.edit(end - len(old.encode()), end, new)
            _realign(src, call_of[id(use)], len(new) - len(old))
            out.append(Change("entry", src.path, use.lineno, f"{old}( is {new}(", True))
        nl = src.newline.decode()
        for stmt, alias in imports.get(old, []):
            here = {a.asname or a.name for a in stmt.names}
            start, end = src.span(alias)
            text = new + (f" as {alias.asname}" if alias.asname else "")
            if stmt.module == "operonx.app":
                if new in here and alias.asname is None:
                    _remove_alias(src, stmt, alias)
                else:
                    src.edit(start, end, text)
            elif len(stmt.names) == 1:
                s_start, s_end = src.span(stmt)
                src.edit(s_start, s_end, f"from operonx.app import {text}")
            else:
                _remove_alias(src, stmt, alias)
                line_end = src.span(stmt)[1]
                src.edit(line_end, line_end, f"{nl}from operonx.app import {text}")
            out.append(
                Change("entry", src.path, stmt.lineno, f"{old} is {new} (operonx.app)", True)
            )


# ── resource categories ─────────────────────────────────────────────────────


def _categories() -> Dict[str, str]:
    return dict(RENAMED_CATEGORIES)


def _renamed_key(value: str, renamed: Dict[str, str]) -> Optional[str]:
    category, sep, name = value.partition(":")
    if sep and category in renamed and name and not re.search(r"\s", name):
        return f"{renamed[category]}:{name}"
    return None


def _code_categories(
    tree: ast.AST, src: _Source, declared: Set[str], renamed: Dict[str, str], out: List[Change]
) -> None:
    """A resource string with an old category: the value of ``resource=``, or a string
    that is a key the project's resources.yaml declares under its old category."""
    named: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            named |= {
                id(k.value)
                for k in node.keywords
                if k.arg == "resource" and isinstance(k.value, ast.Constant)
            }
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            _fstring_category(node, src, renamed, out)
            continue
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        prefix = node.value[:-1] if node.value.endswith(":") else None
        if prefix in renamed:  # ``key.startswith("vector_store:")``: the category's own prefix
            new = f"{renamed[prefix]}:"
        elif id(node) not in named and node.value not in declared:
            continue
        else:
            new = _renamed_key(node.value, renamed)
        if new is None:
            continue
        start, end = src.span(node)
        text = src.text(start, end)
        if len(text) < 2 or text[0] not in "'\"" or text[1:-1] != node.value:
            continue  # a prefixed, escaped or concatenated literal: leave it
        src.edit(start, end, text[0] + new + text[-1])
        out.append(Change("category", src.path, node.lineno, f"{node.value!r} is {new!r}", True))


#: An f-string that is a resource key built from its name: ``f"embedding:{name}"``.
_FSTRING_KEY = re.compile(r"""^([fFrR]{1,2})('''|\"\"\"|'|")([A-Za-z_]\w*):\{""")


def _fstring_category(
    node: ast.JoinedStr, src: _Source, renamed: Dict[str, str], out: List[Change]
) -> None:
    """``f"embedding:{name}"`` is ``f"embed:{name}"``: an f-string that starts with an old
    category and its colon, the name the first thing put in. An old category met later
    in an f-string (a message) is left as written."""
    values = node.values
    if len(values) < 2 or not isinstance(values[1], ast.FormattedValue):
        return
    first = values[0]
    if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
        return
    category = first.value[:-1]
    if not first.value.endswith(":") or category not in renamed:
        return
    start, end = src.span(node)
    m = _FSTRING_KEY.match(src.text(start, end))
    if m is None or m.group(3) != category:
        return
    at = start + m.start(3)
    src.edit(at, at + len(category), renamed[category])
    out.append(
        Change(
            "category",
            src.path,
            node.lineno,
            f"f'{category}:{{…}}' is f'{renamed[category]}:{{…}}'",
            True,
        )
    )


_AUTH_OLD = {"keycloak", "oauth2"}


def _yaml_keys(text: str) -> Tuple[Set[str], Set[str], Dict[str, dict]]:
    """The flat ``category:name`` keys, the nested categories, and each flat entry."""
    import yaml

    try:
        raw = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        return set(), set(), {}
    if not isinstance(raw, dict):
        return set(), set(), {}
    flat, nested, entries = set(), set(), {}
    for key, value in raw.items():
        key = str(key)
        if ":" in key:
            flat.add(key)
            entries[key] = value if isinstance(value, dict) else {}
        elif isinstance(value, dict):
            nested.add(key)
            for name in value:
                flat.add(f"{key}:{name}")
    return flat, nested, entries


def _yaml(path: Path, renamed: Dict[str, str], out: List[Change]) -> Tuple[bytes, bytes]:
    data = path.read_bytes()
    text = data.decode("utf-8")
    flat, nested, entries = _yaml_keys(text)
    lines = text.splitlines(keepends=True)
    top = {str(k).split(":", 1)[0] for k in flat if ":" in str(k)} | nested
    result: List[str] = []
    for i, line in enumerate(lines, 1):
        body = line.rstrip("\r\n")
        ending = line[len(body) :]
        m = re.match(r"^([A-Za-z_][\w-]*):([^\s:#][^\s#]*?)(\s*:.*)$", body)
        if m and f"{m.group(1)}:{m.group(2)}" in flat and m.group(1) in renamed:
            old = f"{m.group(1)}:{m.group(2)}"
            new = _renamed_key(old, renamed)
            result.append(f"{new}{m.group(3)}{ending}")
            out.append(Change("category", path, i, f"{old} is {new}", True))
            if m.group(1) in _AUTH_OLD and "api_type" not in entries.get(old, {}):
                nxt = next(
                    (x for x in lines[i:] if x.strip() and not x.lstrip().startswith("#")), ""
                )
                indent = re.match(r"^([ \t]*)", nxt).group(1)  # type: ignore[union-attr]
                if indent and m.group(3).strip() == ":":
                    result.append(f"{indent}api_type: {m.group(1)}{ending or chr(10)}")
                else:
                    out.append(
                        Change(
                            "category",
                            path,
                            i,
                            f"{new} names api_type: {m.group(1)}; add it",
                            False,
                        )
                    )
            continue
        m = re.match(r"^([A-Za-z_][\w-]*):(\s*(#.*)?)$", body)
        if m and m.group(1) in nested and m.group(1) in renamed:
            new_cat = renamed[m.group(1)]
            if m.group(1) in _AUTH_OLD or new_cat in top:
                out.append(
                    Change(
                        "category",
                        path,
                        i,
                        f"{m.group(1)}: is {new_cat}: in operonx 2; rename it by hand"
                        + (
                            f" (an auth: entry names api_type: {m.group(1)})"
                            if m.group(1) in _AUTH_OLD
                            else f" ({new_cat}: is here too)"
                        ),
                        False,
                    )
                )
                result.append(line)
                continue
            result.append(f"{new_cat}:{m.group(2)}{ending}")
            out.append(Change("category", path, i, f"{m.group(1)}: is {new_cat}:", True))
            continue
        m = re.match(r"^(.*?(?::|-)\s+)(['\"]?)([A-Za-z_][\w-]*:[^\s'\"#]+)\2(\s*(#.*)?)$", body)
        if m and m.group(3) in flat:
            new = _renamed_key(m.group(3), renamed)
            if new:
                result.append(f"{m.group(1)}{m.group(2)}{new}{m.group(2)}{m.group(4)}{ending}")
                out.append(Change("category", path, i, f"{m.group(3)} is {new}", True))
                continue
        result.append(line)
    return data, "".join(result).encode("utf-8")


# ── operonx.toml ────────────────────────────────────────────────────────────


def _toml(path: Path, out: List[Change]) -> Tuple[bytes, bytes]:
    data = path.read_bytes()
    lines = data.decode("utf-8").splitlines(keepends=True)
    result = []
    for i, line in enumerate(lines, 1):
        m = re.match(r"^(\s*)\[\[queue\]\]", line)
        if m:
            line = line[: m.end(1)] + "[[review]]" + line[m.end() :]
            out.append(Change("review", path, i, "[[queue]] is [[review]]", True))
        elif re.match(r"^\s*\[\[serve\]\]", line):
            out.append(
                Change(
                    "serve-block",
                    path,
                    i,
                    "[[serve]] is gone: declare the service in Python, ServiceOp(name, trigger, "
                    "graph=...) in the project's @operon",
                    False,
                )
            )
        result.append(line)
    return data, "".join(result).encode("utf-8")


def _scripts(path: Path, out: List[Change]) -> Tuple[bytes, bytes]:
    """``operonx-serve`` is ``operonx serve``: in an exec form (``["operonx-serve", ...]``)
    it is two words, ``"operonx", "serve"``; an item of a YAML list is reported."""
    data = path.read_bytes()
    try:
        lines = data.decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        return data, data
    result = []
    for i, line in enumerate(lines, 1):
        if re.match(r"^\s*-\s+['\"]?operonx-(run|serve|play)\b", line):
            out.append(
                Change(
                    "script",
                    path,
                    i,
                    "operonx-<command> is gone: two items, operonx and the command",
                    False,
                )
            )
            result.append(line)
            continue
        new = re.sub(r"([\"'])operonx-(run|serve|play)\1", r"\1operonx\1, \1\2\1", line)
        new = re.sub(r"(?<![\w.-])operonx-(run|serve|play)\b(?!-)", r"operonx \1", new)
        if new != line:
            for m in re.finditer(r"operonx-(run|serve|play)\b", line):
                out.append(Change("script", path, i, f"{m.group(0)} is operonx {m.group(1)}", True))
        result.append(new)
    return data, "".join(result).encode("utf-8")


def _yaml_reports(path: Path, out: List[Change]) -> None:
    """What a ``resources.yaml`` must change by hand: an embedding ``base_url`` that names
    the endpoint (operonx 2 refuses it), langfuse's ``parent_strategy`` (gone)."""
    current = ""
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        top = re.match(r"^([A-Za-z_][\w-]*)(:[^\s:#][^\s#]*?)?\s*:", line)
        if top:
            current = top.group(1)
            continue
        if re.match(r"^\s+parent_strategy\s*:", line):
            out.append(
                Change(
                    "langfuse-parent-strategy",
                    path,
                    i,
                    "parent_strategy is gone (it was ignored): remove it",
                    False,
                )
            )
        m = re.match(r"^\s+base_url\s*:\s*['\"]?(\S+?)/embeddings/?['\"]?\s*(#.*)?$", line)
        if m and current in ("embedding", "embed"):
            out.append(
                Change(
                    "embed-endpoint",
                    path,
                    i,
                    f"base_url names the endpoint: give the API root {m.group(1)!r} (the client adds /embeddings; a vllm entry keeps its exact URL)",
                    False,
                )
            )


# ── reports ─────────────────────────────────────────────────────────────────


#: Names operonx took away, and what does their work now.
_GONE = {
    "SCRATCH": "what the blocks of a run share is a @board class, asked for by a parameter's "
    "type (operonx know board)",
    "scratch_active": "give the op its board: my_op.__wrapped__(..., board=MyBoard())",
    "current_connection": "read run_context().connection",
    "current_session": "read run_context().connection",
    "CONNECTION_KEY": "start the run with connection=",
    "SESSION_KEY": "start the run with connection=",
}


def _gone(tree: ast.AST, path: Path, out: List[Change]) -> None:
    """Names imported from operonx that are gone and that no rename replaces."""

    def say(line: int, what: str, fix: str) -> None:
        out.append(Change("gone", path, line, f"{what} is gone: {fix}", False))

    typed = "ask for the board by a parameter's type (`board: MyBoard`)"

    def constant(node: ast.AST) -> str:
        """The name of a session as projects write one: a constant, ``CALL``."""
        name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")
        return name if isinstance(node, (ast.Name, ast.Attribute)) and name.isupper() else ""

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for deco in node.decorator_list:
                at = deco.func if isinstance(deco, ast.Call) else deco
                if isinstance(at, ast.Attribute) and at.attr in ("reads", "writes"):
                    if constant(at.value):
                        say(
                            deco.lineno,
                            f"@{constant(at.value)}.{at.attr}",
                            f"write @op and {typed}",
                        )
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "session" and constant(value):
                    say(key.lineno, f'"session": {constant(value)}', typed)
        if isinstance(node, ast.Call):
            for k in node.keywords:
                if k.arg == "session" and constant(k.value):
                    say(k.value.lineno, f"session={constant(k.value)}", typed)
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "operonx":
            for alias in node.names:
                if alias.name in _GONE:
                    say(node.lineno, alias.name, _GONE[alias.name])
                elif alias.name == "Session" and node.module in ("operonx", "operonx.sessions"):
                    say(
                        node.lineno,
                        "Session",
                        "write a @board class with its fields; @<session>.reads / .writes is an "
                        "@op with a parameter of that type",
                    )
        elif isinstance(node, ast.Call):
            named = node.func.attr if isinstance(node.func, ast.Attribute) else ""
            if named in ("run", "start", "stream", "invoke"):
                for k in node.keywords:
                    if k.arg == "scratch":
                        say(
                            node.lineno, "scratch=", "give boards=[...], connection=, now= or seed="
                        )


def _reports(tree: ast.AST, path: Path, out: List[Change]) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _call_name(node)
            kws = {k.arg for k in node.keywords}
            if name == "Application" and kws & {"services", "jobs"}:
                out.append(
                    Change(
                        "application",
                        path,
                        node.lineno,
                        "Application(services=, jobs=): declare the project with @operon, each "
                        "service a ServiceOp(...) and each job a JobOp(...), and name the "
                        "function in operonx.toml [project] app",
                        False,
                    )
                )
            if name in ("Service", "ServiceOp") and any(
                isinstance(a, ast.Call) and _call_name(a) == "schedule"
                for a in [*node.args, *(k.value for k in node.keywords)]
            ):
                out.append(
                    Change(
                        "service-schedule",
                        path,
                        node.lineno,
                        "a service has no schedule in operonx 2: a clock runs a job, "
                        "JobOp(name, graph=..., schedule=schedule(...))",
                        False,
                    )
                )
            if "parent_strategy" in kws:
                out.append(
                    Change(
                        "langfuse-parent-strategy",
                        path,
                        node.lineno,
                        "parent_strategy= is gone (it was ignored): remove it",
                        False,
                    )
                )
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in ("keycloak", "oauth2") and node.args:
                out.append(
                    Change(
                        "auth-accessor",
                        path,
                        node.lineno,
                        f'hub.{f.attr}(name) is gone: hub.get("auth:<name>") '
                        f"(the entry is auth:<name> with api_type: {f.attr})",
                        False,
                    )
                )
            if name == "LLMOp" and "on_failure" in kws:
                out.append(
                    Change(
                        "llm-on-failure",
                        path,
                        node.lineno,
                        "LLMOp(on_failure=) is gone: wire llm.on_error(handler) and read its "
                        "`failed`, or let the run's errors= setting take it",
                        False,
                    )
                )
        if isinstance(node, ast.Attribute) and node.attr == "_keycloak_provider":
            out.append(
                Change(
                    "auth-accessor",
                    path,
                    node.lineno,
                    "_keycloak_provider is _token_provider",
                    False,
                )
            )
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
            "operonx.providers.registry"
        ):
            plugins = [a.name for a in node.names if a.name.endswith("_plugin")]
            if plugins or (node.module or "").endswith("_plugin"):
                out.append(
                    Change(
                        "provider-plugin",
                        path,
                        node.lineno,
                        "the *_plugin modules are gone: importing operonx.providers registers "
                        "every category (operonx.providers.registry.register_categories)",
                        False,
                    )
                )
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and _call_name(dec) in (
                    "op",
                    "trigger",
                    "reply",
                    "transform",
                ):
                    taken = [k.arg for k in dec.keywords if k.arg in ("reads", "writes")]
                    if taken:
                        out.append(
                            Change(
                                "op-reads-writes",
                                path,
                                dec.lineno,
                                f"{node.name} has {'= / '.join(taken)}=: declare a Store "
                                f'(Store(name, resource="store:<name>")) and make it one of its '
                                "operations, @<store>.reads / @<store>.writes",
                                False,
                            )
                        )
            llms: Set[str] = set()
            for n in ast.walk(node):
                if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call):
                    if _call_name(n.value) == "LLMOp":
                        llms |= {t.id for t in n.targets if isinstance(t, ast.Name)}
            for n in ast.walk(node):
                if (
                    isinstance(n, ast.Subscript)
                    and isinstance(n.value, ast.Name)
                    and n.value.id in llms
                    and isinstance(n.slice, ast.Constant)
                    and n.slice.value == "error"
                ):
                    out.append(
                        Change(
                            "llm-error-output",
                            path,
                            n.lineno,
                            f"{n.value.id}['error']: an llm has no error output in operonx 2; "
                            "its failure goes to llm.on_error(handler) (`failed`)",
                            False,
                        )
                    )


def _stores(trees: Dict[Path, ast.AST], out: List[Change]) -> None:
    """A ``Store`` with no ``resource=`` whose functions are marked ``.reads`` / ``.writes``."""
    bare: Dict[str, Tuple[Path, int]] = {}
    for path, tree in trees.items():
        for node in getattr(tree, "body", []):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and _call_name(node.value) == "Store"
                and "resource" not in {k.arg for k in node.value.keywords}
            ):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        bare[t.id] = (path, node.lineno)
    marks: Counter = Counter()
    for tree in trees.values():
        for node in ast.walk(tree):
            for dec in getattr(node, "decorator_list", []):
                f = dec.func if isinstance(dec, ast.Call) else dec
                if isinstance(f, ast.Attribute) and f.attr in ("reads", "writes"):
                    if isinstance(f.value, ast.Name) and f.value.id in bare:
                        marks[f.value.id] += 1
    for name, n in sorted(marks.items()):
        path, line = bare[name]
        out.append(
            Change(
                "store-no-resource",
                path,
                line,
                f"{name} marks {n} function(s) .reads / .writes and names no resource: give it "
                f'resource="store:<name>" (and tables=), so each is an operation of the store: '
                f"its first parameter is the handle, and it is called with keywords only",
                False,
            )
        )


# ── a store's operations ────────────────────────────────────────────────────


def _module_name(path: Path, root: Path) -> str:
    return ".".join(path.relative_to(root).with_suffix("").parts)


def _module_file(name: str, modules: Dict[str, Path]) -> Optional[Path]:
    """The project file an import names: the module whose path ends with its parts
    (``ledger.store`` is ``src/ledger/store.py``), when exactly one does."""
    found = [p for m, p in modules.items() if m == name or m.endswith("." + name)]
    if not found:
        found = [p for m, p in modules.items() if m.endswith("." + name + ".__init__")]
    return found[0] if len(found) == 1 else None


def _operations(trees: Dict[Path, ast.AST]) -> Dict[Path, Dict[str, List[str]]]:
    """Each store operation, by its file and name: the parameters a call gives
    positionally (the handle left out on a ``Store`` with ``resource=``)."""
    handled: Dict[str, bool] = {}
    for tree in trees.values():
        for node in getattr(tree, "body", []):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                if _call_name(node.value) == "Store":
                    has = "resource" in {k.arg for k in node.value.keywords}
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            handled[t.id] = handled.get(t.id, False) or has
    out: Dict[Path, Dict[str, List[str]]] = {}
    for path, tree in trees.items():
        for node in getattr(tree, "body", []):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                f = dec.func if isinstance(dec, ast.Call) else dec
                if (
                    isinstance(f, ast.Attribute)
                    and f.attr in ("reads", "writes")
                    and isinstance(f.value, ast.Name)
                    and f.value.id in handled
                ):
                    params = [a.arg for a in node.args.posonlyargs + node.args.args]
                    out.setdefault(path, {})[node.name] = (
                        params[1:] if handled[f.value.id] else params
                    )
    return out


def _operation_calls(
    tree: ast.AST,
    src: _Source,
    modules: Dict[str, Path],
    operations: Dict[Path, Dict[str, List[str]]],
    out: List[Change],
) -> None:
    """A store operation called with positional arguments is called with keywords."""
    if not operations:
        return
    names: Dict[str, List[str]] = dict(operations.get(src.path, {}))  # name -> parameters
    owners: Dict[str, Dict[str, List[str]]] = {}  # a module's local name -> its operations
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                local = a.asname or a.name
                inner = _module_file(f"{node.module}.{a.name}", modules)  # `from x import store`
                if inner is not None and inner in operations:
                    owners[local] = operations[inner]
                    continue
                file = _module_file(node.module, modules)
                if file is not None and a.name in operations.get(file, {}):
                    names[local] = operations[file][a.name]
        elif isinstance(node, ast.Import):
            for a in node.names:
                file = _module_file(a.name, modules)
                if file in operations:
                    owners[a.asname or a.name] = operations[file]
    if not names and not owners:
        return
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        f = node.func
        params: Optional[List[str]] = None
        if isinstance(f, ast.Name):
            params = names.get(f.id)
        elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            params = owners.get(f.value.id, {}).get(f.attr)
        if params is None:
            continue
        given = {k.arg for k in node.keywords}
        args = node.args
        if (
            len(args) > len(params)
            or any(isinstance(a, (ast.Starred, ast.GeneratorExp)) for a in args)
            or given & set(params[: len(args)])
        ):
            continue
        start = src.at(f.end_lineno, f.end_col_offset)  # type: ignore[attr-defined]
        edits = []
        for i, arg in enumerate(args):
            a_start, a_end = src.span(arg)
            before = src.data[start:a_start].decode("utf-8").strip()
            if before != ("(" if i == 0 else ","):
                edits = []  # a parenthesized argument: left as it is
                break
            edits.append((a_start, a_end, f"{params[i]}={src.text(a_start, a_end)}"))
            start = a_end
        if not edits:
            continue
        for a_start, a_end, text in edits:
            src.edit(a_start, a_end, text)
        name = f.id if isinstance(f, ast.Name) else f.attr  # type: ignore[union-attr]
        out.append(
            Change(
                "operation-keywords",
                src.path,
                node.lineno,
                f"{name}(...) is a store operation: called with keywords "
                f"({', '.join(params[: len(args)])}), as operonx 2 calls it",
                True,
            )
        )


def _connections(path: Path, root: Path, tree: ast.AST, out: List[Change]) -> None:
    """Each function (or module) that opens a database connection of its own."""
    from operonx.lint.rules import _is_test_file
    from operonx.lint.stores import connections

    if _is_test_file(path.relative_to(root)):
        return
    seen: Set[int] = set()
    for fn, call, what in connections(tree):
        if id(fn) in seen:
            continue
        seen.add(id(fn))
        where = f"{fn.name}()" if fn is not None else "module level"  # type: ignore[attr-defined]
        out.append(
            Change(
                "store-connection",
                path,
                call.lineno,
                f"{where} opens a database connection of its own ({what}): in operonx 2 the "
                "library opens a store's backend from its resource (store:<name>, path: or "
                "dsn:); make the code an operation of a Store, its handle the first parameter",
                False,
            )
        )


def _lint(root: Path, out: List[Change]) -> None:
    from operonx.lint.rules import lint_path

    for f in lint_path(root):
        if f.rule.startswith("B"):
            out.append(Change(f"lint {f.rule}", f.file, f.line, f.message, False))


# ── the run ─────────────────────────────────────────────────────────────────


def _files(root: Path, pattern: str) -> Iterator[Path]:
    from operonx.lint.rules import SKIP_DIRS

    for path in sorted(root.rglob(pattern)):
        if not any(p in SKIP_DIRS for p in path.relative_to(root).parts):
            yield path


def migrate(root: Path, write: bool = False, lint: bool = True) -> List[Change]:
    """Every change *root* needs for operonx 2; with *write*, the rewrites made."""
    root = Path(root)
    out: List[Change] = []
    renamed = _categories()
    results: Dict[Path, Tuple[bytes, bytes]] = {}
    declared: Set[str] = set()
    for pattern in ("resources*.yaml", "resources*.yml"):
        for path in _files(root, pattern):
            declared |= {k for k in _yaml_keys(path.read_text(encoding="utf-8"))[0]}
            results[path] = _yaml(path, renamed, out)
            _yaml_reports(path, out)
    for path in _files(root, "operonx.toml"):
        results[path] = _toml(path, out)
    for pattern in _SCRIPT_FILES:
        for path in _files(root, pattern):
            if path.is_file() and path not in results:
                results[path] = _scripts(path, out)
    trees: Dict[Path, ast.AST] = {}
    sources: Dict[Path, bytes] = {}
    for path in _files(root, "*.py"):
        data = path.read_bytes()
        try:
            trees[path] = ast.parse(data)
        except SyntaxError:
            continue
        sources[path] = data
    modules = {_module_name(path, root): path for path in trees}
    operations = _operations(trees)
    for path, tree in trees.items():
        data = sources[path]
        src = _Source(path, data)
        _rename_imported(
            tree, src, _is_module("operonx", "operonx.core"), {"Operon": "ExecOp"}, "exec-op", out
        )
        _doors(tree, src, out)
        _code_categories(tree, src, declared, renamed, out)
        _moved_modules(tree, src, out)
        _rename_imported(
            tree,
            src,
            _is_module(
                "operonx.app.serve", "operonx.app.jobs", "operonx.app.play", "operonx.core.serve"
            ),
            _CONNECTION_NAMES,
            "connection",
            out,
        )
        _review_module(tree, src, out)
        _rename_imported(tree, src, _is_module("operonx.app.evals"), _REVIEW_NAMES, "review", out)
        _rename_imported(tree, src, _is_module("operonx.app.play"), _PLAY_CODECS, "play-codec", out)
        _entries(tree, src, out)
        _operation_calls(tree, src, modules, operations, out)
        _reports(tree, path, out)
        _gone(tree, path, out)
        _connections(path, root, tree, out)
        if src.edits:
            results[path] = (data, src.result())
    _stores(trees, out)
    if lint:
        _lint(root, out)
    if write:
        for path, (old, new) in results.items():
            if new != old:
                path.write_bytes(new)
    return sorted(set(out), key=lambda c: (str(c.file), c.line, c.kind, c.message))


def _shown(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="operonx migrate",
        description="What a 1.57 project must change for operonx 2: the mechanical renames "
        "(made with --write) and the changes to make by hand.",
    )
    parser.add_argument("path", nargs="?", default=".", help="the project (default: here)")
    parser.add_argument(
        "--write", action="store_true", help="apply the mechanical rewrites; report the rest"
    )
    args = parser.parse_args(argv)
    root = Path(args.path)
    if not root.is_dir():
        print(f"operonx migrate: {root} is not a directory", file=sys.stderr)
        return 2
    try:  # a project's names may not fit the console's code page
        sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass
    changes = migrate(root, write=args.write)
    rewrites = [c for c in changes if c.rewrite]
    reports = [c for c in changes if not c.rewrite]
    verb = "rewrote" if args.write else "rewrite"
    for c in rewrites:
        print(f"{_shown(c.file, root)}:{c.line}: {verb} [{c.kind}] {c.message}")
    for c in reports:
        print(f"{_shown(c.file, root)}:{c.line}: by hand [{c.kind}] {c.message}")
    counts = Counter(c.kind for c in changes)
    if not changes:
        print(f"operonx migrate: {root}: nothing to change")
        return 0
    files = len({c.file for c in rewrites})
    done = "rewritten" if args.write else "to rewrite (--write)"
    print(
        f"\n{len(rewrites)} rename(s) {done} in {files} file(s), {len(reports)} change(s) by hand"
    )
    print("by kind: " + ", ".join(f"{k} {n}" for k, n in sorted(counts.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
