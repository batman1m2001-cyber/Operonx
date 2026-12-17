"""`operonx gen` on the sample specs: each project it writes passes `operonx check` on its
dummies (lint, the generated tests, every graph built), `ruff check` and `ruff format`.

The samples cover the three shapes: ``casescore`` a command-line program with a numbered
requirements document (gates, five model stages, a branch with a handler, a job, modes),
``tickets`` a service whose requirements have no heading (decide, http, unless, finally),
``notes`` the smallest program, with no requirements file and a custom store write.

Each project is checked in a subprocess: it imports the project's modules.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from operonx.cli.main import main

pytestmark = pytest.mark.unit

SPECS = Path(__file__).parent / "specs"
SAMPLES = sorted(p.name for p in SPECS.iterdir() if (p / "gen.yaml").is_file())


def generate(tmp_path: Path, sample: str) -> Path:
    root = tmp_path / sample
    shutil.copytree(SPECS / sample, root)
    assert main(["gen", str(root)]) == 0
    return root


def _run(root: Path, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV",)}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["FORGE_LOCAL"] = "1"
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )


@pytest.mark.parametrize("sample", SAMPLES)
def test_the_generated_project_passes_check(tmp_path, sample):
    root = generate(tmp_path, sample)
    done = _run(root, "operonx.cli.main", "check", ".")
    assert done.returncode == 0, done.stdout + done.stderr
    for line in ("ok    gen", "ok    lint", "ok    tests", "ok    build"):
        assert line in done.stdout, done.stdout
    assert main(["gen", "--check", str(root)]) == 0


@pytest.mark.skipif(importlib.util.find_spec("ruff") is None, reason="ruff is not installed")
@pytest.mark.parametrize("sample", SAMPLES)
def test_the_generated_project_is_ruff_clean_and_formatted(tmp_path, sample):
    root = generate(tmp_path, sample)
    lint = _run(root, "ruff", "check", "--isolated", ".")
    assert lint.returncode == 0, lint.stdout
    fmt = _run(root, "ruff", "format", "--isolated", "--check", ".")
    assert fmt.returncode == 0, fmt.stdout


def test_generating_twice_changes_nothing(tmp_path, capsys):
    root = generate(tmp_path, "casescore")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    capsys.readouterr()
    assert main(["gen", str(root)]) == 0
    assert "nothing to change" in capsys.readouterr().out
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
