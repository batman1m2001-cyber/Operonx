"""The entries of the three real projects, declared with ``@operon`` and with
``Application``: ``operonx run``, ``--resume``, ``--set``, ``--list`` and
``operonx serve`` treat the two the same (``V2_SYSTEM_PLAN.md`` §8, step 3).

The shapes, from the call bot, qc-snatcher and mr-finance: a websocket
service with startup hooks and workers, http services, an asgi service, jobs
with items, a job of steps where one job is a step of several, jobs built in
a loop, an entry under a plain ``if``, a zone, a job with a schedule.
"""

from __future__ import annotations

import io
import json
import sys
import textwrap
import uuid
from contextlib import redirect_stdout
from dataclasses import replace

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

PLAIN = """
from operonx.app import Application, Job, Service, asgi, env, http, schedule, websocket
from {flows} import *  # noqa: F403

preflight = Job("preflight", graph=score, items=[{{"id": "p", "x": 1}}], key="id")
backfill = Job("backfill", graph=score, items=call_files, key="id", concurrency=2)
prices = [
    Job(f"price_{{s}}", graph=score, items=[{{"id": s, "x": 3}}], key="id", inputs={{"k": 10}})
    for s in SERIES
]
extra = (
    [Job("extra", graph=score, items=[{{"id": "e", "x": 9}}], key="id")]
    if env("SHAPES_EXTRA", False)
    else []
)
weekly = Job("weekly", graph=score, items=[{{"id": "w", "x": 4}}], key="id",
             schedule=schedule(every="1h", port=8411))

APP = Application(
    "shapes",
    services=[
        Service("call", websocket("/ws/call", port=8410, workers=env("SHAPES_WORKERS", 2)),
                graph=call_pipeline, trace_id="call_id", max_inflight=4000,
                on_startup=[configure_thread_pool, warmup_llm_at_boot]),
        Service("summary", http("POST", "/api/v1/calls/summary/batch", port=8411),
                graph=call_summary, input="request"),
        Service("double", http("POST", "/double", port=8411), graph=score),
        Service("admin", asgi("/", port=8412), app=admin, uses=[weekly]),
    ],
    jobs=[preflight, backfill, *prices, *extra, weekly,
          Job("main", steps=[preflight, backfill]),
          Job("nightly", steps=[preflight, weekly])],
    description="the three projects' entries",
)
"""


@pytest.fixture(params=[False, True], ids=["plain", "with-extra"])
def projects(request, tmp_path, monkeypatch):
    """One folder, two manifests: ``operonx.toml`` names the ``@operon``,
    ``plain.toml`` the ``Application``; both import the same flows."""
    if request.param:
        monkeypatch.setenv("SHAPES_EXTRA", "1")
    tag = uuid.uuid4().hex[:8]
    flows, tree, plain = f"shapes_flows_{tag}", f"shapes_tree_{tag}", f"shapes_app_{tag}"
    (tmp_path / f"{flows}.py").write_text(textwrap.dedent(FLOWS), encoding="utf-8")
    (tmp_path / f"{tree}.py").write_text(TREE.format(flows=flows), encoding="utf-8")
    (tmp_path / f"{plain}.py").write_text(PLAIN.format(flows=flows), encoding="utf-8")
    for file, entry in (("operonx.toml", f"{tree}:root"), ("plain.toml", f"{plain}:APP")):
        (tmp_path / file).write_text(
            f'[project]\nname = "shapes"\napp = "{entry}"\n', encoding="utf-8"
        )
    monkeypatch.chdir(tmp_path)
    yield tmp_path
    for name in (flows, tree, plain):
        sys.modules.pop(name, None)


def _both(root):
    return Application.load(root / "operonx.toml"), Application.load(root / "plain.toml")


def _cli(module, argv):
    out = io.StringIO()
    with redirect_stdout(out):
        code = module.main(argv)
    return code, out.getvalue()


