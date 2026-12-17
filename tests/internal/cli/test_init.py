"""`operonx init` makes a project a coding assistant can build on at once: a starter
gen.yaml, then `operonx gen` writes the rest.

The acceptance test is the one a user runs next: `operonx check` passes on the new
project, and its command runs (a program) or its service is listed (``--app``). Each
runs in its own process, with this repo's interpreter, in the new directory.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import operonx
from operonx import guide
from operonx.cli.init import init_project, plan
from operonx.cli.main import main

pytestmark = pytest.mark.unit

#: AGENTS.md's way of working, word for word.
FOUR = [
    "1. Read the requirement once: `operonx gen --outline <file>` lists its items; "
    "`operonx gen --explain` is the spec's vocabulary.",
    "2. Write `gen.yaml`, each node with `req:` pointing at the items it answers; run "
    "`operonx gen` until it prints no problem and no uncovered item.",
    "3. Then work only from packets: `operonx gen --status` names the next node; "
    "`operonx gen --packet NAME` holds all you need to fill it.",
    "4. After each node: `operonx gen --test NAME`, then `operonx check` and the command "
    "it serves.",
]


def _env(project: Path) -> dict:
    env = {**os.environ, "OPERONX_RUNS_DIR": str(project / ".operonx" / "runs")}
    for var in ("VIRTUAL_ENV", "PYTHONPATH", "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        env.pop(var, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _run(argv, cwd: Path, timeout: float = 300) -> subprocess.CompletedProcess:
    got = subprocess.run(
        argv, cwd=cwd, env=_env(cwd), capture_output=True, text=True, timeout=timeout
    )
    assert got.returncode == 0, (
        f"{' '.join(map(str, argv))} failed ({got.returncode}):\n--- stdout\n"
        f"{got.stdout[-4000:]}\n--- stderr\n{got.stderr[-4000:]}"
    )
    return got


def _init(capsys, *argv) -> tuple:
    code = main(["init", *map(str, argv)])
    return code, capsys.readouterr()


def _snapshot(root: Path) -> dict:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".pytest_cache" not in p.parts and "__pycache__" not in p.parts
    }


@pytest.fixture(scope="module", params=["program", "app"])
def project(request, tmp_path_factory):
    root = tmp_path_factory.mktemp(request.param) / "demo"
    flags = ["--app"] if request.param == "app" else []
    assert main(["init", str(root), *flags]) == 0
    return request.param, root


class TestTheNewProject:
    def test_it_passes_check(self, project):
        _, root = project
        got = _run([sys.executable, "-m", "operonx.cli.main", "check", "."], root)
        for line in ("ok    gen", "ok    lint", "ok    tests", "ok    build"):
            assert line in got.stdout, got.stdout

    def test_its_command_runs_or_its_service_is_listed(self, project):
        kind, root = project
        if kind == "program":
            got = _run([sys.executable, "demo.py", "hello", "--who", "ada"], root)
            assert json.loads(got.stdout) == {"text": ""}  # the stub, until it is filled
        else:
            got = _run([sys.executable, "-m", "operonx.cli.main", "serve", "--list"], root)
            assert "/greet" in got.stdout

    def test_it_is_what_gen_yaml_says(self, project, capsys):
        _, root = project
        assert main(["gen", "--check", str(root)]) == 0
        assert "def greeting(who: str) -> dict:" in (root / "src/demo/steps.py").read_text()

    def test_agents_md_holds_the_way_of_working(self, project):
        _, root = project
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        for line in FOUR:
            assert line in agents, line
        own = agents.split(guide.AGENTS_BEGIN)[0]  # what init wrote, not the map
        for gone in (r"operonx add", r"@op\b", r"\bops\b", r"config\.py", r"Python `if`"):
            assert not re.search(gone, own), gone
        assert guide.AGENTS_BEGIN in agents and guide.COMMANDS_BEGIN in agents
        assert (root / "CLAUDE.md").read_text().strip() == "@AGENTS.md"

    def test_agents_md_block_names_the_installed_packages(self, project):
        _, root = project
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        toolchain = "uv" if "uv run " in agents else "pip"  # init's default: uv where installed
        assert guide.agents_block(toolchain=toolchain) in agents
        assert f"operonx {operonx.__version__}" in agents

    def test_the_guide_copy_is_the_installed_guides(self, project):
        _, root = project
        copy = root / ".operonx" / "guide"
        for page in guide.pages():
            assert (copy / "core" / page.name).read_bytes() == page.read_bytes(), page.name
        assert guide.changes(root) == []


def test_agents_md_sends_a_model_to_operonx_know_not_to_the_guide():
    """Every `operonx know X` AGENTS.md names exists; no guide page is referred to."""
    from operonx import know

    text = plan("p")["AGENTS.md"].decode()
    assert not re.search(r"\d\d-[\w-]+\.md", text)
    named = re.findall(r"`operonx know ([a-z0-9 .]+)`", text)
    assert named
    for name in named:
        assert know.lookup(name)[0], name


class TestInit:
    def test_prints_what_it_created_and_the_next_commands(self, tmp_path, capsys, monkeypatch):
        monkeypatch.chdir(tmp_path)
        code, out = _init(capsys, "demo")
        assert code == 0
        assert "demo: a command-line program in demo" in out.out
        assert "  + gen.yaml" in out.out and "wrote   operonx.toml" in out.out
        assert "cd demo" in out.out and "operonx check" in out.out
        assert "python demo.py hello --who ada" in out.out
        code, out = _init(capsys, "svc", "--app")
        assert "svc: a service in svc" in out.out and "operonx serve\n" in out.out

    def test_dir_defaults_to_here_and_name_to_its_basename(self, tmp_path, capsys, monkeypatch):
        here = tmp_path / "shop"
        here.mkdir()
        monkeypatch.chdir(here)
        code, out = _init(capsys)
        assert code == 0
        assert 'name = "shop"' in (here / "operonx.toml").read_text()
        assert "cd " not in out.out

    def test_name_flag(self, tmp_path, capsys):
        assert _init(capsys, tmp_path / "d", "--name", "billing_bot")[0] == 0
        assert "project: billing_bot" in (tmp_path / "d" / "gen.yaml").read_text()
        assert 'name = "billing-bot"' in (tmp_path / "d" / "pyproject.toml").read_text()
        assert (tmp_path / "d" / "billing_bot.py").is_file()

    def test_a_bad_name_is_refused(self, tmp_path, capsys):
        code, out = _init(capsys, tmp_path / "d", "--name", "my app!")
        assert code == 2 and "name" in out.err
        assert not (tmp_path / "d").exists()

    def test_the_1x_flags_are_gone(self, tmp_path, capsys):
        for flag in ("--template", "--http", "--web", "--deploy", "--brd"):
            with pytest.raises(SystemExit) as exc:
                main(["init", str(tmp_path / "d"), flag])
            assert exc.value.code == 2
        capsys.readouterr()

    def test_a_second_init_creates_nothing_and_says_so(self, tmp_path, capsys):
        root = tmp_path / "app1"
        _init(capsys, root)
        before = _snapshot(root)
        code, out = _init(capsys, root)
        assert code == 0
        assert "nothing to create" in out.out and "nothing to change" in out.out
        assert _snapshot(root) == before

    def test_an_existing_file_is_kept_and_a_missing_one_written(self, tmp_path, capsys):
        root = tmp_path / "app1"
        _init(capsys, root)
        (root / "AGENTS.md").unlink()
        (root / "README.md").write_text("# mine\n")
        code, out = _init(capsys, root)
        assert code == 0
        assert (root / "AGENTS.md").is_file()
        assert (root / "README.md").read_text() == "# mine\n"
        created = [line for line in out.out.splitlines() if line.startswith("  + ")]
        assert created == ["  + AGENTS.md"] and "kept" in out.out

    def test_the_project_s_own_code_survives_a_second_init(self, tmp_path, capsys):
        root = tmp_path / "p"
        _init(capsys, root)
        steps = root / "src" / "p" / "steps.py"
        steps.write_text(steps.read_text().replace('return {"text": ""}', 'return {"text": who}'))
        assert _init(capsys, root, "--force")[0] == 0
        assert 'return {"text": who}' in steps.read_text()

    def test_force_overwrites(self, tmp_path, capsys):
        root = tmp_path / "app1"
        _init(capsys, root)
        (root / "README.md").write_text("# mine\n")
        code, out = _init(capsys, root, "--force")
        assert code == 0 and "  ~ README.md (overwritten)" in out.out
        assert (root / "README.md").read_text() != "# mine\n"

    def test_a_spec_with_a_problem_fails_init_and_names_it(self, tmp_path, capsys):
        root = tmp_path / "p"
        root.mkdir()
        (root / "gen.yaml").write_text("project: p\nprogram: p.py\ngraphs: {g: {steps: []}}\n")
        code, out = _init(capsys, root)
        assert code == 2 and "gen.yaml:" in out.err

    def test_a_file_where_the_directory_should_be_is_refused(self, tmp_path, capsys):
        (tmp_path / "f").write_text("x")
        code, out = _init(capsys, tmp_path / "f")
        assert code == 2 and "not a directory" in out.err


class TestGuide:
    def test_path(self, capsys):
        assert main(["guide", "--path"]) == 0
        assert capsys.readouterr().out.strip() == str(guide.path())

    def test_sync_rewrites_a_stale_copy_and_says_what_changed(self, tmp_path, capsys):
        root = tmp_path / "p"
        _init(capsys, root)
        copy = root / ".operonx" / "guide"
        index = (copy / "README.md").read_text()
        (copy / "README.md").write_text(
            index.replace(f"core={operonx.__version__}", "core=0.0.1 gone=1.0")
        )
        (copy / "gone").mkdir()
        (copy / "gone" / "01-x.md").write_text("a package no longer installed")
        (copy / "core" / "99-gone.md").write_text("a page the new version dropped")
        assert main(["guide", "--check", str(root)]) == 1
        assert "core 0.0.1 → " in capsys.readouterr().err
        assert main(["guide", str(root)]) == 0
        out = capsys.readouterr().out
        assert f"core 0.0.1 → {operonx.__version__}" in out and "-gone" in out
        assert not (copy / "gone").exists() and not (copy / "core" / "99-gone.md").exists()
        assert guide.changes(root) == []
        assert main(["guide", "--check", str(root)]) == 0
        assert main(["guide", str(root)]) == 0
        assert "up to date" in capsys.readouterr().out  # twice changes nothing

    def test_the_old_flat_copy_is_replaced(self, tmp_path, capsys):
        root = tmp_path / "p"
        _init(capsys, root)
        copy = root / ".operonx" / "guide"
        for p in list(copy.rglob("*"))[::-1]:
            p.rmdir() if p.is_dir() else p.unlink()
        (copy / "01-ops.md").write_text("old layout")
        (copy / "VERSION").write_text("1.16.0\n")
        assert main(["guide", str(root)]) == 0
        assert sorted(p.name for p in copy.iterdir()) == ["README.md", "core"]

    def test_sync_defaults_to_the_project_above_here(self, tmp_path, capsys, monkeypatch):
        root = tmp_path / "p"
        _init(capsys, root)
        (root / ".operonx" / "guide" / "core" / "01-ops.md").write_text("edited")
        monkeypatch.chdir(root / "src")
        assert main(["guide"]) == 0
        assert (root / ".operonx" / "guide" / "core" / "01-ops.md").read_bytes() == (
            guide.path() / "01-ops.md"
        ).read_bytes()

    def test_outside_a_project_it_says_so(self, tmp_path, capsys, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert main(["guide"]) == 2
        assert "operonx.toml" in capsys.readouterr().err

    def test_agents_md_gets_the_block_once_and_keeps_the_rest(self, tmp_path):
        (tmp_path / "AGENTS.md").write_text("# mine\n\nmy rules\n")
        guide.sync(tmp_path)
        text = (tmp_path / "AGENTS.md").read_text()
        block = guide.agents_block(toolchain="pip")  # no uv.lock here
        assert text.startswith("# mine\n\nmy rules\n") and block in text
        guide.sync(tmp_path)
        assert (tmp_path / "AGENTS.md").read_text() == text

    def test_a_new_project_has_the_marked_commands(self):
        for toolchain in ("uv", "pip"):
            files = plan("p", toolchain=toolchain)
            assert guide.commands_block(toolchain) in files["AGENTS.md"].decode()

    def test_an_older_projects_commands_get_the_new_ones(self, tmp_path):
        """A project whose commands section is unmarked, and holds only lines the block
        has, gets the marked block; nothing else in the file moves."""
        old = (
            "# p\n\n## Commands\n\n```bash\n"
            "pytest                 # the tests: keep them green\n"
            "```\n\n## Rules\n\n- mine\n"
        )
        (tmp_path / "AGENTS.md").write_text(old)
        guide.sync(tmp_path)  # no uv.lock: pip
        text = (tmp_path / "AGENTS.md").read_text()
        assert guide.commands_block("pip") in text and "operonx gen" in text
        assert text.startswith("# p\n\n## Commands\n\n<!-- operonx:commands -->")
        assert "<!-- /operonx:commands -->\n\n## Rules\n\n- mine\n" in text
        guide.sync(tmp_path)
        assert (tmp_path / "AGENTS.md").read_text() == text

    def test_a_commands_section_someone_edited_is_left_alone(self, tmp_path):
        mine = "## Commands\n\n```bash\npytest\nmake deploy   # ours\n```\n\n## Rules\n"
        (tmp_path / "AGENTS.md").write_text(mine)
        guide.sync(tmp_path)
        text = (tmp_path / "AGENTS.md").read_text()
        assert text.startswith(mine) and guide.COMMANDS_BEGIN not in text

    def test_a_marked_block_is_rewritten_and_the_rest_kept(self, tmp_path):
        (tmp_path / "uv.lock").write_text("")
        stale = f"# p\n\n## Commands\n\n{guide.COMMANDS_BEGIN}\nold\n{guide.COMMANDS_END}\n\nmake deploy\n"
        (tmp_path / "AGENTS.md").write_text(stale)
        guide.sync(tmp_path)
        text = (tmp_path / "AGENTS.md").read_text()
        assert (
            guide.commands_block("uv") in text
            and "\nold\n" not in text
            and "uv run operonx gen" in text
        )
        assert "\n\nmake deploy\n" in text

    def test_no_other_command_writes_a_stale_copy(self, tmp_path, capsys, monkeypatch):
        root = tmp_path / "p"
        _init(capsys, root)
        page = root / ".operonx" / "guide" / "core" / "01-ops.md"
        page.write_text("stale")
        monkeypatch.chdir(root)
        main(["lint", "."])
        assert page.read_text() == "stale" and guide.changes(root)

    def test_path_and_sync_together_are_refused(self, capsys):
        with pytest.raises(SystemExit) as exc:
            main(["guide", "--path", "--sync"])
        assert exc.value.code == 2


# ── an editable operonx (DX_PLAN X2) ────────────────────────────────────────


def _checkout(root):
    """A stand-in operonx checkout: its pyproject names operonx."""
    (root / "operonx").mkdir(parents=True)
    (root / "operonx" / "__init__.py").write_text("")
    (root / "pyproject.toml").write_text('[project]\nname = "operonx"\n')
    return root


def test_init_editable_pins_the_checkout(tmp_path):
    checkout = _checkout(tmp_path / "Operon")
    init_project(tmp_path / "proj", editable=checkout, generate=False)
    text = (tmp_path / "proj" / "pyproject.toml").read_text()
    assert '[tool.uv.sources]\noperonx = { path = "../Operon", editable = true }' in text


def test_init_inside_a_checkout_pins_it_unasked(tmp_path):
    checkout = _checkout(tmp_path / "Operon")
    init_project(checkout / "examples" / "demo", generate=False)
    text = (checkout / "examples" / "demo" / "pyproject.toml").read_text()
    assert 'operonx = { path = "../..", editable = true }' in text


def test_init_elsewhere_uses_pypi(tmp_path):
    init_project(tmp_path / "proj", generate=False)
    text = (tmp_path / "proj" / "pyproject.toml").read_text()
    assert "tool.uv.sources" not in text and "{{" not in text


def test_init_editable_refuses_a_folder_without_operonx(tmp_path):
    from operonx.cli.init import InitError

    with pytest.raises(InitError, match="no operonx package"):
        init_project(tmp_path / "proj", editable=tmp_path, generate=False)


# --- uv or pip ---------------------------------------------------------------


@pytest.mark.parametrize("app", [False, True])
def test_a_pip_project_names_no_uv_command(app):
    files = plan("proj", app=app, toolchain="pip")
    for rel in ("AGENTS.md", "README.md"):
        text = files[rel].decode()
        assert not re.search(r"\buv ", text), rel  # no uv command at all
    assert 'pip install -e ".[test]"' in files["README.md"].decode()
    assert ".venv/bin/activate" in files["AGENTS.md"].decode()


def test_a_uv_project_names_uv_commands():
    files = plan("proj", toolchain="uv")
    assert "uv run pytest" in files["AGENTS.md"].decode()
    assert "uv sync" in files["README.md"].decode()
    assert "{{" not in b"".join(files.values()).decode()


def test_one_pyproject_serves_both():
    try:
        import tomllib
    except ImportError:  # 3.10
        import tomli as tomllib

    a = plan("My_App", toolchain="uv")["pyproject.toml"]
    b = plan("My_App", toolchain="pip")["pyproject.toml"]
    assert a == b
    meta = tomllib.loads(a.decode())
    tools = meta["project"]["optional-dependencies"]["test"]  # pip: .[test]
    assert any(r.startswith("pytest") for r in tools)
    assert meta["dependency-groups"]["dev"] == ["my-app[test]"]  # uv sync installs it too
    served = tomllib.loads(plan("My_App", app=True)["pyproject.toml"].decode())
    assert served["project"]["dependencies"][0].startswith("operonx[serve]>=")


def test_comments_line_up_in_shell_blocks():
    from operonx.cli.init import _align

    text = "x\n```bash\na  # one\nlonger cmd   # two\nno comment\n```\nb  # not code"
    assert _align(text) == (
        "x\n```bash\na            # one\nlonger cmd   # two\nno comment\n```\nb  # not code"
    )


def test_init_prints_the_toolchains_steps(tmp_path, capsys):
    code, out = _init(capsys, tmp_path / "p", "--pip")
    assert code == 0
    steps = out.out.split("Next:")[1]
    assert 'pip install -e ".[test]"' in steps and "uv " not in steps
    code, out = _init(capsys, tmp_path / "q", "--uv")
    assert "uv sync" in out.out and "09-studio.md" in out.out


def test_init_defaults_to_uv_only_where_it_is_installed(tmp_path, monkeypatch, capsys):
    from operonx.cli import init as init_mod

    monkeypatch.setattr(init_mod.shutil, "which", lambda name: None)
    _init(capsys, tmp_path / "p")
    assert "uv run" not in (tmp_path / "p" / "AGENTS.md").read_text(encoding="utf-8")
    monkeypatch.setattr(init_mod.shutil, "which", lambda name: "/usr/bin/uv")
    _init(capsys, tmp_path / "q")
    assert "uv run pytest" in (tmp_path / "q" / "AGENTS.md").read_text(encoding="utf-8")


def test_the_guide_block_follows_the_project(tmp_path):
    root = tmp_path / "p"
    init_project(root, toolchain="pip", generate=False)
    guide.sync(root)  # no uv.lock: pip
    text = (root / "AGENTS.md").read_text(encoding="utf-8")
    assert "`pip install -U operonx`, then `operonx guide`" in text
    (root / "uv.lock").write_text("")
    guide.sync(root)  # moved to uv
    assert "uv lock --upgrade-package operonx" in (root / "AGENTS.md").read_text(encoding="utf-8")
