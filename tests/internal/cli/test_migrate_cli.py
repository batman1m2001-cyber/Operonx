"""``operonx migrate``: a 1.57 project's mechanical renames, made with ``--write``,
and everything else reported with file:line (``V2_BLOCKS_PLAN.md`` §4)."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from operonx.cli import main as cli
from operonx.cli.migrate import migrate

pytestmark = pytest.mark.unit

BIN = Path(sys.executable).parent

TOML = """\
[project]
name = "legacy"
src  = ["src", "."]
app  = "app.main:APP"

# the people who look at failed runs
[[queue]]
name = "triage"
reviewers = 2
"""

OLD_TOML = """\
[project]
name = "old"

[[serve]]
graph = "flows:flow"
"""

RESOURCES = """\
# what the project reaches
embedding:bge:
  api_type: openai
  model: bge-m3   # kept

oauth2:databricks:
  token_url: https://example.invalid/token

llm:main:
  api_type: openai
  model: gpt
  api_key: oauth2:databricks
"""

FLOWS = '''\
"""Flows in the 1.57 style."""

from operonx.app.evals.queues import QueueSpec, queue_agreement
from operonx.app.play import Codec, JsonCodec
from operonx.app.serve import serve_session
from operonx.app.serve.asgi import HttpSession
from operonx.core import END, START, Operon, graph, op  # the engine

EMBED = "embedding:bge"


@op(transient=True, door="ingress")
def receive(item: str = "") -> dict:
    return {"item": item}


@op(door="egress")
def send(item: str = "") -> dict:
    return {"sent": item}


@op(bound="sync")
def double(x: int = 0) -> dict:
    return {"y": x * 2}


@graph
def flow(x: int = 0):
    d = double(x=x)
    START >> d >> END


def run_it():
    return Operon(flow, name="run")  # keep this comment


def embedder():
    from operonx.providers.ops import EmbeddingOp

    return EmbeddingOp(resource='embedding:bge')


def names():
    return HttpSession, serve_session, JsonCodec, Codec, QueueSpec, queue_agreement
'''

APP = """\
from operonx.app import Application, Job

from flows import flow

APP = Application("legacy", jobs=[Job("double", graph=flow)])
"""

API = """\
from operonx.app.declare import Service, http
from operonx.app.jobs import Job

from flows import flow


def entries():
    return Service("api", http("POST", "/api", port=9102), graph=flow), Job("nightly", graph=flow)
"""

HOOKS = """\
from operonx.app import Service, websocket
from operonx.app.jobs import Job, JobRun

from flows import flow


def open_call(session): ...


CALL = Service(
    "call",
    websocket("/ws", port=9101),
    graph=flow,
    max_inflight=4,
    on_session=open_call,
    on_close=print,
)


def is_job(x):
    return isinstance(x, (Job, JobRun))
"""

#: The change ``application`` asks for, made by hand: the project is an @operon.
MAIN_V2 = """\
from operonx.app import JobOp, operon

from flows import flow


@operon("legacy")
def legacy():
    JobOp("double", graph=flow)
