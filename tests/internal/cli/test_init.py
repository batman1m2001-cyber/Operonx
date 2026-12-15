"""`operonx init` makes a project a coding assistant can build on at once.

The acceptance test for every template is the one a user runs next: the
generated project's own tests pass, and the CLIs load its application and
list every service and job it declares. Each runs in its own process, with
this repo's interpreter, in the generated directory — exactly what the
README tells the user to run.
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
from operonx.cli.init import PARTS, plan
from operonx.cli.main import TEMPLATES, main

pytestmark = pytest.mark.unit

BIN = Path(sys.executable).parent

#: What each template's application declares — the test fails if a
#: template drops one, and if the CLIs do not list one.
DECLARED = {
    "hello": {"service": "greet", "job": "greet_people"},
    "chat": {"service": "chat", "job": "answer_questions"},
    "agent": {"service": "assistant", "job": "ask_assistant"},
}

#: Every shape init makes: a template and its flags (none, --http, --web;
#: --deploy or not). One shape per template runs by default, all with -m slow.
FLAGS = [(*a, *b) for a in ((), ("--http",), ("--web",)) for b in ((), ("--deploy",))]
FAST = {("hello",), ("chat", "--http"), ("agent", "--web", "--deploy")}
SHAPES = [
    pytest.param(
        (t, *f),
        id="-".join([t, *(x[2:] for x in f)]),
        marks=[] if (t, *f) in FAST else [pytest.mark.slow],
    )
    for t in DECLARED
    for f in FLAGS
]

#: operonx-agents' source in this repo: the agent template's code imports it.
AGENTS_SRC = Path(__file__).resolve().parents[3] / "packages" / "operonx-agents"


def _env(project: Path) -> dict:
    env = {**os.environ, "OPERONX_RUNS_DIR": str(project / ".operonx" / "runs")}
    for var in ("VIRTUAL_ENV", "PYTHONPATH", "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        env.pop(var, None)
    if AGENTS_SRC.is_dir():
        env["PYTHONPATH"] = str(AGENTS_SRC)
    return env


def _run(argv, cwd: Path, timeout: float = 180) -> subprocess.CompletedProcess:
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


def test_every_template_is_declared_here():
    assert sorted(TEMPLATES) == sorted(DECLARED)
    assert len(SHAPES) == 18


#: What a template's generated code needs besides operonx: its tests and
#: CLIs run only where that is installed (core cannot depend on it).
NEEDS = {"agent": "operonx_agents"}  # the package behind operonx.agents


def _installed(module: str) -> bool:
    import importlib.util

    return importlib.util.find_spec(module) is not None


@pytest.fixture(scope="module", params=SHAPES)
def project(request, tmp_path_factory):
    """One fresh project per shape, made through the CLI's entry point."""
    template, *flags = request.param
    root = tmp_path_factory.mktemp(template) / "myapp"
    assert main(["init", str(root), "--template", template, *flags]) == 0
    return template, root


def _parts(root: Path) -> list:
    return re.search(r"^parts = (\[.*?\])", (root / "operonx.toml").read_text(), re.M)[1]


def _needs_its_package(template: str) -> None:
    module = NEEDS.get(template)
    if module and not _installed(module) and not AGENTS_SRC.is_dir():
        pytest.skip(f"the {template} template's code imports {module}, which is not installed")


def test_the_agent_template_is_built_on_operonx_agents(tmp_path):
    """`operonx init --template agent` writes the operonx-agents API (D3):
    the package is declared and imported by its short name, and nothing
    uses the removed built-in agents API."""
    root = tmp_path / "bot"
    assert main(["init", str(root), "--template", "agent", "--http"]) == 0
    pyproject = (root / "pyproject.toml").read_text()
    assert '"operonx-agents>=' in pyproject
    code = {p.relative_to(root).as_posix(): p.read_text() for p in root.rglob("*.py")}
    assert not [p for p, t in code.items() if "build_react_agent" in t or "operonx_agents" in t]
    feature = code["src/assistant.py"]  # the feature's logic (COST_PLAN K4)
    assert "AgentOp.of(" in feature and "Agent(" in feature
    assert "agent_service(" in code["app/assistant.py"]  # how it is served (APP_LAYOUT_PLAN)
    assert "operonx.agents.testing" in code["tests/assistant/test_assistant.py"]
    for other in ("hello", "chat"):
        assert b"operonx-agents" not in plan(other, "x", parts=PARTS)["pyproject.toml"]


