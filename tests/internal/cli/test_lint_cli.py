"""`operonx lint` as a command: exit codes, the build check, and that it
never writes to the project it checks."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from operonx.app.declare import PLACEHOLDER
from operonx.cli.main import TEMPLATES, main
from operonx.lint.build import _env_contract, no_network

pytestmark = pytest.mark.unit


def _snapshot(root: Path) -> dict:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


@pytest.fixture(scope="module", params=sorted(TEMPLATES))
def template(request, tmp_path_factory):
    root = tmp_path_factory.mktemp(request.param) / "myapp"
    assert main(["init", str(root), "--template", request.param, "--web", "--deploy"]) == 0
    return request.param, root


def test_every_init_template_lints_clean(template, capsys):
    _, root = template
    assert main(["lint", str(root)]) == 0
    assert "clean" in capsys.readouterr().out


def test_every_init_template_builds_offline(template):
    _, root = template
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("VIRTUAL_ENV", "LLM_API_KEY", "LLM_BASE_URL")
    }
    # the agent template imports operonx_agents: its source in this repo
    agents = Path(__file__).resolve().parents[3] / "packages" / "operonx-agents"
    env["PYTHONPATH"] = os.pathsep.join([str(root / "src"), str(agents)])
    got = subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "lint", "--build", "."],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert got.returncode == 0, got.stdout + got.stderr
    assert "graph(s) build offline" in got.stdout and "[C1]" not in got.stdout


def test_lint_never_writes_to_the_project_not_even_a_stale_guide(tmp_path, monkeypatch):
    """Delegated commands sync a stale guide copy first; lint must not: a
    checker that edits what it checks (run from another environment, the
    sync deletes the pages of packages that environment lacks)."""
    root = tmp_path / "app"
    assert main(["init", str(root), "--template", "hello"]) == 0
    readme = root / ".operonx" / "guide" / "README.md"
    readme.write_text(readme.read_text() + "\nstale\n")
    before = _snapshot(root)
    monkeypatch.chdir(root)
    main(["lint", "."])
    assert _snapshot(root) == before


def test_errors_exit_one_and_warnings_alone_exit_zero(tmp_path, capsys):
    (tmp_path / "ops.py").write_text('import os\nk = os.getenv("API_KEY")\n')
    (tmp_path / ".env.example").write_text("API_KEY=\n")
    assert main(["lint", str(tmp_path), "--no-manifest"]) == 0
    (tmp_path / "ops.py").write_text('def f():\n    print("x")\n')
    assert main(["lint", str(tmp_path), "--no-manifest"]) == 1
    assert "[C8]" in capsys.readouterr().out


def test_a_missing_manifest_is_c1(tmp_path, capsys):
    (tmp_path / "ops.py").write_text("x = 1\n")
    assert main(["lint", str(tmp_path)]) == 1
    assert "[C1]" in capsys.readouterr().out


def test_a_missing_path_exits_two(tmp_path):
    assert main(["lint", str(tmp_path / "nope")]) == 2


def test_rules_lists_every_rule(capsys):
    assert main(["lint", "--rules"]) == 0
    out = capsys.readouterr().out
    assert all(f"C{n}" in out for n in (1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12))


def test_no_network_records_and_refuses_but_allows_loopback():
    import socket

    seen = []
    with no_network(seen):
        with pytest.raises(OSError, match="C2"):
            socket.create_connection(("example.com", 80), timeout=1)
        with pytest.raises(OSError):
            # nothing listens there, but loopback is not refused by the check
            socket.create_connection(("127.0.0.1", 9), timeout=1)
    assert [a.host for a in seen] == ["example.com"]


def test_a_build_that_reaches_the_network_is_c2(tmp_path):
    root = tmp_path / "net"
    assert main(["init", str(root), "--template", "hello"]) == 0
    ops = root / "src" / "greeting.py"
    ops.write_text("import socket\nsocket.getaddrinfo('example.com', 80)\n" + ops.read_text())
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    env["PYTHONPATH"] = str(root / "src")
    got = subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "lint", "--build", "."],
        cwd=root, env=env, capture_output=True, text=True, timeout=180,
    )  # fmt: skip
    assert got.returncode == 1 and "example.com" in got.stdout, got.stdout + got.stderr


def test_the_build_fills_env_example_names_with_their_value_there(tmp_path, monkeypatch):
    """COST_PLAN C42: `SUMMARY_EVERY=3600` in .env.example is what the build
    sees, not the placeholder; a name with no value gets the placeholder;
    the shell wins; all of it is gone after the build."""
    (tmp_path / ".env.example").write_text(
        "SUMMARY_EVERY=3600\nLLM_API_KEY=\nNAME='quoted'  # a note\nSET=example\n"
    )
    for k in ("SUMMARY_EVERY", "LLM_API_KEY", "NAME"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SET", "shell")
    with _env_contract(tmp_path) as added:
        got = {k: os.environ[k] for k in ("SUMMARY_EVERY", "LLM_API_KEY", "NAME", "SET")}
    assert got == {
        "SUMMARY_EVERY": "3600",
        "LLM_API_KEY": PLACEHOLDER,
        "NAME": "quoted",
        "SET": "shell",
    }
    assert sorted(added) == ["LLM_API_KEY", "NAME", "SUMMARY_EVERY"]
    assert "SUMMARY_EVERY" not in os.environ and os.environ["SET"] == "shell"


def test_a_project_its_manifest_alone_describes_builds_a_graph_that_names_a_resource():
    """ex03: an operonx.toml, its application and a resources.yaml. Its graph names
    `llm:gpt-4o-mini`, and the build said "ResourceHub not initialized" when ex03 had no
    `[project] app` — only a declared application was made importable and given its resources
    before its graphs were built. ([[serve]] is gone, so ex03 declares its service in Python.)"""
    root = Path(__file__).resolve().parents[3] / "examples" / "python" / "ex03_llm_chat"
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    got = subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "lint", "--build", "."],
        cwd=root, env=env, capture_output=True, text=True, timeout=180,
    )  # fmt: skip
    assert "1/1 graph(s) build offline" in got.stdout, got.stdout + got.stderr
    assert got.returncode == 0, got.stdout + got.stderr


BUILT_JOBS = """
from operonx.app import JobOp, ServiceOp, http, operon
from operonx.app.serve import egress, ingress
from operonx.core import END, START, ExecOp, graph, op