"""

LEGACY = '''\
"""Reported only: the code a person changes by hand (never imported here)."""

from operonx import END, START, LLMOp, Store, graph, op

ledger = Store("ledger", "what we own")


@ledger.reads
def balance(): ...


@op(writes="ledger")
def keep(x: int = 0) -> dict: ...


@op(door="egress", writes="calls")
def record(x: int = 0) -> dict: ...


@graph
def ask(q: str = ""):
    llm = LLMOp(resource="llm:main", on_failure="continue")
    out = keep(x=llm["error"])
    START >> llm >> out >> END
'''


@pytest.fixture
def project(tmp_path):
    files = {
        "operonx.toml": TOML,
        "resources.yaml": RESOURCES,
        "src/flows.py": FLOWS,
        "src/legacy.py": LEGACY,
        "src/api.py": API,
        "src/doors.py": HOOKS,
        "app/__init__.py": "",
        "app/main.py": APP,
        "old/operonx.toml": OLD_TOML,
    }
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        # the project's own line endings survive: one file is CRLF
        data = text.replace("\n", "\r\n") if rel == "src/flows.py" else text
        path.write_bytes(data.encode("utf-8"))
    return tmp_path


def _hashes(root: Path) -> dict:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _kinds(changes, rewrite):
    out: dict = {}
    for c in changes:
        if c.rewrite == rewrite:
            out[c.kind] = out.get(c.kind, 0) + 1
    return out


def test_the_report_lists_every_rewrite_and_every_change_by_hand_and_writes_nothing(project):
    before = _hashes(project)
    changes = migrate(project)
    assert _hashes(project) == before
    rewrites = _kinds(changes, True)
    assert set(rewrites) == {
        "exec-op", "door", "category", "connection", "review", "play-codec", "entry",
    }  # fmt: skip
    assert rewrites["door"] == 2
    by_hand = {(c.kind, c.file.name, c.line) for c in changes if not c.rewrite}
    assert by_hand >= {
        ("serve-block", "operonx.toml", 4),
        ("application", "main.py", 5),
        ("llm-on-failure", "legacy.py", 22),
        ("llm-error-output", "legacy.py", 23),
        ("store-no-resource", "legacy.py", 5),
        ("op-reads-writes", "legacy.py", 12),
        ("op-reads-writes", "legacy.py", 16),
        ("door", "legacy.py", 16),
        ("service-hook", "doors.py", 15),
        ("service-hook", "doors.py", 16),
        ("entry", "doors.py", 21),
    }
    # the 1.57 entries, with file and line: a rename where it is one
    entry = {(c.file.name, c.line) for c in changes if c.kind == "entry" and c.rewrite}
    assert entry >= {("main.py", 1), ("main.py", 5), ("api.py", 1), ("api.py", 2), ("api.py", 8)}
    assert not {f for f, _ in entry} & {"doors.py"}


def test_write_makes_the_renames_keeps_comments_and_line_endings(project):
    migrate(project, write=True)
    flows = (project / "src/flows.py").read_bytes()
    assert b"\r\n" in flows and b"\n" not in flows.replace(b"\r\n", b"")
    text = flows.decode("utf-8").replace("\r\n", "\n")
    assert (
        "from operonx.core import END, START, ExecOp, graph, op, trigger, reply  # the engine"
        in text
    )
    assert "@trigger(transient=True)\ndef receive" in text
    assert "@reply\ndef send" in text
    assert '@op(bound="sync")' in text
    assert 'return ExecOp(flow, name="run")  # keep this comment' in text
    assert 'EMBED = "embed:bge"' in text and "EmbeddingOp(resource='embed:bge')" in text
    assert "from operonx.app.evals.reviews import ReviewSpec, review_agreement" in text
    assert "from operonx.app.play import PlayCodec, JsonPlayCodec" in text
    assert "from operonx.app.serve import serve_connection" in text
    assert "from operonx.app.serve.asgi import HttpConnection" in text
    assert (
        "return HttpConnection, serve_connection, JsonPlayCodec, PlayCodec, ReviewSpec, review_agreement"
        in text
    )
    resources = (project / "resources.yaml").read_text(encoding="utf-8")
    assert "embed:bge:\n  api_type: openai\n  model: bge-m3   # kept" in resources
    assert "auth:databricks:\n  api_type: oauth2\n  token_url:" in resources
    assert "  api_key: auth:databricks\n" in resources
    main = (project / "app/main.py").read_text(encoding="utf-8")
    assert "from operonx.app import Application, JobOp\n" in main
    assert 'APP = Application("legacy", jobs=[JobOp("double", graph=flow)])' in main
    api = (project / "src/api.py").read_text(encoding="utf-8")
    assert "from operonx.app.declare import http\nfrom operonx.app import ServiceOp\n" in api
    assert "from operonx.app import JobOp\n" in api
    assert 'return ServiceOp("api", http(' in api and 'JobOp("nightly", graph=flow)' in api
    toml = (project / "operonx.toml").read_text(encoding="utf-8")
    assert '# the people who look at failed runs\n[[review]]\nname = "triage"' in toml
    # what is reported is left as it was
    assert (project / "src/legacy.py").read_text(encoding="utf-8") == LEGACY
    assert (project / "old/operonx.toml").read_text(encoding="utf-8") == OLD_TOML
    # a Service with a hook, and Job used as a class: changed by hand first
    assert (project / "src/doors.py").read_text(encoding="utf-8") == HOOKS


def _env(root: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPERONX_")}
    env.update(
        PYTHONDONTWRITEBYTECODE="1", FORGE_LOCAL="1", PYTHONPATH=f"{root / 'src'}{os.pathsep}{root}"
    )
    return env


def test_the_rewritten_project_imports_and_lists_its_jobs(project):
    migrate(project, write=True)
    # the change by hand it reports: the project is an @operon
    (project / "app/main.py").write_text(MAIN_V2, encoding="utf-8")
    toml = project / "operonx.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("main:APP", "main:legacy"), "utf-8")
    code = (
        "import warnings; warnings.simplefilter('error', DeprecationWarning); import flows, api; "
        "from operonx.app import JobOp, ServeSpec; s, j = api.entries(); "
        "assert isinstance(s, ServeSpec) and type(j) is JobOp"
    )
    got = subprocess.run(
        [sys.executable, "-c", code],
        cwd=project,
        env=_env(project),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert got.returncode == 0, got.stderr[-3000:]
    got = subprocess.run(
        [str(BIN / "operonx"), "run", "--list"],
        cwd=project,
        env=_env(project),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert got.returncode == 0, got.stdout[-2000:] + got.stderr[-3000:]
    assert "double" in got.stdout


def test_running_it_twice_changes_nothing_the_second_time(project):
    migrate(project, write=True)
    after = _hashes(project)
    again = migrate(project, write=True)
    assert _hashes(project) == after
    assert [c for c in again if c.rewrite] == []
    assert {c.kind for c in again} >= {
        "serve-block", "application", "store-no-resource", "service-hook", "entry",
    }  # fmt: skip


def test_the_cli_reports_counts_by_kind_and_is_delegated(project, capsys):
    assert cli.main(["migrate", str(project)]) == 0
    out = capsys.readouterr().out
    assert "src/flows.py:" in out and "rewrite [exec-op]" in out
    assert "by hand [serve-block]" in out
    assert "by kind: " in out and "door 3" in out
    assert cli.main(["migrate", str(project / "missing")]) == 2


def test_a_project_with_nothing_old_says_so(tmp_path, capsys):
    (tmp_path / "flows.py").write_text(
        textwrap.dedent("""
        from operonx.core import END, START, ExecOp, graph, trigger
    """),
        encoding="utf-8",
    )
    assert cli.main(["migrate", str(tmp_path)]) == 0
    assert "nothing to change" in capsys.readouterr().out


def test_an_entry_is_renamed_only_where_every_use_is_a_call(tmp_path):
    files = {
        "a.py": "from operonx.app import Service as S, http\nX = S('x', http('POST', '/x'), graph='m:g')\n",
        "b.py": "from operonx import app\nX = app.Service('x', app.http('POST', '/x'), graph='m:g')\n"
        "Y = app.Job('y', graph='m:g')\n",
        "c.py": "from operonx.app import Job, JobOp\n\n\nclass Mine(Job):\n    pass\n\n\nZ = Job('z', graph='m:g')\n",
        "d.py": "from operonx.app import Job, JobOp\nZ = [Job('z', graph='m:g'), JobOp('w', graph='m:g')]\n",
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    changes = migrate(tmp_path, write=True, lint=False)
    read = {n: (tmp_path / n).read_text(encoding="utf-8") for n in files}
    assert read["a.py"].startswith("from operonx.app import ServiceOp as S, http\nX = S(")
    assert "app.ServiceOp('x'" in read["b.py"] and "app.JobOp('y'" in read["b.py"]
    assert read["c.py"] == files["c.py"]  # a base class: by hand, the file left as it is
    assert ("c.py", 4) in {(c.file.name, c.line) for c in changes if not c.rewrite}
    assert read["d.py"].startswith("from operonx.app import JobOp\nZ = [JobOp('z'")


def test_a_category_prefix_literal_gets_the_new_category(tmp_path):
    text = (
        "def stores(keys):\n"
        "    a = [k for k in keys if k.startswith('vector_store:')]\n"
        "    b = 'decision: the day the ruling was given'\n"
        "    return a, b, 'embedding'\n"
    )
    (tmp_path / "keys.py").write_text(text, encoding="utf-8")
    changes = migrate(tmp_path, write=True, lint=False)
    out = (tmp_path / "keys.py").read_text(encoding="utf-8")
    assert out == text.replace("'vector_store:'", "'vector:'")  # prose and a bare word are left
    assert [c.line for c in changes if c.kind == "category"] == [2]


def test_a_renamed_entry_keeps_its_arguments_aligned_on_the_parenthesis(tmp_path):
    text = (
        "from operonx.app import Job, Service, http\n"
        "main = Job('main', steps=[a, b],\n"
        "           description='one '\n"
        "                       'two')\n"
        "web = Service('w', http('GET', '/'), graph='m:g',\n"
        "              description='''a\n"
        "              b''')\n"
        "job = Job(\n"
        "    'x', graph='m:g')\n"
    )
    (tmp_path / "app.py").write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    migrate(tmp_path, write=True, lint=False)
    out = (tmp_path / "app.py").read_bytes().decode("utf-8")
    assert out == (
        "from operonx.app import JobOp, ServiceOp, http\n"
        "main = JobOp('main', steps=[a, b],\n"
        "             description='one '\n"
        "                         'two')\n"
        "web = ServiceOp('w', http('GET', '/'), graph='m:g',\n"
        "                description='''a\n"
        "              b''')\n"  # inside a string: left as it is
        "job = JobOp(\n"
        "    'x', graph='m:g')\n"  # not aligned on the parenthesis: left
    ).replace("\n", "\r\n")


def test_an_fstring_that_builds_a_resource_key_gets_the_new_category(tmp_path):
    text = (
        "def stores(hub, name, pos):\n"
        '    a = hub.get(f"embedding:{name}")\n'
        "    b = hub.get_config(f'vector_store:{pos}')\n"
        '    c = f"decision:{name}-x"\n'
        '    msg = f"no `vector_store:{pos}` here"\n'
        '    d = f"unknown:{name}"\n'
        "    return a, b, c, msg, d\n"
    )
    (tmp_path / "keys.py").write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    changes = migrate(tmp_path, write=True, lint=False)
    out = (tmp_path / "keys.py").read_bytes().decode("utf-8")
    assert out == (
        text.replace('f"embedding:{', 'f"embed:{')
        .replace("f'vector_store:{", "f'vector:{")
        .replace('f"decision:{', 'f"decide:{')
        .replace("\n", "\r\n")
    )  # a message that names a category mid-string is left; the line endings kept
    assert sorted(c.line for c in changes if c.kind == "category" and c.rewrite) == [2, 3, 4]


BOOT = """\
from operonx.core.manifest import Manifest
from operonx.core.serve import serve_session
from operonx.core.serve.protocol import RunRequest
from operonx.providers.registry import embedding_plugin
from operonx.app import ServiceOp, schedule
from operonx.telemetry.consumers.langfuse import LangfuseConsumerConfig

