"""``operonx map``: where everything in the project is, read from its source, never run.

    operonx map [DIR]          each .py file: its top-level definitions and their lines
    operonx map --file PATH    one file only
    operonx map --json         the same, as JSON

One line per top-level definition, with its line range, what it is (``graph``, an op's
decorator such as ``transform`` or ``check``, a store's ``S.reads``, else ``def`` or
``class``) and its parameter names; a graph has one more line, ``uses:``, the project's and
operonx's names it calls, in order. A function that builds argparse subcommands shows them
instead of its parameters. Then the ``resources.yaml`` keys and the ``operonx.toml``
project name. A coding model reads this first and then only the lines it needs, not
whole files.

By AST only: no project module is imported, nothing is written, no network.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from operonx.cli.check import HOOK_SKIPPED

__all__ = ["OP_DECORATORS", "SKIPPED", "main", "outline", "render"]

#: the decorator that makes a graph, and those that make an op, as operonx exports them
GRAPH_DECORATOR = "graph"
OP_DECORATORS = ("op", "transform", "check", "trigger", "reply")
#: a store's or a session's decorators (``@CORPUS.reads``): ``CORPUS.reads``
STORE_DECORATORS = ("reads", "writes")
#: folders never mapped (and any folder named with a dot)
SKIPPED = HOOK_SKIPPED | {"tests", "assets", "wheels", "data"}
#: the longest line printed
WIDTH = 110


# -- one file ---------------------------------------------------------------------------


class _Names:
    """What a file's imports bind: operonx's names, operonx module aliases, the project's."""

    def __init__(self, tree: ast.Module, local: Set[str]) -> None:
        self.operonx: Set[str] = set()  # names imported from operonx
        self.modules: Set[str] = set()  # names bound to an operonx module
        self.project: Set[str] = set()  # names defined here or imported from the project
        self.origin: Dict[str, str] = {}  # local name -> its name in operonx
        self.bound: Set[str] = set()  # every name an import or a top-level statement binds
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.project.add(node.name)
                self.bound.add(node.name)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    if isinstance(t, ast.Name):
                        self.project.add(t.id)  # CORPUS = Store(...)
                        self.bound.add(t.id)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    name = a.asname or a.name.partition(".")[0]
                    self.bound.add(name)
                    if a.name.partition(".")[0] == "operonx":
                        self.modules.add(name)
            elif isinstance(node, ast.ImportFrom):
                top = (node.module or "").partition(".")[0]
                for a in node.names:
                    name = a.asname or a.name
                    self.bound.add(name)
                    if node.level == 0 and top == "operonx":
                        self.operonx.add(name)
                        self.origin[name] = a.name
                    elif node.level > 0 or top in local:
                        self.project.add(name)

    def known(self, name: str) -> bool:
        return name in self.project or name in self.operonx


def _kind(fn: ast.AST, names: _Names) -> str:
    """``graph``, an op decorator's name, ``S.reads``/``S.writes``, else ``def``/``class``."""
    if isinstance(fn, ast.ClassDef):
        return "class"
    for deco in getattr(fn, "decorator_list", []):
        d = deco.func if isinstance(deco, ast.Call) else deco
        name = None
        if isinstance(d, ast.Name):
            if d.id in names.origin:
                name = names.origin[d.id]
            elif d.id not in names.bound:  # from operonx import *
                name = d.id
        elif isinstance(d, ast.Attribute):
            root = d.value
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name) and root.id in names.modules:
                name = d.attr
            elif d.attr in STORE_DECORATORS and isinstance(d.value, ast.Name):
                return f"{d.value.id}.{d.attr}"
        if name == GRAPH_DECORATOR or name in OP_DECORATORS:
            return name
    return "def"


def _params(fn: ast.AST) -> List[str]:
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return []
    a = fn.args
    out = [p.arg for p in a.posonlyargs + a.args]
    if a.vararg:
        out.append("*" + a.vararg.arg)
    elif a.kwonlyargs:
        out.append("*")
    out += [p.arg for p in a.kwonlyargs]
    if a.kwarg:
        out.append("**" + a.kwarg.arg)
    return out