def test_the_root_operon_is_named_after_the_project_as_a_python_name():
    files = plan("hello", "My-Shop")
    assert b"\ndef my_shop():\n" in files["app/main.py"]
    assert b'app  = "app.main:my_shop"' in files["operonx.toml"]
    # a name app/main.py binds already (the feature's zone) gets _app
    files = plan("hello", "greeting")
    assert b"\ndef greeting_app():\n    greeting()" in files["app/main.py"]
    assert b'app  = "app.main:greeting_app"' in files["operonx.toml"]


def test_the_parts_decide_the_files_and_the_dependency():
    files = {flags: plan("hello", "x", parts=flags) for flags in ((), ("web",), ("deploy",))}
    assert (
        b"ServiceOp(" not in files[()]["app/greeting.py"]
        and "web/static/index.html" not in files[()]
    )
    web = {
        "web/static/index.html",
        "web/static/pages/home.js",
        "web/static/components/ask.js",
        "web/static/lib/api.js",
    }
    assert web <= set(files[("web",)])
    assert b"ServiceOp(" in files[("web",)]["app/greeting.py"]  # web brings http
    # D8: one BASE in web/static/lib/api.js, every route under /api/
    api = files[("web",)]["web/static/lib/api.js"].decode()
    assert 'export const BASE = "";' in api and "fetch(BASE + path" in api
    assert b'http("POST", "/api/greet"' in files[("web",)]["app/greeting.py"]
    assert b'post("/api/greet"' in files[("web",)]["web/static/pages/home.js"]
    assert "deploy/Dockerfile" in files[("deploy",)] and "deploy/Dockerfile" not in files[()]
    assert b'"operonx>=' in files[()]["pyproject.toml"]  # offline: no serve extra
    assert b'"operonx[serve]>=' in files[("web",)]["pyproject.toml"]
    assert b'"operonx[serve,openai]>=' in plan("chat", "x", parts=["http"])["pyproject.toml"]
    assert b'parts = ["hello", "http", "web"]' in files[("web",)]["operonx.toml"]
    assert not [rel for f in files.values() for rel, text in f.items() if b"{{" in text]


