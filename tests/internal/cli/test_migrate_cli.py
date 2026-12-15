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
from operonx.app.serve import current_session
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
    return HttpSession, current_session, JsonCodec, Codec, QueueSpec, queue_agreement
'''

APP = """\
from operonx.app import Application, Job

from flows import flow

APP = Application("legacy", jobs=[Job("double", graph=flow)])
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
    assert set(rewrites) == {"exec-op", "door", "category", "connection", "review", "play-codec"}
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
    }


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
    assert "from operonx.app.serve import current_connection" in text
    assert "from operonx.app.serve.asgi import HttpConnection" in text
    assert (
        "return HttpConnection, current_connection, JsonPlayCodec, PlayCodec, ReviewSpec, review_agreement"
        in text
    )
    resources = (project / "resources.yaml").read_text(encoding="utf-8")
    assert "embed:bge:\n  api_type: openai\n  model: bge-m3   # kept" in resources
    assert "auth:databricks:\n  api_type: oauth2\n  token_url:" in resources
    assert "  api_key: auth:databricks\n" in resources
    toml = (project / "operonx.toml").read_text(encoding="utf-8")
    assert '# the people who look at failed runs\n[[review]]\nname = "triage"' in toml
    # what is reported is left as it was
    assert (project / "src/legacy.py").read_text(encoding="utf-8") == LEGACY
    assert (project / "old/operonx.toml").read_text(encoding="utf-8") == OLD_TOML


def _env(root: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPERONX_")}
    env.update(
        PYTHONDONTWRITEBYTECODE="1", FORGE_LOCAL="1", PYTHONPATH=f"{root / 'src'}{os.pathsep}{root}"
    )
    return env


def test_the_rewritten_project_imports_and_lists_its_jobs(project):
    migrate(project, write=True)
    code = "import warnings; warnings.simplefilter('error', DeprecationWarning); import flows, app.main"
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
    assert {c.kind for c in again} >= {"serve-block", "application", "store-no-resource"}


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
