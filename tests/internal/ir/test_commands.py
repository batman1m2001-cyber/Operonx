"""`operonx extract`, `operonx edit` and `operonx doctor`: what a tool that never
imports the project reads from them.

Each command's stdout is one JSON document (or, for doctor without --json, its
lines) and nothing else, whatever the project prints while its graphs are built.
"""

from __future__ import annotations

import io
import itertools
import json
import socket
import sys
from pathlib import Path

import pytest

from operonx.cli.main import main as operonx
from operonx.ir.apply import sha
from operonx.ir.extract import IR_VERSION

pytestmark = pytest.mark.unit

_SEQ = itertools.count()

NOISY = """\
from operonx.core import END, PARENT, START, graph, op

print("the project prints while it is imported")


@op
def first(x: int):
    return {"y": x + 1}


@op(transient=False)
def second(y: int, scale: int = 1):
    return {"z": y * scale}


@graph
def flow(x):
    a = first(x=x)
    b = second(y=a["y"], scale=2)  # keep this comment
    START >> a >> b >> END
"""


def write_project(root: Path):
    mod = f"cmd_{next(_SEQ)}"
    (root / f"{mod}.py").write_text(NOISY, encoding="utf-8")
    (root / "operonx.toml").write_text(
        f'[project]\nname="demo"\n[resources]\noverlay="resources.yaml"\n'
        f'[[graph]]\nname="flow"\nentry="{mod}:flow"\n',
        encoding="utf-8",
    )
    return root, root / f"{mod}.py"


@pytest.fixture
def proj(tmp_path):
    return write_project(tmp_path)


def run(capfd, *argv, stdin: str | None = None, monkeypatch=None):
    if stdin is not None:
        monkeypatch.setattr(
            sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin.encode("utf-8")), encoding="utf-8")
        )
    code = operonx(list(argv))
    out, err = capfd.readouterr()
    return code, out, err


# ── extract ──────────────────────────────────────────────────────────────


def test_extract_prints_only_the_ir_though_the_project_prints(proj, capfd):
    root, _ = proj
    code, out, err = run(capfd, "extract", str(root), "--compact")
    assert code == 0
    ir = json.loads(out)  # one document: the project's print went to stderr
    assert ir["ir_version"] == IR_VERSION
    assert [g["name"] for g in ir["graphs"]] == ["flow"]
    assert "the project prints" in err


def test_extract_is_deterministic(proj, capfd):
    root, _ = proj
    _, first, _ = run(capfd, "extract", str(root))
    _, second, _ = run(capfd, "extract", str(root))
    assert first == second


def test_extract_without_a_manifest_fails_on_stderr(tmp_path, capfd):
    code, out, err = run(capfd, "extract", str(tmp_path))
    assert code == 1 and out == ""
    assert "operonx extract:" in err


# ── edit ─────────────────────────────────────────────────────────────────


def test_edit_previews_without_writing(proj, capfd, monkeypatch):
    root, path = proj
    before = path.read_text(encoding="utf-8")
    req = {"action": "rename", "graph": "flow", "old": "a", "new": "head"}
    code, out, _ = run(capfd, "edit", str(root), stdin=json.dumps(req), monkeypatch=monkeypatch)
    answer = json.loads(out)
    assert code == 0 and answer["changed"] and not answer["applied"]
    assert answer["file"] == path.name
    assert answer["base"] == sha(before)
    assert "-    a = first(x=x)" in answer["diff"] and "+    head = first(x=x)" in answer["diff"]
    assert "# keep this comment" in answer["after"]
    # the graph's body is what a structural edit may change
    lines = before.splitlines()
    assert lines[answer["scope"]["start"] - 1] == "def flow(x):"
    assert path.read_text(encoding="utf-8") == before


def test_edit_applies_against_the_file_it_previewed(proj, capfd, monkeypatch):
    root, path = proj
    base = sha(path.read_text(encoding="utf-8"))
    req = {
        "action": "set_param",
        "graph": "flow",
        "op_name": "b",
        "param": "scale",
        "value": 3,
        "base": base,
    }
    code, out, _ = run(
        capfd, "edit", str(root), "--apply", stdin=json.dumps(req), monkeypatch=monkeypatch
    )
    answer = json.loads(out)
    assert code == 0 and answer["applied"]
    assert 'b = second(y=a["y"], scale=3)  # keep this comment' in path.read_text(encoding="utf-8")
    assert answer["scope"]["start"] == answer["scope"]["end"]  # only the op's own line


def test_edit_refuses_a_file_changed_since_the_preview(proj, capfd, monkeypatch):
    root, path = proj
    req = {
        "action": "rename",
        "graph": "flow",
        "old": "a",
        "new": "head",
        "base": sha("something else"),
    }
    before = path.read_text(encoding="utf-8")
    code, out, _ = run(
        capfd, "edit", str(root), "--apply", stdin=json.dumps(req), monkeypatch=monkeypatch
    )
    assert code == 1 and "changed since" in json.loads(out)["error"]
    assert path.read_text(encoding="utf-8") == before


def test_edit_apply_needs_a_base(proj, capfd, monkeypatch):
    root, _ = proj
    req = {"action": "rename", "graph": "flow", "old": "a", "new": "head"}
    code, out, _ = run(
        capfd, "edit", str(root), "--apply", stdin=json.dumps(req), monkeypatch=monkeypatch
    )
    assert code == 1 and "base" in json.loads(out)["error"]


