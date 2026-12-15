"""The entries of the three real projects, declared with ``@operon``:
``operonx run``, ``--resume``, ``--set``, ``--list`` and ``operonx serve``
treat the tree as a project (``V2_SYSTEM_PLAN.md`` §8, step 3).

The shapes, from the call bot, qc-snatcher and mr-finance: a websocket
service with startup hooks and workers, http services, an asgi service, jobs
with items, a job of steps where one job is a step of several, jobs built in
a loop, an entry under a plain ``if``, a zone, a job with a schedule.
"""

from __future__ import annotations

import io
import json
import os
import sys
import textwrap
import uuid
from contextlib import redirect_stdout

import pytest

from operonx.app import Application
from operonx.app.declare import describe_service

pytestmark = pytest.mark.unit

FLOWS = """
from operonx.app.serve import egress, ingress
from operonx.core import END, START, graph, op

SERIES = ["gold", "oil"]
STARTED = []


@op(bound="sync")
def relay(item=None) -> dict:
    return {"result": item}


@graph
def call_pipeline(call_id: str):
    src = ingress()
    r = relay(item=src["item"])
    out = egress(item=r["result"])
    START >> src >> r >> out >> END


@op(bound="sync")
def summarise(request: dict = None) -> dict:
    return {"summary": {"calls": len((request or {}).get("calls", []))}}


@graph
def call_summary(request: dict = None):
    s = summarise(request=request)
    START >> s >> END


@op(bound="sync")
def times(x: int = 0, k: int = 1) -> dict:
    if x is None or x < 0:
        raise ValueError("no x")
    return {"y": x * k}


@graph
def score(x: int = 0, k: int = 1, id: str = ""):
    t = times(x=x, k=k)
    START >> t >> END


def configure_thread_pool():
    STARTED.append("pool")


def warmup_llm_at_boot():
    STARTED.append("llm")


async def admin(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"admin"})


def call_files():
    yield {"id": "f1", "x": 2}
    yield {"id": "f2", "x": -1}
"""

TREE = """
from operonx.app import JobOp, ServiceOp, asgi, env, http, operon, schedule, websocket
from {flows} import *  # noqa: F403


@operon(description="reports, on a clock")
def reports():
    JobOp("weekly", graph=score, items=[{{"id": "w", "x": 4}}], key="id",
          schedule=schedule(every="1h", port=8411))


@operon("shapes", description="the three projects' entries")
def root():
    ServiceOp("call", websocket("/ws/call", port=8410, workers=env("SHAPES_WORKERS", 2)),
              graph=call_pipeline, trace_id="call_id", max_inflight=4000,
              on_startup=[configure_thread_pool, warmup_llm_at_boot])
    ServiceOp("summary", http("POST", "/api/v1/calls/summary/batch", port=8411),
              graph=call_summary, input="request")
    ServiceOp("double", http("POST", "/double", port=8411), graph=score)
    ServiceOp("admin", asgi("/", port=8412), app=admin, uses=["reports/weekly"])
    preflight = JobOp("preflight", graph=score, items=[{{"id": "p", "x": 1}}], key="id")
    backfill = JobOp("backfill", graph=score, items=call_files, key="id", concurrency=2)
    for s in SERIES:
        JobOp(f"price_{{s}}", graph=score, items=[{{"id": s, "x": 3}}], key="id",
              inputs={{"k": 10}})
    if env("SHAPES_EXTRA", False):
        JobOp("extra", graph=score, items=[{{"id": "e", "x": 9}}], key="id")
    reports()
    JobOp("main", steps=[preflight, backfill])
    JobOp("nightly", steps=[preflight, "reports/weekly"])
"""