SWEEP = ServiceOp("sweep", schedule(every="1h"), graph="m:g")
CFG = LangfuseConsumerConfig(client_resource="langfuse:x", parent_strategy="root_only")


def token(hub):
    return hub.keycloak("myapp"), hub.oauth2("db"), hub.get("llm:x")._keycloak_provider


USED = (Manifest, serve_session, RunRequest, embedding_plugin)
"""

DEPLOY_RESOURCES = """\
embedding:openai:
  api_type: openai
  base_url: https://api.openai.com/v1/embeddings
trace_langfuse:main:
  client_resource: langfuse:x
  parent_strategy: root_only
"""


def test_the_removed_1x_leftovers_are_rewritten_or_listed(tmp_path):
    files = {
        "boot.py": BOOT,
        "resources.yaml": DEPLOY_RESOURCES,
        "Dockerfile": 'FROM python:3.12\nCMD ["operonx-serve", "--port", "8080"]\n',
        "scripts/start.sh": "#!/bin/sh\n/app/.venv/bin/operonx-run nightly\noperonx-play\n",
        "docker-compose.yml": "services:\n  api:\n    command:\n      - operonx-serve\n",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    changes = migrate(tmp_path, write=True, lint=False)
    found = {(c.kind, c.file.name, c.line, c.rewrite) for c in changes}
    assert found >= {
        ("moved-module", "boot.py", 1, True),
        ("moved-module", "boot.py", 2, True),
        ("moved-module", "boot.py", 3, True),
        ("connection", "boot.py", 2, True),
        ("provider-plugin", "boot.py", 4, False),
        ("service-schedule", "boot.py", 8, False),
        ("langfuse-parent-strategy", "boot.py", 9, False),
        ("auth-accessor", "boot.py", 13, False),
        ("category", "resources.yaml", 1, True),
        ("embed-endpoint", "resources.yaml", 3, False),
        ("langfuse-parent-strategy", "resources.yaml", 6, False),
        ("script", "Dockerfile", 2, True),
        ("script", "start.sh", 2, True),
        ("script", "start.sh", 3, True),
        ("script", "docker-compose.yml", 4, False),
    }
    assert len([c for c in changes if c.kind == "auth-accessor"]) == 3
    boot = (tmp_path / "boot.py").read_text(encoding="utf-8")
    assert boot.startswith(
        "from operonx.app.manifest import Manifest\n"
        "from operonx.app.serve import serve_connection\n"
        "from operonx.app.serve.protocol import RunRequest\n"
    )
    assert "USED = (Manifest, serve_connection, RunRequest, embedding_plugin)" in boot
    docker = (tmp_path / "Dockerfile").read_text(encoding="utf-8")
    assert 'CMD ["operonx", "serve", "--port", "8080"]' in docker
    start = (tmp_path / "scripts/start.sh").read_text(encoding="utf-8")
    assert start == "#!/bin/sh\n/app/.venv/bin/operonx run nightly\noperonx play\n"
    assert (tmp_path / "docker-compose.yml").read_text(encoding="utf-8") == files[
        "docker-compose.yml"
    ]  # a list item is two items: by hand
    resources = (tmp_path / "resources.yaml").read_text(encoding="utf-8")
    assert resources.startswith("embed:openai:\n") and "parent_strategy" in resources
    again = migrate(tmp_path, write=True, lint=False)
    assert [c for c in again if c.rewrite] == []


OPS_STORE = """\
from operonx import Store

