"""The IR of two example projects, kept as a saved copy (``V2_SYSTEM_PLAN.md`` §8.1).

``examples/python/ex17_jobs`` (a service and three jobs, one of steps) and
``examples/python/ex18_variants`` (services with variants) are extracted the way
``operonx extract`` does it, each in its own interpreter: both declare top-level
modules (``main``, ``app``) that one process cannot hold twice.

Paths that differ per machine are written relative to the project or the
repository; a ``file`` outside both is only named.

``tests/internal/ir/ex17_operon`` is ``ex17_jobs`` declared with ``@operon``
(``V2_SYSTEM_PLAN.md`` §8, step 3): its old keys are the example's saved ones.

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


def _extract(name: str, root: Path = None) -> dict:
    root = root or REPO / "examples" / "python" / name
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    got = subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "extract", ".", "--compact"],
        cwd=root, env=env, capture_output=True, text=True, encoding="utf-8", timeout=180,
    )  # fmt: skip
    assert got.returncode == 0, got.stdout + got.stderr
    return _portable(json.loads(got.stdout), root.resolve())


#: Keys added since the saved copy was made (operonx 1.57). Each is removed from
#: the IR before it is compared, so the copy shows that nothing else changed:
#: ``block_kind`` (step 1) wherever it is; the system zoom, ``system``, and
#: ``source`` on a held graph (step 3, IR 2), where they are. ``ir_version`` is
#: the one value that changed (1 to 2).
ADDED = ("block_kind",)


def _without(value, keys):
    if isinstance(value, dict):
        return {k: _without(v, keys) for k, v in value.items() if k not in keys}
    if isinstance(value, list):
        return [_without(v, keys) for v in value]
    return value


def _held_without_source(value):
    if isinstance(value, dict):
        out = {k: _held_without_source(v) for k, v in value.items()}
        if isinstance(value.get("graph"), dict):
            out["graph"] = {k: v for k, v in out["graph"].items() if k != "source"}
        return out
    if isinstance(value, list):
        return [_held_without_source(v) for v in value]
    return value


def _old(ir: dict) -> dict:
    """The IR as version 1 printed it: the added keys removed."""
    assert ir["ir_version"] == 2
    ir = {k: v for k, v in ir.items() if k != "system"}
    return {**_held_without_source(_without(ir, ADDED)), "ir_version": 1}


def _nodes(graph: dict):
    for node in graph.get("nodes") or []:
        yield node
        yield from node.get("parts") or []
        if isinstance(node.get("graph"), dict):
            yield from _nodes(node["graph"])


def test_the_examples_print_the_saved_ir():
    now = {name: _extract(name) for name in EXAMPLES}
    if os.environ.get("OPERONX_WRITE_GOLDEN"):
        GOLDEN.write_text(
            json.dumps({k: _old(v) for k, v in now.items()}, indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    saved = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for name in EXAMPLES:
        assert _old(now[name]) == saved[name], (
            f"the IR of {name} changed: see this test's docstring for what to do"
        )


def test_ex17_declared_with_operon_prints_the_examples_old_keys():
    """The same project declared with ``@operon``: every key of IR 1 is the
    example's, value for value; the system zoom shows the tree."""
    now = _extract("ex17_jobs", Path(__file__).parent / "ex17_operon")
    saved = json.loads(GOLDEN.read_text(encoding="utf-8"))["ex17_jobs"]
    assert _old(now) == saved
    system = now["system"]
    assert system["name"] == "ex17-jobs" and system["source"] == "main:ex17_jobs"
    assert [(e["path"], e["kind"]) for e in system["entries"]] == [
        ("ex17-jobs/score", "service"),
        ("ex17-jobs/score_calls", "job"),
        ("ex17-jobs/score_recent", "job"),
        ("ex17-jobs/nightly", "job"),
    ]
    nightly = system["entries"][-1]
    assert nightly["steps"] == ["ex17-jobs/score_recent", "ex17-jobs/score_calls"]
    assert system["entries"][0]["graph"] == "main:score_call"
    # the example, declared with Application, has the same entries in one zone
    assert system["entries"] == _extract("ex17_jobs")["system"]["entries"]


def test_every_node_has_its_block_kind():
    kinds = {}
    for name in EXAMPLES:
        for g in _extract(name)["graphs"]:
            for node in _nodes(g):
                assert "block_kind" in node, node["id"]
                kinds[node["id"]] = (node["kind"], node["block_kind"])
    assert kinds == {
        "score_call.src": ("FuncOp", "trigger"),
        "score_call.scored": ("FuncOp", "transform"),
        "score_call.out": ("FuncOp", "reply"),
        "report.t": ("FuncOp", "transform"),
        "greet.request": ("FuncOp", "trigger"),
        "greet.reply": ("FuncOp", "transform"),
        "greet.out": ("FuncOp", "reply"),
    }
