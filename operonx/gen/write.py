"""Writing a spec's project to disk, and checking that it agrees with the spec.

Two kinds of file, never mixed:

* **generated** (:func:`operonx.gen.emit.generated`): its first line is the header with the
  hash of the rest. It is rewritten whole when the spec changes. One whose hash no longer
  matches was edited by hand: nothing is written, and the file is named with what to do.
  One the spec no longer makes is deleted (it is the generator's).
* **owned** (``steps.py``, ``hooks.py``, ``queries.py``, each node's test): created with a
  head, then only appended to. A stub is added for a name the file does not define; what is
  there is never changed, so regenerating keeps every body. Line endings are kept as the
  file has them.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from operonx.gen import emit
from operonx.gen.spec import Spec

__all__ = ["Plan", "apply", "plan", "defined", "scan_generated"]

_SKIP = {".git", ".venv", "venv", "node_modules", "__pycache__", ".operonx", "build", "dist"}
_GEN_SUFFIXES = {".py", ".toml", ".yaml", ".yml", ".example", ".cfg"}


@dataclass
class Plan:
    """What writing the spec would do."""

    write: Dict[str, str] = field(default_factory=dict)  # generated files that change
    same: List[str] = field(default_factory=list)
    delete: List[str] = field(default_factory=list)
    edited: List[str] = field(default_factory=list)  # hand-edited generated files: refused
    foreign: List[str] = field(default_factory=list)  # a file of that name not ours: refused
    append: Dict[str, Tuple[str, List[Tuple[str, str]]]] = field(default_factory=dict)
    stale: List[str] = field(default_factory=list)  # owned names the spec no longer has
    tests: Dict[str, str] = field(default_factory=dict)  # node tests to create

    @property
    def refused(self) -> List[str]:
        return self.edited + self.foreign

    @property
    def changes(self) -> bool:
        return bool(self.write or self.delete or self.append or self.tests)


def _read(path: Path) -> Optional[str]:
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def generated_state(text: str) -> str:
    """``ours`` (the header's hash is the body's), ``edited`` (a header, another body),
    ``foreign`` (no header)."""
    first, _, body = text.replace("\r\n", "\n").partition("\n")
    m = emit.HEADER_RE.match(first)
    if not m:
        return "foreign"
    return "ours" if emit.body_hash(body) == m.group(2) else "edited"


def scan_generated(root: Path) -> List[str]:
    """Every file under *root* carrying the generator's header."""
    out = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(p in _SKIP for p in rel.parts) or not path.is_file():
            continue
        if path.suffix not in _GEN_SUFFIXES and path.name != ".env.example":
            continue
        try:
            with path.open("rb") as f:
                first = f.readline().decode("utf-8", "replace")
        except OSError:
            continue
        if emit.HEADER_RE.match(first):
            out.append(rel.as_posix())
    return out


def defined(text: str) -> List[str]:
    """The names a Python file defines at module level."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.append(node.name)
        elif isinstance(node, ast.Assign):
            out += [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            out += [(a.asname or a.name).split(".")[0] for a in node.names]
    return out


def plan(spec: Spec, root: Optional[Path] = None) -> Plan:
    from operonx.gen.packets import node_tests

    root = Path(root or spec.root)
    p = Plan()
    files = emit.generated(spec)
    for rel, text in files.items():
        have = _read(root / rel)
        if have is None:
            p.write[rel] = text
            continue
        state = generated_state(have)
        if state == "foreign":
            p.foreign.append(rel)
        elif state == "edited":
            p.edited.append(rel)
        elif have.replace("\r\n", "\n") == text:
            p.same.append(rel)
        else:
            p.write[rel] = text
    for rel in scan_generated(root):
        if rel not in files:
            have = _read(root / rel) or ""
            if generated_state(have) == "edited":
                p.edited.append(rel)
            else:
                p.delete.append(rel)
    wanted: Dict[str, set] = {}
    for rel, (head, items) in emit.stubs(spec).items():
        have = _read(root / rel)
        names = set(defined(have)) if have is not None else set()
        add = [(n, text, imports) for n, text, imports in items if n not in names]
        wanted[rel] = {n for n, _, _ in items}
        if add:
            if have is None:  # a new file: every import in its head
                need = []
                for _, _, imports in add:
                    need += [i for i in imports if i not in need]
                p.append[rel] = (emit.head_with(head, need), [(n, t) for n, t, _ in add])
            else:
                p.append[rel] = ("", [(n, _with_imports(t, imp, names)) for n, t, imp in add])
        if have is not None:
            for n in _stub_names(have):
                if n not in wanted[rel]:
                    p.stale.append(f"{rel}: {n}")
    for rel, text in node_tests(spec).items():
        if not (root / rel).exists():
            p.tests[rel] = text
    return p


def _with_imports(stub: str, imports: list, names: set) -> str:
    """The stub after the imports it needs that the file lacks, marked for ruff (E402)."""
    lines = []
    for imp in imports:
        name = imp[2] or imp[1]
        if name in names:
            continue
        names.add(name)
        lines.append(emit.late_import(imp))
    return ("\n".join(lines) + "\n\n\n" if lines else "") + stub


def _stub_names(text: str) -> List[str]:
    """The functions of an owned file still holding the stub mark."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    lines = text.splitlines()
    out = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            body = "\n".join(lines[node.lineno - 1 : node.end_lineno])
            if emit.STUB in body:
                out.append(node.name)
    return out


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _append(path: Path, head: str, stubs: List[Tuple[str, str]]) -> None:
    have = _read(path)
    nl = "\r\n" if have and "\r\n" in have else "\n"
    text = have if have is not None else head
    imports = [s for _, s in stubs]
    body = text.rstrip("\r\n") if text.strip() else ""
    for stub in imports:
        body += ("\n\n\n" if body else "") + stub.rstrip("\n")
    body += "\n"
    if nl == "\r\n":
        body = body.replace("\r\n", "\n").replace("\n", "\r\n")
    _write(path, body)


def apply(p: Plan, root: Path) -> None:
    """Carry out a plan that refuses nothing."""
    assert not p.refused
    for rel, text in p.write.items():
        _write(root / rel, text)
    for rel in p.delete:
        (root / rel).unlink()
    for rel, (head, items) in p.append.items():
        _append(root / rel, head, items)
    for rel, text in p.tests.items():
        _write(root / rel, text)
