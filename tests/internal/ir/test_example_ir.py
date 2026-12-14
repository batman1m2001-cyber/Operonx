"""The IR of two example projects, kept as a saved copy (``V2_SYSTEM_PLAN.md`` §8.1).

``examples/python/ex17_jobs`` (a service and three jobs, one of steps) and
``examples/python/ex18_variants`` (services with variants) are extracted the way
``operonx extract`` does it, each in its own interpreter: both declare top-level
modules (``main``, ``app``) that one process cannot hold twice.

Paths that differ per machine are written relative to the project or the
repository; a ``file`` outside both is only named.

When it fails because you changed extraction, read ``test_ir_shape.py``'s
docstring. Rewrite the saved copy with
``OPERONX_WRITE_GOLDEN=1 uv run pytest tests/internal/ir/test_example_ir.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path, PureWindowsPath

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
GOLDEN = Path(__file__).parent / "golden" / "examples_ir.json"
EXAMPLES = ("ex17_jobs", "ex18_variants")


def _path(text: str, project: Path) -> str:
    """An absolute path, the same on every machine: under the project, under the
    repository, or else as a posix path with no drive."""
    for base, label in ((project, "<project>"), (REPO, "<repo>")):
        try:
            rel = Path(text).resolve().relative_to(base)
        except ValueError:
            continue
        return label if rel == Path(".") else f"{label}/{rel.as_posix()}"
    win = PureWindowsPath(text)
    return "/" + "/".join(win.parts[1:]) if win.drive else text


def _portable(value, project: Path, key: str = ""):
    if isinstance(value, dict):
        return {k: _portable(v, project, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_portable(v, project, key) for v in value]
    if isinstance(value, str) and (os.path.isabs(value) or PureWindowsPath(value).drive):
        value = _path(value, project)
        if key == "file" and not value.startswith(("<project>", "<repo>")):
            return "<outside the project>"
    return value


def _extract(name: str) -> dict:
    root = REPO / "examples" / "python" / name
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    got = subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "extract", ".", "--compact"],
        cwd=root, env=env, capture_output=True, text=True, encoding="utf-8", timeout=180,
    )  # fmt: skip
    assert got.returncode == 0, got.stdout + got.stderr
    return _portable(json.loads(got.stdout), root.resolve())


def test_the_examples_print_the_saved_ir():
    now = {name: _extract(name) for name in EXAMPLES}
    if os.environ.get("OPERONX_WRITE_GOLDEN"):
        GOLDEN.write_text(
            json.dumps(now, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
    saved = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for name in EXAMPLES:
        assert now[name] == saved[name], (
            f"the IR of {name} changed: see this test's docstring for what to do"
        )