class TestTheGeneratedProject:
    def test_its_own_tests_pass(self, project):
        template, root = project
        _needs_its_package(template)
        got = _run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], root)
        assert " passed" in got.stdout and "failed" not in got.stdout

    def test_the_clis_list_every_service_and_job(self, project):
        template, root = project
        _needs_its_package(template)
        http, web = '"http"' in _parts(root), '"web"' in _parts(root)
        want = {
            "services": [DECLARED[template]["service"]] * http + ["web"] * web,
            "jobs": [DECLARED[template]["job"]],
        }
        # what the app declares, read the way the CLIs load it
        described = _run(
            [
                sys.executable,
                "-c",
                "import json; from operonx.app import Application; "
                "d = Application.find('.').describe(); "
                "print(json.dumps({'name': d['name'], "
                "'services': [s['name'] for s in d['services']], "
                "'jobs': [j['name'] for j in d['jobs']]}))",
            ],
            root,
        )
        got = json.loads(described.stdout.strip().splitlines()[-1])
        assert got == {"name": "myapp", **want}

        jobs = _run([str(BIN / "operonx"), "run", "--list"], root).stdout
        assert f"  {want['jobs'][0]} " in jobs, jobs
        if http:
            served = _run([str(BIN / "operonx"), "serve", "--list"], root).stdout
            assert served.splitlines()[0] == "myapp"
            for name in want["services"]:
                assert f"    {name} " in served, served

    def test_its_pages_are_never_cached_stale(self, project):
        # n pods or a rolling deploy: an old ui.js beside a new app.js leaves the page on
        # "Loading…", so every file under web/static/ says no-cache (the browser revalidates)
        template, root = project
        if '"web"' not in _parts(root):
            pytest.skip("no web/")
        _needs_its_package(template)
        got = _run(
            [
                sys.executable,
                "-c",
                "from starlette.testclient import TestClient; from operonx.app import Application; "
                "c = TestClient(Application.find('.').service('web').app); "
                "print([(c.get(p).status_code, c.get(p).headers.get('cache-control')) "
                "for p in ('/', '/lib/api.js')])",
            ],
            root,
        )
        assert got.stdout.strip().splitlines()[-1] == "[(200, 'no-cache'), (200, 'no-cache')]"

    def test_it_follows_the_layout(self, project):
        template, root = project
        manifest = (root / "operonx.toml").read_text()
        assert 'app  = "app.main:myapp"' in manifest
        assert 'src  = ["src", "."]' in manifest
        assert 'overlay = "resources.yaml"' in manifest
        assert "[tracing]" in manifest and 'sinks = ["local"]' in manifest
        assert "[[serve]]" not in manifest and "[[job]]" not in manifest
        main_py = (root / "app" / "main.py").read_text()
        assert '@operon(\n    "myapp",' in main_py and "\ndef myapp():\n" in main_py
        feature = TEMPLATES[template].feature
        # src/<feature>.py computes (ops, graph); app/<feature>.py exposes it, a zone (an
        # @operon making its JobOp and ServiceOp), and app/main.py's @operon calls the zone
        src = sorted(p.name for p in (root / "src").iterdir() if p.name != "__pycache__")
        assert src == ["_shared", f"{feature}.py"]
        code = (root / "src" / f"{feature}.py").read_text()
        assert "@graph" in code and "JobOp" not in code and "ServiceOp" not in code
        exposed = (root / "app" / f"{feature}.py").read_text()
        assert f"@operon\ndef {feature}():\n    JobOp(\n" in exposed
        assert f"from app.{feature} import {feature}\n" in main_py
        assert f"\n    {feature}()" in main_py
        http = '"http"' in _parts(root)
        assert ("ServiceOp(" in exposed or "agent_service(" in exposed) == http
        if '"web"' in _parts(root):  # a mount at / answers every path: after the zone
            assert main_py.index(f"{feature}()") < main_py.index('ServiceOp(\n        "web"')
        assert (root / "web" / "static" / "index.html").is_file() == ('"web"' in _parts(root))
        assert (root / "deploy" / "Dockerfile").is_file() == ('"deploy"' in _parts(root))
        assert list((root / "tests" / feature).glob("test_*.py"))
        assert list((root / "data").glob("*.jsonl"))
        pyproject = (root / "pyproject.toml").read_text()
        assert f">={operonx.__version__}" in pyproject
        assert ("operonx[serve" in pyproject) == http
        ignored = (root / ".gitignore").read_text().split()
        for entry in (".env", ".operonx/runs/", ".venv/", "__pycache__/"):
            assert entry in ignored
        assert not (root / ".env").exists()  # secrets are the user's to write

    def test_it_lints_clean(self, project):
        template, root = project
        _needs_its_package(template)
        _run([str(BIN / "operonx"), "lint"], root)

    def test_secrets_are_variables_and_listed_in_env_example(self, project):
        _, root = project
        resources = (root / "resources.yaml").read_text()
        example = (root / ".env.example").read_text()
        assert "llm:" in resources and "${LLM_API_KEY}" in resources
        assert "LLM_API_KEY=" in example
        assert "sk-" not in resources

    def test_no_print_in_generated_code(self, project):
        _, root = project
        for path in root.rglob("*.py"):
            assert "print(" not in path.read_text(), path

    def test_ruff_finds_nothing(self, project):
        template, root = project
        if subprocess.run([sys.executable, "-m", "ruff", "--version"]).returncode != 0:
            pytest.skip("ruff is not installed")
        _run([sys.executable, "-m", "ruff", "check", "--no-cache", "."], root)
        _run([sys.executable, "-m", "ruff", "format", "--check", "--no-cache", "."], root)


