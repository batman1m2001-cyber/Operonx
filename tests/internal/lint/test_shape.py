"""C13–C17, C20, the project's shape, and ``operonx lint --baseline``."""

from __future__ import annotations

from pathlib import Path

import pytest

from operonx.cli.main import main
from operonx.lint.rules import lint_path

pytestmark = pytest.mark.unit


def _write(root: Path, files: dict) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


@pytest.fixture
def project(tmp_path) -> Path:
    """A clean two-feature project: report uses billing through its front door."""
    return _write(
        tmp_path / "shop",
        {
            "operonx.toml": '[app]\nentry = "app.main:APP"\n',
            "README.md": "",
            "app/main.py": "from billing.jobs import nightly\nfrom report.routes import api\n",
            "src/_shared/config.py": 'import os\n\nMODEL = os.getenv("MODEL", "m")\n',
            "src/billing/__init__.py": "from billing.ops import charge\n",
            "src/billing/ops.py": "from _shared.config import MODEL\n",
            "src/billing/graph.py": "",
            "src/report/__init__.py": "summary = 1\n",
            "src/report/ops.py": "from billing import charge\nfrom src.billing.graph import bill\n",
            "datasets/cases.jsonl": "{}\n",
            "tests/test_x.py": 'import os\nfrom billing.ops import charge\nos.environ["A"]\n',
            "scripts/seed.py": 'import os\nos.getenv("A")\n',
            "web/index.html": '<script type="module" src="pages/home.js"></script>\n',
            "web/pages/home.js": 'import { post } from "../lib/api.js";\nprefetch(); api.fetch("/x");\n',
            "web/lib/api.js": 'export const post = (p) => fetch(p, { method: "POST" });\n',
        },
    )


def _rules(root: Path) -> list:
    return sorted(
        f.rule for f in lint_path(root) if f.rule in {"C13", "C14", "C15", "C16", "C17", "C20"}
    )


def test_a_clean_project_has_no_shape_findings(project):
    assert _rules(project) == []


def test_each_rule_finds_its_case(project):
    _write(
        project,
        {
            "src/report/ops.py": "from billing.ops import charge\nimport src.billing._rates\n",
            "src/report/routes.py": (
                "import os\n"
                'TOKEN = os.environ["TOKEN"]\n'
                'KEY = os.environ.get("KEY")\n'
                '@app.get("/health")\ndef health(): ...\n'
                'r = Route("/x", endpoint=health)\n'
                'd = {}.get("/not-a-route")\n'
                'client.post("/api/send", json={})\n'
            ),
            "notes.txt": "",
            "logs/run.log": "",
            "web/components/list.js": "export async function list() { return (await fetch('/t')).json(); }\n",
            "web/index.html": "<script>fetch ('/x')</script>\n",
        },
    )
    assert _rules(project) == ["C13", "C13", "C14", "C14", "C15", "C15", "C16", "C16", "C17", "C17"]


def test_c17_reads_web_static_when_the_ui_has_its_own_backend(tmp_path):
    """``web/`` is the whole UI: its Python backend beside ``static/`` is not a
    page, and the pages in ``web/static/`` reach the server through its lib/."""
    root = _write(
        tmp_path / "ui",
        {
            "README.md": "",
            "operonx.toml": "",
            "web/__main__.py": "print('serve')\n",
            "web/server.py": "def fetch(): ...\nfetch()\n",
            "web/static/index.html": '<script type="module" src="pages/x.js"></script>\n',
            "web/static/lib/api.js": "export const get = (p) => fetch(p);\n",
            "web/static/pages/x.js": "await fetch('/calls');\n",
        },
    )
    found = [
        (f.file.relative_to(root).as_posix(), f.message) for f in lint_path(root) if f.rule == "C17"
    ]
    assert found == [
        ("web/static/pages/x.js", "calls fetch(): reach the server through web/static/lib/api.js")
    ]


def test_src_declares_no_service_or_job(project):
    """C20: what a feature exposes is app/<feature>.py; src/ only computes."""
    _write(
        project,
        {
            "src/billing/routes.py": (
                "from operonx.app import ServiceOp, http\n"
                "from operonx.app import JobOp, env\n"
                'S = ServiceOp("bill", http("POST", "/bill"), graph=g)\n'
            ),
            "src/report/__init__.py": (
                "import operonx.app as oa\n"
                "from operonx import agents\n"
                "from operonx.agents import agent_service\n"
                'S = oa.ServiceOp("r", oa.http("GET", "/r"), graph=g)\n'
                "A = agents.agent_service(X)\n"
            ),
        },
    )
    found = sorted((Path(f.file).name, f.line) for f in lint_path(project) if f.rule == "C20")
    assert found == [
        ("__init__.py", 3),  # from operonx.agents import agent_service
        ("__init__.py", 4),  # oa.ServiceOp(
        ("__init__.py", 4),  # oa.http(
        ("__init__.py", 5),  # agents.agent_service(
        ("routes.py", 1),  # ServiceOp, http
        ("routes.py", 2),  # JobOp (env alone would be fine)
    ]


def test_c20_allows_helpers_in_src_and_anything_in_app(project):
    _write(
        project,
        {
            "src/billing/ops.py": (
                "from operonx.app.jobs import last_run\nfrom operonx.app import env\n"
            ),
            "src/billing/models.py": "class JobOp: ...\nJ = JobOp()\n",  # its own, not operonx's
            "app/billing.py": (
                "from operonx.app import JobOp, ServiceOp, http\n"
                'ServiceOp("bill", http("POST", "/bill"), graph=g)\n'
                'JobOp("bill_all", graph=g, items=[])\n'
            ),
        },
    )
    assert _rules(project) == []


