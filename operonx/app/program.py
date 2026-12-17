"""What a command-line program defines: the graphs ``operonx check`` builds for it.

A command-line program (an ``operonx.toml`` with ``[project] name`` and no ``app``, the
P4 form) declares no application: its graphs are what its code defines. They are found
by importing the code, never by running it:

* each entry file, a ``.py`` at the root ending in ``if __name__ == "__main__":``
  (:func:`operonx.lint.rules.is_entry_script`), imported under its own name (``qc.py``
  is ``qc``), so its ``__main__`` block does not run;
* every module under ``src/`` (tests excepted) the entry files did not import already.

Every module-level ``@graph`` of a project module so loaded is one of the program's
graphs, and so is the graph of every module-level job (``JobOp``). ``Application.graphs``
lists them beside the manifest's own (:func:`program_refs`), so ``operonx check``,
``operonx lint --build`` and the studio build and draw them as they do an application's.

Importing runs the modules' top-level code only: what a program does at import (a
connection opened, a file read) happens here too, which is why ``operonx check`` blocks
the network while it builds.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, List, Optional, Sequence

from .manifest import ManifestError

__all__ = ["entry_files", "is_program", "program_modules", "program_refs", "resources_of"]


def entry_files(root: Path) -> List[Path]:
    """The program's entry files: each root ``.py`` ending in ``if __name__ == "__main__":``."""
    from operonx.lint.rules import is_entry_script

    root = Path(root)
    return [p for p in sorted(root.glob("*.py")) if is_entry_script(p)]


def is_program(manifest: Any) -> bool:
    """A manifest naming no application whose root holds an entry file."""
    if getattr(manifest, "app_entry", None):
        return False
    source = getattr(manifest, "source", None)
    return source is not None and bool(entry_files(Path(source).parent))


def resources_of(manifest: Any) -> Optional[str]:
    """The resources file an application loads: the manifest's ``[resources] overlay``;
    for a command-line program without one, ``resources.yaml``, the file its own
    ``bootstrap()`` reads."""
    overlay = getattr(manifest, "resources_overlay", None)
    return overlay or ("resources.yaml" if is_program(manifest) else None)


def _loaded_files() -> set:
    out = set()
    for mod in list(sys.modules.values()):
        path = getattr(mod, "__file__", None)
        if path:
            try:
                out.add(Path(path).resolve())
            except OSError:
                continue
    return out


def _module_name(path: Path, root: Path, src: Sequence[str]) -> str:
    """The dotted name *path* imports as: relative to the most specific import root."""
    bases = sorted(
        ((root / s).resolve() for s in (src or (".",))),
        key=lambda b: len(b.parts),
        reverse=True,
    )
    for base in bases:
        try:
            rel = path.relative_to(base)
        except ValueError:
            continue
        parts = list(rel.with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts.pop()
        if parts:
            return ".".join(parts)
    return path.stem


def _where(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root)).replace("\\", "/")
    except ValueError:
        return str(path)


def _import_entry(path: Path, root: Path) -> ModuleType:
    """*path* imported as the module named after it, never as ``__main__``."""
    name = path.stem
    existing = sys.modules.get(name)
    if existing is not None:
        origin = getattr(existing, "__file__", None)
        if origin and Path(origin).resolve() == path:
            return existing
        raise ManifestError(
            f"{_where(path, root)}: a module named {name!r} is already imported from "
            f"{origin or 'elsewhere'}: rename the entry file"
        )
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ManifestError(f"{_where(path, root)}: cannot be imported")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except (Exception, SystemExit) as exc:  # a program may exit at import: said, not obeyed
        sys.modules.pop(name, None)
        raise ManifestError(
            f"{_where(path, root)}: importing it raised {type(exc).__name__}: {exc}"
        ) from exc
    return module


def program_modules(root: Path, src: Sequence[str] = (".",)) -> List[ModuleType]:
    """The program's modules, imported: its entry files, then every module under
    ``src/`` (tests excepted) not imported already, then every other module of the
    project that importing them loaded. Its root and import roots must be on
    ``sys.path`` (``Application.bootstrap``)."""
    from operonx.lint.rules import SKIP_DIRS, _is_test_file

    root = Path(root).resolve()
    for path in entry_files(root):
        _import_entry(path.resolve(), root)
    code = root / "src"
    if code.is_dir():
        for path in sorted(code.rglob("*.py")):
            rel = path.relative_to(root).parts
            if any(part in SKIP_DIRS for part in rel) or _is_test_file(path):
                continue
            if path.resolve() in _loaded_files():
                continue
            name = _module_name(path.resolve(), root, src)
            try:
                importlib.import_module(name)
            except (Exception, SystemExit) as exc:
                raise ManifestError(
                    f"{_where(path, root)}: importing it as {name!r} raised "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
    out: List[ModuleType] = []
    for mod in list(sys.modules.values()):
        path = getattr(mod, "__file__", None)
        if not path:
            continue
        try:
            rel = Path(path).resolve().relative_to(root)
        except (OSError, ValueError):
            continue
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        out.append(mod)
    return sorted(out, key=lambda m: m.__name__)


def program_refs(app: Any, refs: Sequence[tuple] = ()) -> list:
    """*refs* (``graph_refs``' tuples) of the application *app*; when it is a
    command-line program (:func:`is_program`), bootstrapped, and after them every graph
    the program defines that they do not name: each module-level ``@graph`` of a project module, as
    ``(name, "module:function", ("program",), {}, function)``, and the graph of each
    module-level job. Two graphs of one name in two modules are named by module."""
    from .declare import graph_refs
    from .jobs.job import Job

    manifest = app.manifest
    if not is_program(manifest):
        return list(refs)
    app.bootstrap()
    modules = program_modules(manifest.root, manifest.src)
    jobs = [value for mod in modules for value in vars(mod).values() if isinstance(value, Job)]
    out = list(refs)
    seen = {entry for _n, entry, *_ in out}
    for name, entry, used_by, bind, obj in graph_refs(manifest, jobs):
        if entry not in seen:
            seen.add(entry)
            out.append((name, entry, used_by, bind, obj))
    found = []
    for mod in modules:
        for attr, value in vars(mod).items():
            if (
                callable(value)
                and getattr(value, "_operonx_graph", False)
                and getattr(value, "__module__", None) == mod.__name__
            ):
                entry = f"{mod.__name__}:{attr}"
                if entry not in seen:
                    seen.add(entry)
                    found.append((attr, entry, value))
    names = [n for n, *_ in out] + [n for n, *_ in found]
    for attr, entry, fn in found:
        name = attr if names.count(attr) == 1 else entry.replace(":", ".")
        out.append((name, entry, ("program",), {}, fn))
    return out