class TestForCodingAssistants:
    def test_agents_md_and_claude_md(self, project):
        _, root = project
        agents = (root / "AGENTS.md").read_text()
        for must in (
            ".operonx/guide/README.md",
            "app/main.py",
            "src/<feature>.py",
            "resources.yaml",
            ".env",
            "print()",
            "LOGGER",
            "operonx guide",
            guide.AGENTS_BEGIN,
            "pytest",
            "operonx serve",
        ):
            assert must in agents, must
        assert (root / "CLAUDE.md").read_text().strip() == "@AGENTS.md"

    @pytest.mark.parametrize("parts", [(), ("http", "web")])
    def test_agents_md_sends_a_model_to_operonx_know_not_to_the_guide(self, parts):
        """AGENTS.md (operonx 2, step 8) holds no guide page reference: a model
        looks things up with `operonx know`. Every `operonx know X` it names
        exists."""
        from operonx import know
        from operonx.cli.init import plan

        text = plan("hello", "p", parts=parts)["AGENTS.md"].decode()
        assert not re.search(r"\d\d-[\w-]+\.md", text)
        named = re.findall(r"`operonx know ([a-z0-9 .]+)`", text)
        assert named
        for name in named:
            assert know.lookup(name)[0], name

    def test_agents_md_block_names_the_installed_packages(self, project):
        _, root = project
        agents = (root / "AGENTS.md").read_text()
        assert guide.agents_block() in agents
        assert f"operonx {operonx.__version__}" in agents

    def test_the_guide_copy_is_the_installed_guides(self, project):
        _, root = project
        copy = root / ".operonx" / "guide"
        for page in guide.pages():
            assert (copy / "core" / page.name).read_bytes() == page.read_bytes(), page.name
        index = (copy / "README.md").read_text()
        assert f"core={operonx.__version__}" in index and "core/01-ops.md" in index
        assert guide.changes(root) == []


class TestInit:
    def test_prints_what_it_created_and_the_next_commands(self, tmp_path, capsys, monkeypatch):
        monkeypatch.chdir(tmp_path)
        code, out = _init(capsys, "demo")
        assert code == 0
        assert "operonx.toml" in out.out and "AGENTS.md" in out.out
        assert "cd demo" in out.out
        assert "pytest" in out.out and "operonx run greet_people" in out.out
        assert "operonx serve\n" not in out.out  # nothing to serve without --http
        code, out = _init(capsys, "web", "--web")
        assert "hello + http + web" in out.out and "operonx serve\n" in out.out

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
        assert 'name = "billing_bot"' in (tmp_path / "d" / "operonx.toml").read_text()
        assert 'name = "billing-bot"' in (tmp_path / "d" / "pyproject.toml").read_text()

    def test_a_bad_name_is_refused(self, tmp_path, capsys):
        code, out = _init(capsys, tmp_path / "d", "--name", "my app!")
        assert code == 2 and "name" in out.err
        assert not (tmp_path / "d").exists()

    def test_an_unknown_template_is_refused_with_the_choices(self, tmp_path, capsys):
        with pytest.raises(SystemExit) as exc:
            main(["init", str(tmp_path / "d"), "--template", "nope"])
        assert exc.value.code == 2
        assert "hello" in capsys.readouterr().err

    def test_a_second_init_creates_nothing_and_says_so(self, tmp_path, capsys):
        root = tmp_path / "app1"
        _init(capsys, root)
        before = _snapshot(root)
        code, out = _init(capsys, root)
        assert code == 0
        assert "nothing to create" in out.out
        assert _snapshot(root) == before

    def test_an_existing_project_only_gets_what_is_missing(self, tmp_path, capsys):
        root = tmp_path / "app1"
        _init(capsys, root)
        (root / "AGENTS.md").unlink()
        (root / "app" / "main.py").write_text("# mine\n")
        code, out = _init(capsys, root)
        assert code == 0
        assert (root / "AGENTS.md").is_file()
        assert (root / "app" / "main.py").read_text() == "# mine\n"  # never overwritten
        created = [line for line in out.out.splitlines() if line.startswith("  + ")]
        assert created == ["  + AGENTS.md"]
        assert "kept" in out.out

    def test_a_part_added_later_matches_a_project_made_with_it(self, tmp_path, capsys):
        later, at_once = tmp_path / "a" / "p", tmp_path / "b" / "p"
        _init(capsys, later, "-t", "chat")
        code, out = _init(capsys, later, "--web")
        assert code == 0 and "chat + http + web" in out.out
        assert "  ~ app/chat.py" in out.out and "  ~ app/main.py" in out.out
        _init(capsys, at_once, "-t", "chat", "--web")
        assert _snapshot(later) == _snapshot(at_once)

    def test_an_edited_file_is_kept_and_the_lines_to_add_printed(self, tmp_path, capsys):
        root = tmp_path / "p"
        _init(capsys, root)
        mine = (root / "app" / "greeting.py").read_text() + "# mine\n"
        (root / "app" / "greeting.py").write_text(mine)
        code, out = _init(capsys, root, "--http")
        assert code == 0
        assert (root / "app" / "greeting.py").read_text() == mine
        assert "! app/greeting.py" in out.out
        assert 'http("POST", "/api/greet", port=PORT),' in out.out  # a line to add by hand
        assert "`operonx serve` serves POST /api/greet" in (root / "app" / "main.py").read_text()
        assert 'parts = ["hello", "http"]' in (root / "operonx.toml").read_text()

    def test_the_template_is_chosen_once(self, tmp_path, capsys):
        root = tmp_path / "p"
        _init(capsys, root)
        code, out = _init(capsys, root, "-t", "chat")
        assert code == 2 and "hello project" in out.err

    def test_force_overwrites(self, tmp_path, capsys):
        root = tmp_path / "app1"
        _init(capsys, root)
        (root / "app" / "main.py").write_text("# mine\n")
        assert _init(capsys, root, "--force")[0] == 0
        assert "\ndef app1():\n    greeting()" in (root / "app" / "main.py").read_text()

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

    def test_a_new_project_has_the_marked_commands(self, tmp_path):
        for toolchain in ("uv", "pip"):
            files = plan("hello", "p", toolchain=toolchain)
            assert guide.commands_block(toolchain) in files["AGENTS.md"].decode()

    def test_an_older_projects_commands_get_the_new_ones(self, tmp_path):
        """A project from before `operonx lint` (its section unmarked, without
        the lint line) gets the marked block; nothing else in the file moves."""
        old = (
            "# p\n\n## Commands\n\n```bash\n"
            "pytest                 # the tests: keep them green\n"
            "operonx serve --list   # every service, and where it listens\n"
            "operonx run --list     # every job\n"
            "```\n\n## Rules\n\n- mine\n"
        )
        (tmp_path / "AGENTS.md").write_text(old)
        guide.sync(tmp_path)  # no uv.lock: pip
        text = (tmp_path / "AGENTS.md").read_text()
        assert guide.commands_block("pip") in text and "operonx lint" in text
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
            and "old" not in text
            and "uv run operonx lint" in text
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
    from operonx.cli.init import init_project

    checkout = _checkout(tmp_path / "Operon")
    init_project(tmp_path / "proj", template="hello", editable=checkout)
    text = (tmp_path / "proj" / "pyproject.toml").read_text()
    assert '[tool.uv.sources]\noperonx = { path = "../Operon", editable = true }' in text


