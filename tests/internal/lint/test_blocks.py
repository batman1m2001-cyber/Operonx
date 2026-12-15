"""The B rules: a project's blocks against operonx 2's three rules
(``V2_BLOCKS_PLAN.md`` §2). Each rule has a project that keeps it and one that
breaks it; all are warnings, and ``operonx lint --strict`` fails on them."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from operonx.cli import lint as lint_cli
from operonx.lint.rules import lint_path

pytestmark = pytest.mark.unit


def _project(tmp_path: Path, files: dict) -> Path:
    root = tmp_path / "shop"
    for rel, text in {"operonx.toml": '[project]\nname = "shop"\n', **files}.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text), encoding="utf-8")
    return root


def _found(tmp_path: Path, files: dict, rule: str) -> list:
    return [f for f in lint_path(_project(tmp_path, files)) if f.rule == rule]


# ── B1 ──────────────────────────────────────────────────────────────────────

B1_GOOD = """
from operonx.core.ops.base import BaseOp
from operonx.providers.ops import LLMOp


class Lookup(BaseOp):
    kind_default = "fetch"


class Shout(LLMOp):
    pass
"""

B1_BAD = """
from operonx.core.ops.base import BaseOp


class Lookup(BaseOp):
    pass


class Typed(BaseOp):
    kind_default = "lambda"
"""


def test_b1_an_op_class_with_a_kind_passes_and_one_without_is_flagged(tmp_path):
    assert _found(tmp_path / "a", {"src/ops.py": B1_GOOD}, "B1") == []
    found = _found(tmp_path / "b", {"src/ops.py": B1_BAD}, "B1")
    assert [(f.line, f.severity) for f in found] == [(5, "warning"), (9, "warning")]
    assert "Lookup has no kind" in found[0].message


def test_the_b_rules_are_warnings_and_strict_makes_them_fail(tmp_path, capsys):
    root = _project(tmp_path, {"src/ops.py": B1_BAD})
    assert lint_cli.main([str(root), "--no-manifest"]) == 0
    assert "[B1] (warning)" in capsys.readouterr().out
    assert lint_cli.main([str(root), "--no-manifest", "--strict"]) == 1
