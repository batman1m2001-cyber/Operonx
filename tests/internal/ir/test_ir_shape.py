"""The IR is a contract (``docs/contracts/ir.md``): other programs read it without
importing operonx. This test extracts four small projects and compares the result
with a saved copy, so any change to what extraction prints is made on purpose.

When it fails because you changed extraction:

1. If a reader written for the old IR would misread the new one (a key removed,
   renamed, or given another meaning), bump ``operonx.ir.extract.IR_VERSION``.
   Adding a key does not: readers ignore keys they do not know.
2. Rewrite the saved copy: ``OPERONX_WRITE_GOLDEN=1 uv run pytest tests/internal/ir/test_ir_shape.py``.
3. Update ``docs/contracts/ir.md`` and say it in ``CHANGELOG.md``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from operonx.ir.extract import IR_VERSION, extract_project
from operonx.ir.manifest import Manifest
from tests.internal.ir.test_extract import CYCLIC, LINEAR, SHOW, STORES, STORES_MANIFEST

pytestmark = pytest.mark.unit

GOLDEN = Path(__file__).parent / "golden" / "ir_shape.json"

#: name → (source, manifest); module names are fixed so the saved copy is too
PROJECTS = {
    "linear": (LINEAR, '[project]\nname="d"\n[[graph]]\nname="flow"\nentry="wf:flow"\n'),
    "cyclic": (CYCLIC, '[project]\nname="d"\n[[graph]]\nname="looping"\nentry="wf:looping"\n'),
    "show": (SHOW, None),
    "stores": (STORES, STORES_MANIFEST),
}


def _outside(value, root: str):
    """Paths outside the project (operonx's own ops) differ per machine: named, not kept."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if (
                k == "file"
                and isinstance(v, str)
                and (os.path.isabs(v) or v.startswith((".venv", "..")) or "site-packages" in v)
            ):
                out[k] = "<outside the project>"
            else:
                out[k] = _outside(v, root)
        return out
    if isinstance(value, list):
        return [_outside(v, root) for v in value]
    return value


def _show_manifest() -> str:
    import re

    names = re.findall(r"^def (\w+)\(", SHOW, flags=re.M)
    graph = next(n for n in reversed(names))  # the @graph comes last
    return f'[project]\nname="d"\n[[graph]]\nname="{graph}"\nentry="wf:{graph}"\n'


def _extract_all(tmp_path: Path) -> dict:
    out = {}
    for name, (source, manifest) in PROJECTS.items():
        root = tmp_path / name
        root.mkdir()
        module = f"irshape_{name}"
        (root / f"{module}.py").write_text(source, encoding="utf-8")
        text = (manifest or _show_manifest()).replace("wf:", f"{module}:")
        (root / "operonx.toml").write_text(text, encoding="utf-8")
        ir = extract_project(Manifest.load(root))
        out[name] = _outside(json.loads(json.dumps(ir, sort_keys=True)), str(root))
    return out


def test_extraction_prints_the_saved_ir(tmp_path):
    now = _extract_all(tmp_path)
    if os.environ.get("OPERONX_WRITE_GOLDEN"):
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(
            json.dumps(now, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
    saved = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for name in sorted(set(saved) | set(now)):
        assert now.get(name) == saved.get(name), (
            f"the IR of the {name!r} project changed: see this test's docstring for what to do"
        )


def test_the_saved_ir_has_the_current_version():
    saved = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert {ir["ir_version"] for ir in saved.values()} == {IR_VERSION}