def _called(call: ast.Call, names: _Names) -> Optional[str]:
    """The project's or operonx's name a call is made through, or None."""
    f = call.func
    if isinstance(f, ast.Name):
        return f.id if names.known(f.id) else None
    chain: List[str] = []
    while isinstance(f, ast.Attribute):
        chain.append(f.attr)
        f = f.value
    if not isinstance(f, ast.Name):
        return None  # if_(...).else_(...): the inner call is counted on its own
    chain.reverse()
    if f.id in names.modules:  # ox.if_(...), ox.LLMOp.of(...)
        return next((c for c in chain if c[:1].isupper()), chain[-1])
    return f.id if names.known(f.id) else None  # EmbeddingOp.of(...), STORE.x(...)


def _uses(fn: ast.AST, names: _Names) -> List[str]:
    """In order, once each: the names a graph calls, and the project's functions it passes."""
    found: List[Tuple[int, int, str]] = []
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        name = _called(node, names)
        if name:
            found.append((node.lineno, node.col_offset, name))
        for arg in list(node.args) + [k.value for k in node.keywords]:
            if isinstance(arg, ast.Name) and arg.id in names.project:  # map_(score_one, ...)
                found.append((arg.lineno, arg.col_offset, arg.id))
    found.sort()
    return list(dict.fromkeys(name for *_, name in found))


def _const(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _commands(node: ast.AST) -> List[str]:
    """The argparse subcommands built here: ``add_parser("x")``, or a positional's choices."""
    out: List[Tuple[int, int, str]] = []
    for call in ast.walk(node):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        first = _const(call.args[0]) if call.args else None
        if call.func.attr == "add_parser" and first:
            out.append((call.lineno, call.col_offset, first))
        elif call.func.attr == "add_argument" and first and not first.startswith("-"):
            for k in call.keywords:
                if k.arg == "choices" and isinstance(k.value, (ast.List, ast.Tuple)):
                    for e in k.value.elts:
                        choice = _const(e)
                        if choice:
                            out.append((e.lineno, e.col_offset, choice))
    out.sort()
    return list(dict.fromkeys(c for *_, c in out))


def _is_main_guard(node: ast.AST) -> bool:
    if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
        return False
    t = node.test
    sides = [t.left] + list(t.comparators)
    return any(isinstance(s, ast.Name) and s.id == "__name__" for s in sides) and any(
        _const(s) == "__main__" for s in sides
    )


def _local_modules(root: Path) -> Set[str]:
    """The names a project module is imported by: the .py files and packages at its root
    and under ``src/``."""
    out: Set[str] = set()
    for base in (root, root / "src"):
        try:
            entries = list(os.scandir(base))
        except OSError:
            continue
        for e in entries:
            if e.name.endswith(".py"):
                out.add(e.name[:-3])
            elif e.is_dir() and not e.name.startswith("."):
                out.add(e.name)
    return out


def map_file(path: Path, rel: str, local: Set[str]) -> Dict[str, Any]:
    """One file's outline: ``{path, lines, error, items}``."""
    data = path.read_bytes()
    text = data.decode("utf-8", errors="replace")
    entry: Dict[str, Any] = {"path": rel, "lines": len(text.splitlines()), "items": []}
    try:
        tree = ast.parse(data, filename=rel)
    except (SyntaxError, ValueError) as exc:
        entry["error"] = f"cannot parse (line {getattr(exc, 'lineno', None) or 0})"
        return entry
    names = _Names(tree, local)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            item: Dict[str, Any] = {
                "kind": _kind(node, names),
                "name": node.name,
                "start": start,
                "end": node.end_lineno,
                "params": _params(node),
            }
            if item["kind"] == GRAPH_DECORATOR:
                item["uses"] = _uses(node, names)
            elif item["kind"] == "def":
                commands = _commands(node)
                if commands:
                    item["commands"] = commands
            entry["items"].append(item)
        elif _is_main_guard(node):
            commands = _commands(node)
            if commands:
                entry["items"].append(
                    {
                        "kind": "main",
                        "name": "__main__",
                        "start": node.lineno,
                        "end": node.end_lineno,
                        "params": [],
                        "commands": commands,
                    }
                )
    return entry


# -- the project ------------------------------------------------------------------------


def _files(root: Path) -> List[Path]:
    out: List[Path] = []
    for here, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIPPED and not d.startswith(".")]
        out += [Path(here) / f for f in files if f.endswith(".py")]
    return sorted(out, key=lambda p: p.relative_to(root).as_posix())