def test_init_inside_a_checkout_pins_it_unasked(tmp_path):
    from operonx.cli.init import init_project

    checkout = _checkout(tmp_path / "Operon")
    init_project(checkout / "examples" / "demo", template="hello")
    text = (checkout / "examples" / "demo" / "pyproject.toml").read_text()
    assert 'operonx = { path = "../..", editable = true }' in text


def test_init_elsewhere_uses_pypi(tmp_path):
    from operonx.cli.init import init_project

    init_project(tmp_path / "proj", template="hello")
    text = (tmp_path / "proj" / "pyproject.toml").read_text()
    assert "tool.uv.sources" not in text and "{{sources}}" not in text


def test_init_editable_refuses_a_folder_without_operonx(tmp_path):
    from operonx.cli.init import InitError, init_project

    with pytest.raises(InitError, match="no operonx package"):
        init_project(tmp_path / "proj", template="hello", editable=tmp_path)


# --- uv or pip ---------------------------------------------------------------


@pytest.mark.parametrize("template", sorted(TEMPLATES))
def test_a_pip_project_names_no_uv_command(template):
    files = plan(template, "proj", toolchain="pip")
    for rel in ("AGENTS.md", "README.md"):
        text = files[rel].decode()
        assert not re.search(r"\buv ", text), rel  # no uv command at all
    assert 'pip install -e ".[test]"' in files["README.md"].decode()
    assert ".venv/bin/activate" in files["AGENTS.md"].decode()