def test_edit_sets_a_decorator_keyword(proj, capfd, monkeypatch):
    root, path = proj
    req = {
        "action": "set_decorator",
        "file": path.name,
        "func": "second",
        "key": "transient",
        "value": True,
    }
    code, out, _ = run(capfd, "edit", str(root), stdin=json.dumps(req), monkeypatch=monkeypatch)
    answer = json.loads(out)
    assert code == 0 and "+@op(transient=True)" in answer["diff"]
    start = answer["scope"]["start"]
    assert path.read_text(encoding="utf-8").splitlines()[start - 1] == "@op(transient=False)"


def test_edit_refuses_a_decorator_keyword_it_does_not_edit(proj, capfd, monkeypatch):
    root, path = proj
    req = {
        "action": "set_decorator",
        "file": path.name,
        "func": "second",
        "key": "retries",
        "value": 2,
    }
    code, out, _ = run(capfd, "edit", str(root), stdin=json.dumps(req), monkeypatch=monkeypatch)
    assert code == 1 and "not edited here" in json.loads(out)["error"]


def test_edit_refuses_a_file_outside_the_project(proj, capfd, monkeypatch):
    root, _ = proj
    req = {
        "action": "set_decorator",
        "file": "../elsewhere.py",
        "func": "f",
        "key": "bound",
        "value": 1,
    }
    code, out, _ = run(capfd, "edit", str(root), stdin=json.dumps(req), monkeypatch=monkeypatch)
    assert code == 1 and "not a file of the project" in json.loads(out)["error"]


def test_edit_an_unknown_action_says_the_known_ones(proj, capfd, monkeypatch):
    root, _ = proj
    code, out, _ = run(
        capfd,
        "edit",
        str(root),
        stdin='{"action": "explode", "graph": "flow"}',
        monkeypatch=monkeypatch,
    )
    assert code == 1 and "known:" in json.loads(out)["error"]


def test_edit_describes_an_op(proj, capfd, monkeypatch):
    root, path = proj
    line = next(
        i
        for i, t in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if t.startswith("def second")
    )
    req = {"action": "describe_op", "graph": "flow", "op": "b", "file": path.name, "line": line}
    code, out, _ = run(capfd, "edit", str(root), stdin=json.dumps(req), monkeypatch=monkeypatch)
    answer = json.loads(out)
    assert code == 0
    assert answer["decorator"]["func"] == "second"
    assert answer["decorator"]["kwargs"]["transient"] == {
        "literal": True,
        "value": False,
        "source": "False",
        "editable": True,
    }
    assert answer["resource_literal"] is False


# ── doctor ───────────────────────────────────────────────────────────────


def _doctor(capfd, root, *flags):
    code, out, _ = run(capfd, "doctor", str(root), "--json", *flags)
    answer = json.loads(out)
    return code, answer, {c["check"]: c for c in answer["checks"]}


def test_doctor_names_unset_variables_never_values(tmp_path, capfd, monkeypatch):
    write_project(tmp_path)
    (tmp_path / "resources.yaml").write_text(
        "llm:\n  main:\n    api_type: openai\n    api_key: ${DOCTOR_KEY_A}\n    model: ${DOCTOR_MODEL:gpt}\n"
        "  other:\n    api_type: openai\n    api_key: ${DOCTOR_KEY_B}\n",
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("DOCTOR_KEY_B='s3cr3t-value'\n", encoding="utf-8")
    monkeypatch.delenv("DOCTOR_KEY_A", raising=False)
    monkeypatch.delenv("DOCTOR_KEY_B", raising=False)
    code, answer, by = _doctor(capfd, tmp_path, "--offline")
    assert code == 1 and "env" in answer["failed"]
    assert by["env"]["unset"] == ["DOCTOR_KEY_A"]  # B is in .env; MODEL has a default
    assert by["reachable"]["ok"] is None
    assert "s3cr3t-value" not in json.dumps(answer)


def test_doctor_reports_a_missing_package(tmp_path, capfd):
    write_project(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="d"\nversion="0"\ndependencies=["pyyaml>=1", "no-such-package-operonx-doctor>=1"]\n',
        encoding="utf-8",
    )
    _, _, by = _doctor(capfd, tmp_path, "--offline")
    assert by["packages"]["ok"] is False
    assert by["packages"]["missing"] == ["no-such-package-operonx-doctor"]


def test_doctor_knocks_on_each_resource(tmp_path, capfd):
    listening = socket.socket()
    listening.bind(("127.0.0.1", 0))
    listening.listen()
    up = listening.getsockname()[1]
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    down = closed.getsockname()[1]
    closed.close()
    try:
        write_project(tmp_path)
        (tmp_path / "resources.yaml").write_text(
            f"http:\n  up:\n    url: http://127.0.0.1:{up}/x\n  down:\n    url: http://127.0.0.1:{down}/x\n",
            encoding="utf-8",
        )
        code, _, by = _doctor(capfd, tmp_path, "--timeout", "1")
    finally:
        listening.close()
    states = {r["name"]: r["ok"] for r in by["reachable"]["resources"]}
    assert states == {"up": True, "down": False}
    assert code == 1


def test_doctor_without_a_manifest_says_so(tmp_path, capfd):
    code, answer, by = _doctor(capfd, tmp_path, "--offline")
    assert code == 1 and by["manifest"]["ok"] is False and by["manifest"]["fix"]
    assert answer["doctor_version"] == 1


def test_doctor_lines_for_a_person(tmp_path, capfd):
    write_project(tmp_path)
    code, out, _ = run(capfd, "doctor", str(tmp_path), "--offline")
    assert "manifest" in out and "operonx.toml loads" in out
    assert not out.lstrip().startswith("{")


def test_three_commands_are_listed(capfd):
    with pytest.raises(SystemExit):
        operonx(["--help"])
    out, _ = capfd.readouterr()
    for name in ("extract", "edit", "doctor"):
        assert name in out