def _resources(root: Path) -> Optional[Any]:
    """The top-level keys of ``resources.yaml`` (never a value), a string when it cannot
    be read, None when there is none."""
    path = root / "resources.yaml"
    if not path.is_file():
        return None
    import yaml

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        mark = getattr(exc, "problem_mark", None)
        return f"cannot parse (line {mark.line + 1 if mark else 0})"
    return [str(k) for k in data] if isinstance(data, dict) else []


def _project_name(root: Path) -> Optional[str]:
    path = root / "operonx.toml"
    if not path.is_file():
        return None
    try:
        import tomllib
    except ImportError:  # pragma: no cover - Python 3.10
        import tomli as tomllib  # type: ignore[no-redef]
    try:
        project = tomllib.loads(path.read_text(encoding="utf-8")).get("project", {})
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        return None
    name = project.get("name") if isinstance(project, dict) else None
    return str(name) if name is not None else None


def outline(root: Path, file: Optional[Path] = None) -> Dict[str, Any]:
    """The project at *root* (or *file* only) as data: ``{files, resources, project}``."""
    root = root.resolve()
    local = _local_modules(root)
    if file is not None:
        path = file.resolve()
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            rel = file.as_posix()
        return {"files": [map_file(path, rel, local)], "resources": None, "project": None}
    files = [map_file(p, p.relative_to(root).as_posix(), local) for p in _files(root)]
    return {"files": files, "resources": _resources(root), "project": _project_name(root)}


# -- text -------------------------------------------------------------------------------


def _fit(head: str, parts: List[str], tail: str = "") -> str:
    """``head + ", ".join(parts) + tail``, parts dropped from the end (``...``) to fit."""
    line = head + ", ".join(parts) + tail
    n = len(parts)
    while len(line) > WIDTH and n > 0:
        n -= 1
        line = head + ", ".join(parts[:n] + ["..."]) + tail
    return line


def _item_lines(item: Dict[str, Any]) -> List[str]:
    where = f"  L{item['start']}-{item['end']}  "
    if item.get("commands"):
        return [_fit(f"{where}{item['name']}: commands ", item["commands"])]
    if item["kind"] == "class":
        return [f"{where}class {item['name']}"]
    lines = [_fit(f"{where}{item['kind']} {item['name']}(", item["params"], ")")]
    if item.get("uses") is not None:
        lines.append(_fit("    uses: ", item["uses"] or ["-"]))
    return lines


def render(data: Dict[str, Any]) -> str:
    out: List[str] = []
    for f in data["files"]:
        if f.get("error"):
            out.append(f"{f['path']}: {f['error']}")
            continue
        out.append(f"{f['path']} ({f['lines']} lines)")
        for item in f["items"]:
            out += _item_lines(item)
    res = data.get("resources")
    if isinstance(res, str):
        out.append(f"resources.yaml: {res}")
    elif res is not None:
        out.append(f"resources.yaml: {', '.join(res) or '-'}")
    if data.get("project") is not None:
        out.append(f"operonx.toml: [project] name = {data['project']}")
    return "\n".join(out) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="operonx map",
        description="Where everything in the project is: each file's top-level definitions "
        "and their lines, from the source (nothing is imported). Read it, then only the "
        "lines you need.",
    )
    parser.add_argument("dir", nargs="?", default=".", help="the project (default: here)")
    parser.add_argument("--file", default=None, metavar="PATH", help="map this file only")
    parser.add_argument("--json", action="store_true", help="the same, as JSON")
    args = parser.parse_args(argv)
    root = Path(args.dir)
    if not root.is_dir():
        print(f"error: {args.dir} is not a directory", file=sys.stderr)
        return 2
    file = None
    if args.file is not None:
        file = Path(args.file)
        if not file.is_file() and (root / file).is_file():
            file = root / file
        if not file.is_file():
            print(f"error: no file {args.file}", file=sys.stderr)
            return 2
    data = outline(root, file)
    try:  # plain text on any console code page
        sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass
    if args.json:
        sys.stdout.write(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(render(data))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