def test_a_uv_project_names_uv_commands():
    files = plan("hello", "proj", toolchain="uv")
    assert "uv run pytest" in files["AGENTS.md"].decode()
    assert "uv sync" in files["README.md"].decode()
    assert "{{" not in files["AGENTS.md"].decode() + files["README.md"].decode()


def test_one_pyproject_serves_both():
    try:
        import tomllib
    except ImportError:  # 3.10
        import tomli as tomllib

    a = plan("hello", "My_App", toolchain="uv")["pyproject.toml"]
    b = plan("hello", "My_App", toolchain="pip")["pyproject.toml"]
    assert a == b
    meta = tomllib.loads(a.decode())
    tools = meta["project"]["optional-dependencies"]["test"]  # pip: .[test]
    assert any(r.startswith("pytest") for r in tools)
    assert meta["dependency-groups"]["dev"] == ["my-app[test]"]  # uv sync installs it too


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
    assert "run operonx studio" not in out.out  # no such command: the studio is a desktop app


def test_init_defaults_to_uv_only_where_it_is_installed(tmp_path, monkeypatch, capsys):
    from operonx.cli import init as init_mod

    monkeypatch.setattr(init_mod.shutil, "which", lambda name: None)
    _init(capsys, tmp_path / "p")
    assert "uv run" not in (tmp_path / "p" / "AGENTS.md").read_text()
    monkeypatch.setattr(init_mod.shutil, "which", lambda name: "/usr/bin/uv")
    _init(capsys, tmp_path / "q")
    assert "uv run pytest" in (tmp_path / "q" / "AGENTS.md").read_text()


def test_the_guide_block_follows_the_project(tmp_path):
    root = tmp_path / "p"
    from operonx.cli.init import init_project

    init_project(root, template="hello", toolchain="pip")
    guide.sync(root)  # no uv.lock: pip
    assert "`pip install -U operonx`, then `operonx guide`" in (root / "AGENTS.md").read_text()
    (root / "uv.lock").write_text("")
    guide.sync(root)  # moved to uv
    assert "uv lock --upgrade-package operonx" in (root / "AGENTS.md").read_text()


def test_the_retry_block_is_off_and_parses_once_uncommented():
    from operonx.app.manifest import Manifest, _toml
    from operonx.core.policy import Retry

    toml = plan("hello", "demo")["operonx.toml"].decode()
    assert Manifest.from_dict(_toml.loads(toml)).retry is None
    on = re.sub(r"^# (\[retry\]|max_attempts|initial|max_interval)", r"\1", toml, flags=re.M)
    assert Manifest.from_dict(_toml.loads(on)).retry == Retry(
        max_attempts=3, initial=0.5, max_interval=30
    )


def test_the_models_retry_line_builds_once_uncommented():
    import yaml

    from operonx.core.policy import Retry, resource_retry
    from operonx.providers.llms.config import LLMType, OpenAIConfig

    text = plan("agent", "demo")["resources.yaml"].decode()
    on = re.sub(r"^  # (retry: \{[^}]*\})", r"  \1", text, flags=re.M)
    block = yaml.safe_load(on)["llm:assistant"]
    cfg = OpenAIConfig(
        api_type=LLMType.OPENAI, api_key="k", base_url="http://h", model="m", retry=block["retry"]
    )
    assert resource_retry(cfg, attempts=1, initial=5.0, max_interval=60.0) == Retry(
        max_attempts=3, initial=1, max_interval=60.0
    )


def test_the_durable_block_is_off_and_parses_once_uncommented():
    from operonx.app.manifest import Manifest, _toml

    toml = plan("hello", "demo")["operonx.toml"].decode()
    assert Manifest.from_dict(_toml.loads(toml)).durable is None
    on = re.sub(r"^# (\[durable\]|journal = )", r"\1", toml, flags=re.M)
    assert Manifest.from_dict(_toml.loads(on)).durable.journal == "sqlite:.operonx/journal.db"


def test_init_writes_no_brd_and_has_no_flag_for_one(tmp_path, capsys):
    root = tmp_path / "p"
    assert _init(capsys, root)[0] == 0
    assert not (root / "docs").exists()
    assert "operonx:builder" not in (root / "AGENTS.md").read_text()
    with pytest.raises(SystemExit) as exc:
        main(["init", str(tmp_path / "q"), "--brd"])
    assert exc.value.code == 2