def test_the_two_declarations_describe_the_same_application(projects):
    tree, plain = _both(projects)
    assert tree.describe() == plain.describe()
    assert [s.name for s in tree.services] == [s.name for s in plain.services]
    # every service but a job's clock is the same record, objects and all
    for a, b in zip(tree.services, plain.services):
        if a.options.get("job") is None:  # `uses` holds each declaration's own job
            assert replace(a, options={**a.options, "uses": None}) == replace(
                b, options={**b.options, "uses": None}
            ), a.name
        assert describe_service(a) == describe_service(b)
    assert tree.manifest.listeners().keys() == plain.manifest.listeners().keys()
    assert [j.name for j in tree.jobs] == [j.name for j in plain.jobs]
    assert [j.name for j in tree.job("nightly").steps] == ["preflight", "weekly"]
    assert tree.job("nightly").steps[0] is tree.job("main").steps[0]


def test_run_list_and_serve_list_print_the_same(projects):
    from operonx.cli import run, serve

    for module, argv in ((run, ["--list"]), (serve, ["--list"])):
        got_tree = _cli(module, [*argv, "-f", str(projects / "operonx.toml")])
        got_plain = _cli(module, [*argv, "-f", str(projects / "plain.toml")])
        assert got_tree == got_plain
        assert got_tree[0] == 0


def _records(root, name):
    """Each item's key, status and result, from the job's last record."""
    runs = sorted((root / ".operonx" / "jobs" / name).iterdir())
    lines = (runs[-1] / "items.jsonl").read_text(encoding="utf-8").splitlines()
    items = sorted((d["key"], d["status"]) for d in map(json.loads, lines))
    results = runs[-1] / "results.jsonl"
    kept = results.read_text(encoding="utf-8").splitlines() if results.exists() else []
    return items, sorted(json.loads(x)["result"]["y"] for x in kept)


def test_operonx_run_resume_and_set_run_the_same(projects):
    from operonx.cli import run

    seen = {}
    for label, toml in (("tree", "operonx.toml"), ("plain", "plain.toml")):
        manifest = str(projects / toml)
        codes = [
            _cli(run, ["price_oil", "-f", manifest])[0],
            _cli(run, ["backfill", "-f", manifest])[0],
            _cli(run, ["backfill", "--resume", "-f", manifest])[0],
            _cli(run, ["preflight", "--set", "k=7", "-f", manifest])[0],
            _cli(run, ["nightly", "-f", manifest])[0],
        ]
        got = {n: _records(projects, n) for n in ("price_oil", "backfill", "preflight", "weekly")}
        seen[label] = (codes, got)
        # the second declaration records beside the first: start it clean
        import shutil

        shutil.rmtree(projects / ".operonx", ignore_errors=True)
    assert seen["tree"] == seen["plain"]
    codes, got = seen["tree"]
    assert codes == [0, 1, 1, 0, 0]
    assert got["price_oil"] == ([("oil", "ok")], [30])
    assert got["preflight"] == ([("p", "ok")], [7])


def test_an_address_runs_the_job_of_its_zone(projects):
    from operonx.cli import run

    code, out = _cli(run, ["shapes/reports/weekly", "-f", str(projects / "operonx.toml")])
    assert code == 0, out
    assert _records(projects, "weekly") == ([("w", "ok")], [4])


def test_operonx_serve_serves_the_same(projects, monkeypatch):
    from starlette.testclient import TestClient

    from operonx.app.serve import app as serving
    from operonx.cli import serve

    calls = []
    monkeypatch.setattr(
        serving,
        "serve_manifest",
        lambda manifest, only=None, **bind: calls.append((manifest, only)),
    )
    for toml in ("operonx.toml", "plain.toml"):
        assert _cli(serve, ["-f", str(projects / toml), "--only", "summary"])[0] == 0
    (tree_m, tree_only), (plain_m, plain_only) = calls
    assert tree_only == plain_only == ["summary"]
    assert [s.name for s in tree_m.serves] == [s.name for s in plain_m.serves]
    assert tree_m.on_startup == plain_m.on_startup
    # the project the same but for the entry point each file names
    assert {**tree_m.project, "app": None} == {**plain_m.project, "app": None}

    answers = []
    for app in _both(projects):
        with TestClient(app.asgi(port=8411, startup=False)) as client:
            answers.append(
                (
                    client.post("/api/v1/calls/summary/batch", json={"calls": [1, 2]}).json(),
                    client.post("/double", json={"x": 4}).json(),
                )
            )
        with TestClient(app.asgi(port=8412, startup=False)) as client:
            answers.append(client.get("/").text)
    assert answers[:2] == answers[2:]
    assert answers[1] == "admin"
