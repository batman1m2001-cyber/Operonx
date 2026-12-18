"""`operonx check`: lint, tests, graphs and routes in one verdict.

The route checks are the reason it exists: in the token A/B (COST_PLAN), the
agents' costliest loop was a route another mount answered (`asgi("/tickets")`
answers `/tickets/`, not `/tickets`; a mount at `/` listed first answers
every path) found by serving and curling. `check` resolves every route
through the listener's own router and names what answers it instead.

Each check runs in a subprocess: it imports the project's modules, and two
projects in one process would share `greeting` and `_shared`.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import operonx
from operonx.cli.main import main

pytestmark = pytest.mark.unit


#: A service project: one feature (src/greeting.py), its settings, a page in web/static/.
FILES = {
    "operonx.toml": '[project]\nname = "p"\nsrc = ["src", "."]\napp = "app.main:p"\n',
    "app/__init__.py": "",
    "src/_shared/__init__.py": "",
    "src/_shared/config.py": (
        '"""The folders and the port."""\n\n'
        "from pathlib import Path\n\n"
        "from operonx.app import env\n\n"
        "ROOT = Path(__file__).resolve().parents[2]\n"
        'DATA = ROOT / "data"\n'
        'PORT = env("PORT", 8000)\n'
    ),
    "src/greeting.py": (
        '"""The greeting: its logic and its graph."""\n\n'
        "from operonx import END, START, graph, transform\n\n\n"
        "@transform\n"
        'def greet(id: str, full_name: str = "") -> dict:\n'
        '    name = " ".join(str(full_name or "").split()).title() or "stranger"\n'
        '    return {"id": id, "greeting": f"Hello, {name}!"}\n\n\n'
        "@graph\n"
        'def greet_flow(id, full_name=""):\n'
        "    g = greet(id=id, full_name=full_name)\n"
        "    START >> g >> END\n"
    ),
    "tests/greeting/test_greeting.py": (
        "from greeting import greet\n\n\n"
        "def test_greet_titles_the_name():\n"
        '    out = greet.__wrapped__(id="a", full_name="  grace   hopper ")\n'
        '    assert out == {"id": "a", "greeting": "Hello, Grace Hopper!"}\n'
    ),
    "data/people.jsonl": '{"id": "p1", "full_name": "ada lovelace"}\n',
    "web/static/index.html": "<!doctype html>\n<title>p</title>\n<h1>p</h1>\n",
}


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "p"
    for rel, text in FILES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _main_py(root, [GREET, WEB])
    return root


def _check(root: Path, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "LLM_API_KEY")}
    env["PYTHONPATH"] = str(root / "src")
    return subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "check", *args, "."],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )


#: The entries of the generated project, as lines of its @operon, in the order given.
GREET = 'ServiceOp("greet", http("POST", "/api/greet", port=PORT), graph=greet_flow)'
WEB = (
    'ServiceOp("web", asgi("/", port=PORT), '
    'app=StaticFiles(directory=ROOT / "web" / "static", html=True))'
)


def _main_py(root: Path, entries: list, extra: str = "") -> None:
    """app/main.py as one @operon with *entries* (made in that order), and
    operonx.toml pointed at it."""
    body = "".join(f"    {line}\n" for line in entries)
    (root / "app" / "main.py").write_text(
        '"""The application, rewired for a test."""\n\n'
        "from operonx.app import JobOp, ServiceOp, asgi, http, operon\n"
        "from starlette.staticfiles import StaticFiles\n\n"
        "from _shared.config import DATA, PORT, ROOT\n"
        "from greeting import greet_flow\n"
        f"{extra}\n\n"
        '@operon("p")\n'
        "def p():\n"
        '    JobOp("greet_people", graph=greet_flow, items=DATA / "people.jsonl", key="id")\n'
        f"{body}"
    )
    toml = root / "operonx.toml"
    toml.write_text(
        re.sub(r"^app\s*=.*$", 'app = "app.main:p"', toml.read_text(), count=1, flags=re.M)
    )


def test_a_new_project_checks_clean_and_its_tests_run(tmp_path):
    root = _project(tmp_path)
    got = _check(root)
    assert got.returncode == 0, got.stdout + got.stderr
    out = got.stdout
    assert "ok    lint" in out and "ok    build" in out
    assert "passed" in out.split("tests", 1)[1].splitlines()[0]  # pytest ran
    assert "POST /api/greet        reaches service greet" in out
    assert "GET  /                 200" in out
    assert out.rstrip().endswith("checks passed")


def test_call_calls_a_post_route_filling_what_the_door_says_is_missing(tmp_path):
    root = _project(tmp_path)
    got = _check(root, "--call", "--no-tests")
    assert got.returncode == 0, got.stdout + got.stderr
    assert "POST /api/greet        200 with {'id': 'check'}" in got.stdout


def test_a_mount_at_root_listed_first_hides_every_route_after_it(tmp_path):
    root = _project(tmp_path)
    _main_py(root, [WEB, GREET])
    got = _check(root, "--no-tests")
    assert got.returncode == 1
    line = next(x for x in got.stdout.splitlines() if "POST /api/greet" in x)
    assert line.split()[0] == "FAIL"
    assert "by StaticFiles at /, not service greet" in line
    assert "list it last" in line


def test_a_prefix_mount_is_reached_only_with_a_trailing_slash(tmp_path):
    """The T1 trap: `asgi("/tickets")` around `Route("/")`; `POST /tickets`
    goes to the static files (which answer 405)."""
    root = _project(tmp_path)
    extra = (
        "from starlette.applications import Starlette\n"
        "from starlette.responses import JSONResponse\n"
        "from starlette.routing import Route\n\n\n"
        "async def create(request):\n"
        "    return JSONResponse({}, status_code=201)\n"
    )
    tickets = (
        'ServiceOp("tickets", asgi("/tickets", port=PORT), '
        'app=Starlette(routes=[Route("/", create, methods=["POST"])]))'
    )
    _main_py(root, [GREET, tickets, WEB], extra)
    got = _check(root, "--no-tests")
    assert got.returncode == 1
    line = next(x for x in got.stdout.splitlines() if "POST /tickets/" in x)
    assert "only /tickets/ reaches create; /tickets is answered by StaticFiles at /" in line
    assert "Make the route a Service" in line  # a ServiceOp with http(...)
    # and lint names the hand-written route (C14) on its own line
    assert "[C14]" in got.stdout


def test_a_raw_asgi_app_under_a_prefix_is_reached_where_it_is_mounted(tmp_path):
    """COST_PLAN C41: a raw ASGI callable mounted at `/stream` answers its
    own paths; check probed it as if `/stream` needed a trailing slash."""
    root = _project(tmp_path)
    extra = (
        "async def raw(scope, receive, send):\n"
        "    await send({'type': 'http.response.start', 'status': 200, 'headers': []})\n"
        "    await send({'type': 'http.response.body', 'body': b'ok'})\n"
    )
    _main_py(root, [GREET, 'ServiceOp("raw", asgi("/stream", port=PORT), app=raw)', WEB], extra)
    got = _check(root, "--no-tests")
    assert got.returncode == 0, got.stdout + got.stderr
    assert "/stream" in got.stdout and "FAIL" not in got.stdout


def test_a_get_route_reaches_a_fake_model_not_the_real_one(tmp_path):
    """COST_PLAN C41: check calls every GET; one that reaches a model must
    not call the real one (no key here, an address nothing listens on)."""
    root = tmp_path / "q"
    files = {
        "operonx.toml": (
            '[project]\nname = "q"\nsrc = ["src", "."]\napp = "app.main:q"\n\n'
            '[resources]\noverlay = "resources.yaml"\n'
        ),
        "resources.yaml": (
            "llm:assistant:\n  api_type: openai\n  api_key: ${LLM_API_KEY}\n"
            "  base_url: ${LLM_BASE_URL:https://api.openai.com/v1}\n  model: gpt-4o-mini\n"
        ),
        ".env.example": "LLM_API_KEY=\n# LLM_BASE_URL=https://api.openai.com/v1\n",
        "app/__init__.py": "",
        "app/main.py": (
            '"""A GET route that reaches a model."""\n\n'
            "from operonx.app import ServiceOp, http, operon\n\n"
            "from chat import chat_flow\n\n\n"
            '@operon("q")\n'
            "def q():\n"
            '    ServiceOp("chat", http("GET", "/api/chat"), graph=chat_flow)\n'
        ),
        "src/chat.py": (
            '"""One model call."""\n\n'
            "from operonx import END, START, graph, transform\n"
            "from operonx.providers.ops import LLMOp\n\n\n"
            "@transform\n"
            "def reply(content: str = None) -> dict:\n"
            "    if content is None:\n"
            '        raise RuntimeError("no answer")  # a real call would be a 500\n'
            '    return {"answer": content}\n\n\n'
            "@graph\n"
            'def chat_flow(question="hi"):\n'
            "    llm = LLMOp.of(\n"
            '        resource="assistant",\n'
            '        prompt={"system": "Answer briefly.", "user": "{question}"},\n'
            "        question=question,\n"
            "    )\n"
            '    r = reply(content=llm["content"])\n'
            "    START >> llm >> r >> END\n"
        ),
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    got = subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "check", "--no-tests", "."],
        cwd=root,
        env={
            **{k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "LLM_API_KEY")},
            "PYTHONPATH": str(root / "src"),
            "LLM_BASE_URL": "http://127.0.0.1:9/v1",
        },
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert got.returncode == 0, got.stdout + got.stderr
    assert "GET  /api/chat         200" in got.stdout


def test_an_application_that_does_not_load_fails_the_build_and_skips_routes(tmp_path):
    root = _project(tmp_path)
    (root / "app" / "main.py").write_text('"""Broken."""\n\nimport no_such_module  # noqa: F401\n')
    got = _check(root, "--no-tests")
    assert got.returncode == 1
    assert "FAIL  build                  the application:" in got.stdout
    assert "no_such_module" in got.stdout
    assert "POST /api/greet" not in got.stdout


def test_no_project_is_exit_2(tmp_path):
    got = subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "check", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert got.returncode == 2 and "no operonx.toml" in got.stderr
    assert '`name = "..."`' in got.stderr and "no app" in got.stderr


def test_a_command_line_program_is_checked_without_an_app(tmp_path):
    """Round r2 of the rebuild: ``check`` asked for an operonx.toml, the agent wrote an
    empty ``@operon`` to give it an app, and lint then failed its root file (C16). An
    operonx.toml naming no app is a command-line program: lint and tests, nothing to serve
    (and no web server's package imported)."""
    root = tmp_path / "qc"
    (root / "tests").mkdir(parents=True)
    (root / "operonx.toml").write_text('[project]\nname = "qc"\n')
    (root / "qc.py").write_text(
        "import sys\n\n\ndef main():\n    print('ok')\n    return 0\n\n\n"
        'if __name__ == "__main__":\n    sys.exit(main())\n'
    )
    got = _check(root, "--no-tests")
    assert got.returncode == 0, got.stdout + got.stderr
    assert "ok    lint" in got.stdout
    assert "ok    build                  the program defines no graph" in got.stdout
    assert "--    routes" in got.stdout


PROGRAM_FLOW = '''"""The program's graph: two wiring mistakes of round r4."""
from operonx import END, PARENT, START, Verdict, check, graph, op
from operonx.core.ops import if_


@op
def prepare(text: str) -> dict:
    return {"state": {"text": text}, "long": len(text) > 3}


@check
def gate(state: dict) -> Verdict:
    """Too short ends the call."""
    if not state["text"]:
        return Verdict(False, "empty", result={"exit": "empty"})
    new = {**state, "gated": True}
    return Verdict(True, result=new)


@op
def soften(text: str) -> dict:
    return {"soft": text.lower()}


@op
def soften_failed(failed: dict = None) -> dict:
    return {"err": failed["message"]}


@op
def finish(soft: str = None, err: str = None) -> dict:
    return {"result": {"soft": soft, "err": err}}


@graph
def score(text):
    prep = prepare(text=text)
    ok = gate(state=prep["state"])
    s = soften(text=text)
    PARENT.declare(soften_err=None)
    sfail = soften_failed()
    s.on_error(sfail)
    sfail["err"] >> PARENT["soften_err"]
    route = if_(prep["long"] == True, s).build()  # noqa: E712
    fin = finish(soft=route.join("soft", default=None), err=PARENT["soften_err"])
    START >> prep >> ok >> route >> fin >> END
'''

PROGRAM_MAIN = """import sys
from pathlib import Path

from operonx import END, START, graph, op

from src.flow import score  # noqa: F401


@op
def shout(text: str) -> dict:
    return {"loud": text.upper()}


@graph
def loud(text):
    s = shout(text=text)
    START >> s >> END


def main():
    Path("ran.txt").write_text("main ran")
    return 0


if __name__ == "__main__":
    sys.exit(main())
"""


def _program(tmp_path: Path, flow: str) -> Path:
    root = tmp_path / "qc"
    (root / "src").mkdir(parents=True)
    (root / "operonx.toml").write_text('[project]\nname = "qc"\n')
    (root / "qc.py").write_text(PROGRAM_MAIN)
    (root / "src" / "flow.py").write_text(flow)
    return root


def _line(text: str, start: str) -> int:
    return next(i for i, x in enumerate(text.splitlines(), 1) if x.strip().startswith(start))


def test_a_command_line_programs_graphs_are_built_and_its_wiring_errors_named(tmp_path):
    """Round r4, milestone 3: a 40-block graph's wiring mistakes showed only when the batch
    ran, because check built no graph of a command-line program. Its graphs are those its
    entry file and src/ define (the entry's __main__ never runs), and each wiring error is
    one line, path:line and the fix: a yes result built at run time, and a cell only an
    on_error handler writes read after the handled block."""
    root = _program(tmp_path, PROGRAM_FLOW)
    got = _check(root, "--no-tests")
    out = got.stdout
    assert got.returncode == 1, out + got.stderr
    assert "FAIL  build                  1 of 2 graph(s) build; fix:" in out, out
    gate_at = _line(PROGRAM_FLOW, "return Verdict(True, result=new)")
    fin_at = _line(PROGRAM_FLOW, "fin = finish(")
    assert f"src/flow.py:{gate_at}: graph score: check 'gate' says yes with result=new" in out, out
    assert "Write Verdict(True, result={'new': new}) and read ok['new']" in out
    assert f"src/flow.py:{fin_at}: graph score: op 'fin' reads PARENT['soften_err'], " in out
    assert "Draw sfail >> fin, read sfail['err'] in 'fin'" in out
    assert "--    routes                 no service: a command-line program" in out
    assert not (root / "ran.txt").exists()  # imported, never run
    assert "Traceback" not in out + got.stderr

    fixed = (
        PROGRAM_FLOW.replace("return Verdict(True, result=new)", "return Verdict(True)")
        .replace("    PARENT.declare(soften_err=None)\n", "")
        .replace('    sfail["err"] >> PARENT["soften_err"]\n', "")
        .replace('err=PARENT["soften_err"])', 'err=sfail["err"])')
        .replace(
            "START >> prep >> ok >> route >> fin >> END",
            "START >> prep >> ok >> route >> fin >> END\n    sfail >> fin",
        )
    )
    (root / "src" / "flow.py").write_text(fixed)
    got = _check(root, "--no-tests")
    assert got.returncode == 0, got.stdout + got.stderr
    assert "ok    build                  2 graph(s) build offline" in got.stdout
    assert not (root / "ran.txt").exists()
    lint = subprocess.run(
        [sys.executable, "-m", "operonx.cli.main", "lint", "--build", "."],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "2/2 graph(s) build offline" in lint.stdout, lint.stdout + lint.stderr


def test_a_stale_guide_is_one_line_and_check_writes_nothing(tmp_path):
    root = tmp_path / "p"
    assert main(["init", str(root)]) == 0
    assert "stale" not in _check(root, "--no-tests").stdout
    page = root / ".operonx" / "guide" / "core" / "01-ops.md"
    page.write_text("stale")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    out = _check(root, "--no-tests").stdout
    notes = [line for line in out.splitlines() if "stale" in line]
    assert len(notes) == 1 and "pages changed" in notes[0] and "`operonx guide`" in notes[0]
    assert operonx.__version__ in notes[0]
    after = {
        p: p.read_bytes() for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts
    }
    assert after == {p: b for p, b in before.items() if "__pycache__" not in p.parts}
