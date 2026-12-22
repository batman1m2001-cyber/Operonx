"""``operonx skills list|show|lint`` on a small project."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from operonx.cli import main as cli

from operonx_agents.skills.cli import main
from tests.test_skills import write

APP = '''
from operonx import END, START, graph, op
from operonx.agents import Agent, AgentOp, Model, Skills, tool
from operonx.app import http, operon, ServiceOp

print("the project prints")


@tool
def refund(order_id: str) -> str:
    """Pay back."""
    return order_id


support = Agent(name="support", model=Model("m"), tools=[refund], skills=Skills("skills"))


@graph
def flow(question):
    a = AgentOp.of(agent=support, input=question)
    START >> a >> END


@operon
def shop():
    ServiceOp("ask", listener=http("POST", "/ask"), graph=flow)
'''


@pytest.fixture
def project(tmp_path) -> Path:
    write(tmp_path / "skills", "greet")
    write(tmp_path / "skills", "pay", "1. `refund` — pay back", inputs="{order_id: str}")
    write(tmp_path / ".claude" / "skills", "mine")
    return tmp_path


def with_app(root: Path, source: str = APP) -> Path:
    (root / "shop.py").write_text(source, "utf-8")
    (root / "operonx.toml").write_text('[project]\nname = "shop"\napp = "shop:shop"\n')
    return root


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    """In a process of its own: one process loads one project."""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "skills", *args],
        cwd=root.parent, env=env, capture_output=True, encoding="utf-8", timeout=120,
    )  # fmt: skip


def test_the_command_is_listed():
    assert cli.DELEGATED["skills"][0] == "operonx.cli.skills"


def test_without_operonx_agents_it_says_so(monkeypatch, capsys):
    class Absent:
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] == "operonx_agents":
                raise ModuleNotFoundError(name, name="operonx_agents")

    for name in [n for n in sys.modules if n.split(".")[0] == "operonx_agents"]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(sys, "meta_path", [Absent(), *sys.meta_path])
    assert cli.main(["skills", "list"]) == 2
    assert "pip install operonx-agents" in capsys.readouterr().err


def test_a_loaded_project(project):
    with_app(project)
    listed = run(project, "list", str(project), "--json")
    assert listed.returncode == 0, listed.stderr
    greet, pay = json.loads(listed.stdout)
    assert (greet["name"], greet["kind"], greet["agents"]) == ("greet", "guide", ["support"])
    assert pay["file"] == "skills/pay/SKILL.md"
    assert pay["steps"] == [{"label": "pay back", "target": "refund", "kind": "function"}]
    lint = run(project, "lint", str(project))
    assert (lint.returncode, lint.stdout) == (0, "operonx skills lint: 2 skill(s), clean\n"), (
        lint.stderr
    )


def test_lint_reports_the_file_and_the_agent_rules(project):
    with_app(project)
    write(project / "skills", "bad", "1. `nothing` — go", description="|\n  a\n  b")
    lint = run(project, "lint", str(project), "--json")
    assert lint.returncode == 1, lint.stderr
    out = json.loads(lint.stdout)
    assert out["agents"] == {"checked": True, "why": None}
    assert [(p["rule"], p["file"]) for p in out["problems"]] == [
        ("S2", "skills/bad/SKILL.md"),
        ("S3", "skills/bad/SKILL.md"),
    ]


def test_a_project_that_does_not_load_still_gets_the_file_checks(project):
    with_app(project, "raise RuntimeError('boom')")
    write(project / "skills", "greet", description="|\n  a\n  b")
    lint = run(project, "lint", str(project))
    assert lint.returncode == 1
    assert "skills/greet/SKILL.md:3: [S2]" in lint.stdout
    assert "does not load" in lint.stderr and "boom" in lint.stderr


def test_no_project_is_the_file_checks_alone(project, capfd):
    assert main(["lint", str(project)]) == 0
    said = capfd.readouterr()
    assert "2 skill(s), clean" in said.out and "no operonx.toml" in said.err
    write(project / "skills", "bad", "1. `x`")
    assert main(["lint", str(project)]) == 1
    assert "[S3]" in capfd.readouterr().out


def test_show_and_list_as_text(project, capfd):
    assert main(["show", "pay", str(project)]) == 0
    out = capfd.readouterr().out
    assert "inputs: order_id: str" in out and "1. refund: pay back" in out
    assert main(["list", str(project)]) == 0
    out = capfd.readouterr().out
    assert "greet  guide" in out and "mine" not in out
    assert main(["show", "nope", str(project)]) == 1
    assert "The skills: greet, pay" in capfd.readouterr().err


def test_the_project_description_has_the_skills_and_a_broken_one_does_not_stop_it(tmp_path):
    """``operonx extract``: what the studio draws. The files are said from the project."""
    good = tmp_path / "skills" / "greet"
    bad = tmp_path / "skills" / "close"
    for folder, target in ((good, "look"), (bad, "nothing_here")):
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {folder.name}\ndescription: Do it.\ninputs: {{who: str}}\n---\n\n"
            f"## Steps\n1. `{target}` — do it\n",
            encoding="utf-8",
        )
    (tmp_path / "skilled_main.py").write_text(
        "from pathlib import Path\n"
        "from operonx.core import END, START, graph\n"
        "from operonx_agents import Agent, AgentOp, Model, Skills, tool\n"
        "@tool\n"
        "def look(who: str) -> str:\n"
        '    """Look."""\n'
        "    return who\n"
        "bot = Agent(name='bot', model=Model('m'), instructions='x', tools=[look],\n"
        "            skills=Skills(Path(__file__).parent / 'skills'))\n"
        "@graph\n"
        "def flow(q):\n"
        "    a = AgentOp.of(agent=bot, input=q)\n"
        "    START >> a >> END\n"
        "    return {'out': a['output']}\n",
        encoding="utf-8",
    )
    (tmp_path / "operonx.toml").write_text(
        '[project]\nname = "p"\n[[graph]]\nname = "flow"\nentry = "skilled_main:flow"\n',
        encoding="utf-8",
    )
    done = subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "extract", str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert done.returncode == 0, done.stderr
    (node,) = json.loads(done.stdout)["graphs"][0]["nodes"]
    close, greet = node["agent"]["skills"]
    assert greet["file"] == "skills/greet/SKILL.md" and greet["problems"] == []
    assert close["problems"][0]["file"] == "skills/close/SKILL.md"
    assert close["problems"][0]["rule"] == "S3"
    assert [t["name"] for t in node["agent"]["tools"]] == ["look"]
    assert not [p for p in node["parts"] if p["name"] in ("greet", "close")]