@op(bound="sync")
def shout(item: str = "", style=None) -> dict:
    return {"reply": style(item)}


@graph
def door(style):
    src = ingress()
    loud = shout(item=src["item"], style=style)
    out = egress(item=loud["reply"])
    START >> src >> loud >> out >> END


@graph
def plain(style):
    said = shout(item="a", style=style)
    START >> said >> END


@operon
def built():
    ServiceOp("greet", http("POST", "/greet"), graph=door,
              variants={"loud": dict(style=str.upper), "quiet": dict(style=str.lower)})
    JobOp("nightly", graph=ExecOp(door, params={"style": str.upper}), items=[{"item": "a"}])
    JobOp("plainly", graph=ExecOp(plain, params={"style": str.lower}), items=[{"n": 1}])
"""


def test_a_job_handed_an_execop_builds_as_it_is(tmp_path):
    """`JobOp(graph=ExecOp(g, params=...))`, the jobs guide's own form: the build took the
    `ExecOp` for a graph function and called it (C1 "'coroutine' object has no attribute
    'name'"). It builds as it is, named after its graph function; a job running a door's
    graph adds nothing beside the door's variants."""
    root = tmp_path / "built"
    root.mkdir()
    (root / "builtjobs_app.py").write_text(BUILT_JOBS, encoding="utf-8")
    (root / "operonx.toml").write_text(
        '[project]\nname = "built"\napp = "builtjobs_app:built"\n', encoding="utf-8"
    )
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    got = subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "lint", "--build", "."],
        cwd=root, env=env, capture_output=True, text=True, timeout=180,
    )  # fmt: skip
    out = got.stdout + got.stderr
    assert "[C1]" not in out and "3/3 graph(s) build offline" in got.stdout, out
    built = [line.split()[0] for line in got.stdout.splitlines() if "built offline in" in line]
    assert sorted(built) == ["door[loud]", "door[quiet]", "plain"], out