def test_an_opt_out_holds_one_line(project):
    _write(project, {"src/report/ops.py": "import billing.ops  # operonx: allow[C13]\n"})
    assert _rules(project) == []


def test_a_web_opt_out_holds_one_line(project):
    _write(project, {"web/pages/home.js": "fetch('/health'); // operonx: allow[C17]\n"})
    assert _rules(project) == []


def test_a_folder_without_operonx_toml_is_not_a_project(project):
    (project / "operonx.toml").unlink()
    (project / "notes.txt").write_text("")
    assert _rules(project) == []


# ── the baseline ─────────────────────────────────────────────────────────


def _lint(root: Path, *args: str) -> int:
    return main(["lint", str(root), "--no-manifest", *args])


def test_one_deep_import_turns_lint_red(project, capsys):
    assert _lint(project) == 0
    _write(project, {"src/report/ops.py": "from billing.ops import charge\n"})
    assert _lint(project) == 1
    assert "[C13] billing.ops reaches inside feature billing" in capsys.readouterr().out


def test_a_baseline_holds_todays_count_and_goes_red_above_it(project, capsys):
    _write(project, {"src/report/ops.py": "from billing.ops import charge\n", "notes.txt": ""})
    before = (project / "operonx.toml").read_text()
    assert _lint(project) == 1
    assert (project / "operonx.toml").read_text() == before  # plain lint never writes

    assert _lint(project, "--baseline") == 0
    toml = (project / "operonx.toml").read_text()
    assert toml.endswith("\n[lint]\nbaseline = {C13 = 1, C16 = 1}\n")
    capsys.readouterr()
    assert _lint(project) == 0
    out = capsys.readouterr().out
    assert "[C13] 1 held by the baseline" in out and "clean (on its baseline)" in out
    assert _lint(project, "--all") == 1

    # one more: red, and only the rule that went up shows its findings
    _write(project, {"src/report/_more.py": "import billing.ops\n"})
    capsys.readouterr()
    assert _lint(project) == 1
    out = capsys.readouterr().out
    assert "[C13] 2 over the baseline of 1" in out and "reaches inside" in out
    assert "notes.txt" not in out  # C16 is still held

    # both fixed: green, and lint says the baseline can drop
    for rel in ("src/report/_more.py", "notes.txt"):
        (project / rel).unlink()
    _write(project, {"src/report/ops.py": "from billing import charge\n"})
    capsys.readouterr()
    assert _lint(project) == 0
    assert "it was 1, run `operonx lint --baseline` to lower it" in capsys.readouterr().out
    assert _lint(project, "--baseline") == 0
    assert (project / "operonx.toml").read_text() == before  # a clean project: no [lint] left


def test_the_baseline_joins_a_lint_table_already_there(project):
    toml = project / "operonx.toml"
    toml.write_text(toml.read_text() + "\n[lint]\n\n[tracing]\nsinks = []\n")
    (project / "notes.txt").write_text("")
    assert _lint(project, "--baseline") == 0
    text = toml.read_text()
    assert text.count("[lint]") == 1 and "[lint]\nbaseline = {C16 = 1}\n" in text
    assert "[tracing]\nsinks = []" in text


def test_root_notes_scripts_and_deploy_files_are_not_c16(project):
    """COST_PLAN C41: SPEC.md, run.sh and a Dockerfile at the root are the
    project's own, not litter."""
    _write(
        project, {"SPEC.md": "", "run.sh": "", "Dockerfile": "", "compose.yaml": "", "Procfile": ""}
    )
    assert _rules(project) == []
    _write(project, {"scratch.py": ""})
    assert _rules(project) == ["C16"]


# -- a command-line program (round r2 of the rebuild) --------------------------------------

CLI = (
    "import argparse\nimport sys\n\n\ndef main(argv=None) -> int:\n"
    "    print('done')\n    return 0\n\n\nif __name__ == \"__main__\":\n    sys.exit(main())\n"
)


def test_a_command_line_programs_root_file_is_allowed_and_may_print(tmp_path):
    """``python qc.py ingest``: the requirements fix the file's name and place. It ends in
    ``if __name__ == "__main__":``, so the root may hold it (C16) and print its result (C8)."""
    root = _write(
        tmp_path / "qc",
        {"operonx.toml": '[project]\nname = "qc"\n', "qc.py": CLI, "helper.py": "X = 1\n"},
    )
    found = {(f.rule, f.file.name) for f in lint_path(root)}
    assert ("C16", "qc.py") not in found and ("C8", "qc.py") not in found
    assert ("C16", "helper.py") in found  # a module with no __main__ is code: src/


def test_a_main_guard_inside_src_is_no_entry_script(tmp_path):
    root = _write(tmp_path / "qc", {"operonx.toml": "", "src/tool.py": CLI})
    assert ("C8", "tool.py") in {(f.rule, f.file.name) for f in lint_path(root)}


def test_c25_a_file_over_250_lines_is_split(tmp_path):
    from operonx.lint.shape import FILE_LINES, lint_shape

    src = tmp_path / "src"
    src.mkdir()
    long = src / "scoring.py"
    long.write_text("x = 1\n" * (FILE_LINES + 5), encoding="utf-8")
    short = src / "ingest.py"
    short.write_text("x = 1\n" * 40, encoding="utf-8")
    found = [f for f in lint_shape(tmp_path, [long, short]) if f.rule == "C25"]
    assert [f.file.name for f in found] == ["scoring.py"]
    assert "split it" in found[0].message and "src/<feature>/" in found[0].message
    assert found[0].severity == "warning"  # advice: a project that has long files still passes