@pytest.fixture(params=[False, True], ids=["plain", "with-extra"])
def projects(request, tmp_path, monkeypatch):
    """One folder: ``operonx.toml`` names the ``@operon`` over the flows."""
    if request.param:
        monkeypatch.setenv("SHAPES_EXTRA", "1")
    tag = uuid.uuid4().hex[:8]
    flows, tree = f"shapes_flows_{tag}", f"shapes_tree_{tag}"
    (tmp_path / f"{flows}.py").write_text(textwrap.dedent(FLOWS), encoding="utf-8")
    (tmp_path / f"{tree}.py").write_text(TREE.format(flows=flows), encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        f'[project]\nname = "shapes"\napp = "{tree}:root"\n', encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    yield tmp_path
    for name in (flows, tree):
        sys.modules.pop(name, None)


def _extra():
    return ["extra"] if os.environ.get("SHAPES_EXTRA") else []


def _cli(module, argv):
    out = io.StringIO()
    with redirect_stdout(out):
        code = module.main(argv)
    return code, out.getvalue()


def test_the_tree_holds_the_three_projects_entries(projects):
    app = Application.load(projects / "operonx.toml")
    assert app.manifest.project["description"] == "the three projects' entries"
    # the services, then the clock of the scheduled job, served on its port
    assert [s.name for s in app.services] == ["call", "summary", "double", "admin", "weekly"]
    call = app.service("call")
    assert call.workers == 2 and call.on_startup[0].__name__ == "configure_thread_pool"
    assert app.service("summary").options["input"] == "request"
    assert app.service("admin").options["uses"] == [app.job("weekly")]
    assert app.service("weekly").options["job"] is app.job("weekly")
    for spec in app.services:
        assert describe_service(spec)["name"] == spec.name
    assert sorted(port for _, port in app.manifest.listeners()) == [8410, 8411, 8412]
    assert [j.name for j in app.jobs] == [
        "preflight",
        "backfill",
        "price_gold",
        "price_oil",
        *_extra(),
        "weekly",
        "main",
        "nightly",
    ]
    assert [j.name for j in app.job("nightly").steps] == ["preflight", "weekly"]
    assert app.job("nightly").steps[0] is app.job("main").steps[0] is app.job("preflight")


def test_run_list_and_serve_list_name_every_entry(projects):
    from operonx.cli import run, serve

    manifest = str(projects / "operonx.toml")
    code, out = _cli(run, ["--list", "-f", manifest])
    assert code == 0
    for name in ("preflight", "backfill", "price_oil", "weekly", "main", "nightly", *_extra()):
        assert name in out, name
    code, out = _cli(serve, ["--list", "-f", manifest])
    assert code == 0
    for name in ("call", "summary", "double", "admin"):
        assert name in out, name


def _records(root, name):
    """Each item's key, status and result, from the job's last record."""
    runs = sorted((root / ".operonx" / "jobs" / name).iterdir())
    lines = (runs[-1] / "items.jsonl").read_text(encoding="utf-8").splitlines()
    items = sorted((d["key"], d["status"]) for d in map(json.loads, lines))
    results = runs[-1] / "results.jsonl"
    kept = results.read_text(encoding="utf-8").splitlines() if results.exists() else []
    return items, sorted(json.loads(x)["result"]["y"] for x in kept)


def test_operonx_run_resume_and_set(projects):
    from operonx.cli import run

    manifest = str(projects / "operonx.toml")
    codes = [
        _cli(run, ["price_oil", "-f", manifest])[0],
        _cli(run, ["backfill", "-f", manifest])[0],
        _cli(run, ["backfill", "--resume", "-f", manifest])[0],
        _cli(run, ["preflight", "--set", "k=7", "-f", manifest])[0],
        _cli(run, ["nightly", "-f", manifest])[0],
    ]
    assert codes == [0, 1, 1, 0, 0]
    assert _records(projects, "price_oil") == ([("oil", "ok")], [30])
    assert _records(projects, "preflight") == ([("p", "ok")], [7])
    assert (projects / ".operonx" / "jobs" / "weekly").is_dir()  # nightly ran its step


def test_an_address_runs_the_job_of_its_zone(projects):
    from operonx.cli import run

    code, out = _cli(run, ["shapes/reports/weekly", "-f", str(projects / "operonx.toml")])
    assert code == 0, out
    assert _records(projects, "weekly") == ([("w", "ok")], [4])


def test_operonx_serve_serves_the_tree(projects, monkeypatch):
    from starlette.testclient import TestClient

    from operonx.app.serve import app as serving
    from operonx.cli import serve

    calls = []
    monkeypatch.setattr(
        serving,
        "serve_manifest",
        lambda manifest, only=None, **bind: calls.append((manifest, only)),
    )
    assert _cli(serve, ["-f", str(projects / "operonx.toml"), "--only", "summary"])[0] == 0
    ((manifest, only),) = calls
    assert only == ["summary"]
    assert [s.name for s in manifest.serves] == ["call", "summary", "double", "admin", "weekly"]

    app = Application.load(projects / "operonx.toml")
    with TestClient(app.asgi(port=8411, startup=False)) as client:
        assert client.post("/api/v1/calls/summary/batch", json={"calls": [1, 2]}).status_code == 200
        assert client.post("/double", json={"x": 4}).status_code == 200
    with TestClient(app.asgi(port=8412, startup=False)) as client:
        assert client.get("/").text == "admin"
