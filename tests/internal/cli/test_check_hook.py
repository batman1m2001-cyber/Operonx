"""`operonx check --hook`: Claude Code runs it after each file edit (PostToolUse). Fine: no
output and exit 0, so the model spends no call on a check that passed. Wrong: at most 12
lines on stderr, the edited file's problems first, and exit 2 (Claude Code hands stderr to
the model). Its own failure never blocks the agent.

`operonx init` and `operonx gen` put the hook in `.claude/settings.json`, keeping whatever
else is there. A check that builds runs in a subprocess: it imports the project's modules.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from operonx import guide
from operonx.cli import check
from operonx.cli.main import main

pytestmark = pytest.mark.unit

SPECS = Path(__file__).parents[1] / "gen" / "specs"

FLOW = '''"""The program's graph."""
from operonx import END, START, Verdict, check, graph, transform


@transform
def prepare(text: str) -> dict:
    return {"state": {"text": text}}


@check
def gate(state: dict) -> Verdict:
    new = {**state, "gated": True}
    return Verdict(True, result=new)


@graph
def score(text):
    prep = prepare(text=text)
    ok = gate(state=prep["state"])
    START >> prep >> ok >> END
'''

ENTRY = """import sys

from src.flow import score  # noqa: F401


def main():
    return 0


if __name__ == "__main__":
    sys.exit(main())
"""

ENV_READ = 'import os\n\nKEY = os.environ.get("KEY")\n'
NAMES = [f"K{i}" for i in range(14)]


def _program(tmp_path: Path, flow: str = FLOW, entry: str = ENTRY) -> Path:
    root = tmp_path / "qc"
    (root / "src").mkdir(parents=True)
    (root / "operonx.toml").write_text('[project]\nname = "qc"\n')
    # the names the tests read: only C15 is about them
    (root / ".env.example").write_text("".join(f"{k}=\n" for k in ["KEY", *NAMES]))
    (root / "qc.py").write_text(entry)
    (root / "src" / "flow.py").write_text(flow)
    return root


def _event(root: Path, rel: str) -> str:
    path = str(root / rel)
    return json.dumps({"tool_name": "Edit", "tool_input": {"file_path": path}, "cwd": str(root)})


def _hook(root: Path, stdin, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "OPERONX_HOOK_DEBUG")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["FORGE_LOCAL"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "check", "--hook", *args],
        cwd=root,
        env=env,
        input=stdin if isinstance(stdin, str) else None,
        stdin=subprocess.DEVNULL if stdin is None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
    )


def _line(text: str, start: str) -> int:
    return next(i for i, x in enumerate(text.splitlines(), 1) if x.strip().startswith(start))


# -- what it says -------------------------------------------------------------------------


def test_a_generated_project_that_passes_says_nothing(tmp_path):
    root = tmp_path / "notes"
    shutil.copytree(SPECS / "notes", root)
    assert main(["gen", str(root)]) == 0
    got = _hook(root, _event(root, "src/notes/steps.py"))
    assert (got.returncode, got.stdout, got.stderr) == (0, "", "")


def test_a_wiring_error_is_one_line_and_another_files_lint_is_left_out(tmp_path):
    root = _program(tmp_path, entry=ENV_READ + ENTRY)  # qc.py: a lint error, not this edit's
    got = _hook(root, _event(root, "src/flow.py"))
    assert got.returncode == 2 and got.stdout == ""
    lines = got.stderr.splitlines()
    assert lines[0] == "operonx check after editing src/flow.py: 1 problem(s)"
    at = _line(FLOW, "return Verdict(True, result=new)")
    assert lines[1].startswith(f"src/flow.py:{at}: graph score: check 'gate' says yes"), lines
    assert "Write Verdict(True, result={'new': new}) and read ok['new']" in lines[1]  # the fix
    assert len(lines) == 2 and "Traceback" not in got.stderr


def test_lint_errors_are_capped_at_12_lines(tmp_path):
    many = "import os\n\n" + "".join(f'{k} = os.environ.get("{k}")\n' for k in NAMES)
    root = _program(tmp_path, flow=FLOW.replace("result=new)", ")"))
    (root / "src" / "many.py").write_text(many)
    (root / "qc.py").write_text(ENV_READ + ENTRY)
    got = _hook(root, _event(root, "src/many.py"))
    assert got.returncode == 2, got.stderr
    lines = got.stderr.splitlines()
    assert lines[0] == "operonx check after editing src/many.py: 14 problem(s)"
    assert all(x.startswith("src/many.py:") and "[C15]" in x for x in lines[1:11]), lines
    assert lines[11] == "… 4 more" and len(lines) == 12


def test_out_of_time_it_says_nothing(tmp_path):
    root = _program(tmp_path, entry="import time\n\ntime.sleep(60)\n" + ENTRY)
    started = time.monotonic()
    got = _hook(root, _event(root, "qc.py"), "--timeout", "1")
    assert (got.returncode, got.stdout, got.stderr) == (0, "", "")
    assert time.monotonic() - started < 30


# -- what it leaves alone -------------------------------------------------------------------


@pytest.fixture
def ran(monkeypatch):
    """The projects the hook checked, nothing run."""
    seen = []
    monkeypatch.setattr(check, "_fast_problems", lambda root, edited="": seen.append(root) or [])
    return seen


def _in_process(monkeypatch, stdin) -> int:
    monkeypatch.setattr(sys, "stdin", stdin)
    return main(["check", "--hook"])


@pytest.mark.parametrize(
    "rel", ["README.md", "data/notes.txt", ".venv/lib/x.py", "out/run.py", "scratch/try.py"]
)
def test_a_file_that_is_not_the_projects_code_is_ignored(tmp_path, monkeypatch, capfd, ran, rel):
    root = _program(tmp_path)
    assert _in_process(monkeypatch, io.StringIO(_event(root, rel))) == 0
    assert ran == [] and capfd.readouterr() == ("", "")


def test_a_file_outside_any_project_is_ignored(tmp_path, monkeypatch, capfd, ran):
    event = json.dumps({"tool_input": {"file_path": str(tmp_path / "x.py")}, "cwd": str(tmp_path)})
    assert _in_process(monkeypatch, io.StringIO(event)) == 0
    assert ran == [] and capfd.readouterr() == ("", "")


def test_the_declarations_are_checked(tmp_path, monkeypatch, ran):
    root = _program(tmp_path)
    for rel in ("resources.yaml", "operonx.toml", "gen.yaml", "src/flow.py"):
        assert _in_process(monkeypatch, io.StringIO(_event(root, rel))) == 0
    assert ran == [root.resolve()] * 4


def test_no_stdin_or_no_json_checks_the_project_here(tmp_path, monkeypatch, capfd, ran):
    root = _program(tmp_path)
    monkeypatch.chdir(root)
    for stdin in (None, io.StringIO(""), io.StringIO("not json"), io.StringIO("[1]")):
        assert _in_process(monkeypatch, stdin) == 0
    assert ran == [root.resolve()] * 4 and capfd.readouterr() == ("", "")
    monkeypatch.chdir(tmp_path)  # no project here: nothing to check
    assert _in_process(monkeypatch, None) == 0 and len(ran) == 4


def test_no_stdin_at_all_in_a_subprocess(tmp_path):
    root = _program(tmp_path)
    got = _hook(root, None)
    assert got.returncode == 2 and got.stderr.startswith("operonx check: 1 problem(s)\n")


def test_its_own_failure_is_silent_unless_debugging(tmp_path, monkeypatch, capfd):
    root = _program(tmp_path)

    def broken(root, edited=""):
        raise RuntimeError("the hook broke")

    monkeypatch.setattr(check, "_fast_problems", broken)
    monkeypatch.delenv("OPERONX_HOOK_DEBUG", raising=False)
    assert _in_process(monkeypatch, io.StringIO(_event(root, "qc.py"))) == 0
    assert capfd.readouterr() == ("", "")
    monkeypatch.setenv("OPERONX_HOOK_DEBUG", "1")
    assert _in_process(monkeypatch, io.StringIO(_event(root, "qc.py"))) == 1
    err = capfd.readouterr().err
    assert "Traceback" in err and "the hook broke" in err


# -- .claude/settings.json ------------------------------------------------------------------

ENTRY_UV = {
    "matcher": "Edit|Write|MultiEdit|NotebookEdit",
    "hooks": [
        {"type": "command", "command": "uv run --no-sync operonx check --hook", "timeout": 30}
    ],
}
READ_UV = {
    "matcher": "Read",
    "hooks": [
        {"type": "command", "command": "uv run --no-sync operonx check --read-hook", "timeout": 15}
    ],
}


def _settings(root: Path) -> dict:
    return json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))


def test_init_writes_the_hook(tmp_path, capsys):
    root = tmp_path / "demo"
    assert main(["init", str(root), "--uv"]) == 0
    assert "  + .claude/settings.json" in capsys.readouterr().out
    assert _settings(root) == {"hooks": {"PostToolUse": [ENTRY_UV], "PreToolUse": [READ_UV]}}


def test_a_pip_project_runs_the_installed_command():
    assert guide.hook_entry("pip")["hooks"][0]["command"] == "operonx check --hook"


def test_the_hook_is_refreshed_and_everything_else_kept(tmp_path):
    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]}
    old = {"type": "command", "command": "python -m operonx check --hook --old", "timeout": 5}
    mine = {"type": "command", "command": "ruff check"}
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(
        json.dumps(
            {
                "permissions": {"allow": ["Bash(ls)"]},
                "hooks": {
                    "PreToolUse": [other],
                    "PostToolUse": [other, {"matcher": "Write", "hooks": [old, mine]}],
                },
            }
        )
    )
    assert guide.refresh_claude_settings(tmp_path, "uv")
    assert _settings(tmp_path) == {
        "permissions": {"allow": ["Bash(ls)"]},
        "hooks": {
            "PreToolUse": [other, READ_UV],  # the guard before a whole read of a large file
            "PostToolUse": [other, {"matcher": "Write", "hooks": [mine]}, ENTRY_UV],
        },
    }
    before = (tmp_path / ".claude" / "settings.json").read_bytes()
    assert not guide.refresh_claude_settings(tmp_path, "uv")  # current: not written
    assert (tmp_path / ".claude" / "settings.json").read_bytes() == before


def test_a_settings_file_that_is_not_json_is_left_alone(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text("{ not json")
    assert not guide.refresh_claude_settings(tmp_path, "uv")
    assert (tmp_path / ".claude" / "settings.json").read_text() == "{ not json"


def test_gen_writes_the_hook_once(tmp_path, capsys):
    root = tmp_path / "notes"
    shutil.copytree(SPECS / "notes", root)
    (root / ".claude").mkdir()
    (root / ".claude" / "settings.json").write_text('{"model": "opus"}')
    assert main(["gen", str(root)]) == 0
    assert "wrote   .claude/settings.json" in capsys.readouterr().out
    settings = _settings(root)
    assert settings["model"] == "opus"
    assert settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"].endswith(
        "operonx check --hook"
    )
    assert main(["gen", str(root)]) == 0
    out = capsys.readouterr().out
    assert ".claude/settings.json" not in out and "nothing to change" in out


def test_the_same_problem_again_and_again_is_said_once_with_advice_then_in_one_line(tmp_path):
    root = _program(tmp_path, entry=ENV_READ + ENTRY)
    first = _hook(root, _event(root, "src/flow.py"))
    _hook(root, _event(root, "src/flow.py"))
    third = _hook(root, _event(root, "src/flow.py"))
    fourth = _hook(root, _event(root, "src/flow.py"))
    assert "times in a row" not in first.stderr
    assert third.returncode == 2 and "The same problem 3 times in a row" in third.stderr
    assert fourth.returncode == 2
    assert fourth.stderr == "operonx check: the same 1 problem(s) as before (x4)\n"


def _read_hook(event):
    return subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "check", "--read-hook"],
        input=json.dumps(event),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_a_large_file_is_not_read_whole_but_a_range_or_a_small_file_is(tmp_path):
    big = tmp_path / "qc.py"
    big.write_text("x = 1\n" * 3000)
    doc = tmp_path / "BRD.md"
    doc.write_text("# title\n" + "words here\n" * 2000)
    small = tmp_path / "NOTES.md"
    small.write_text("a note\n")
    got = _read_hook({"tool_name": "Read", "tool_input": {"file_path": str(big)}})
    assert got.returncode == 2 and got.stdout == ""
    assert "qc.py is 3000 lines" in got.stderr and "operonx map" in got.stderr
    got = _read_hook({"tool_name": "Read", "tool_input": {"file_path": str(doc)}})
    assert got.returncode == 2 and "Grep its headings" in got.stderr
    for ok in (
        {"file_path": str(big), "offset": 100, "limit": 50},
        {"file_path": str(big), "limit": 200},
        {"file_path": str(small)},
        {"file_path": str(tmp_path / "missing.py")},
        {},
    ):
        got = _read_hook({"tool_name": "Read", "tool_input": ok})
        assert (got.returncode, got.stderr) == (0, ""), ok