LEDGER = Store("ledger", "What we own.", resource="store:main")
OLD = Store("old", "Not moved yet.")


@LEDGER.reads
def transactions(db, owner=None, month=None): ...


@OLD.reads
def balance(account, day=None): ...


def _db():
    import sqlite3

    return sqlite3.connect("data/state.db")
"""

OPS_CALLER = """\
from ledger import store
from ledger.store import balance, transactions


def report(args, x):
    a = transactions("bruce", month="2026-01")
    b = store.transactions("bruce", "2026-01")
    c = balance("cash")
    d = transactions(*args)
    e = transactions((x), "2026-02")
    f = transactions(owner="bruce")
    return a, b, c, d, e, f
"""


def test_a_positional_call_of_an_operation_is_rewritten_and_a_connection_is_listed(tmp_path):
    files = {"src/ledger/__init__.py": "", "src/ledger/store.py": OPS_STORE,
             "src/ledger/report.py": OPS_CALLER}  # fmt: skip
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    changes = migrate(tmp_path, write=True, lint=False)
    found = sorted((c.kind, c.file.name, c.line, c.rewrite) for c in changes
                   if c.kind in ("operation-keywords", "store-connection"))  # fmt: skip
    assert found == [
        ("operation-keywords", "report.py", 6, True),
        ("operation-keywords", "report.py", 7, True),
        ("operation-keywords", "report.py", 8, True),
        ("store-connection", "store.py", 18, False),
    ]
    report = (tmp_path / "src/ledger/report.py").read_text(encoding="utf-8")
    assert 'a = transactions(owner="bruce", month="2026-01")' in report  # the handle is not one
    assert 'b = store.transactions(owner="bruce", month="2026-01")' in report
    assert 'c = balance(account="cash")' in report  # no resource: every parameter is its own
    assert "d = transactions(*args)" in report and 'e = transactions((x), "2026-02")' in report
    again = migrate(tmp_path, write=True, lint=False)
    assert [c for c in again if c.rewrite] == []


def test_the_names_a_board_and_the_run_context_replaced_are_reported(tmp_path):
    (tmp_path / "flow.py").write_text(
        "from operonx import SCRATCH, Session, op\n"
        "from operonx.app.serve import current_connection\n"
        "from operonx.agents import Session as Chat\n"
        "out = engine.run({}, scratch={})\n"
        "@CALL.writes\n"
        "def f(call): ...\n"
        "@op(session=CALL)\n"
        "def g(call): ...\n"
        "t = TTSOp(inputs={'session': CALL})\n"
        "r = Runner.run(agent, session=session)\n",
        encoding="utf-8",
    )
    found = [
        (c.line, c.message.split(" is gone")[0])
        for c in migrate(tmp_path, lint=False)
        if c.kind == "gone"
    ]
    assert sorted(found) == [
        (1, "SCRATCH"),
        (1, "Session"),
        (2, "current_connection"),
        (4, "scratch="),
        (5, "@CALL.writes"),
        (7, "session=CALL"),
        (9, '"session": CALL'),
    ]
