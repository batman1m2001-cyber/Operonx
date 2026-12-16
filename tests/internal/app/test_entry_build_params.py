"""Build parameters reach an entry (``V2_SYSTEM_PLAN.md`` §13.2 B, §2.2): a service binds them
with ``variants=``, a job takes ``ExecOp(graph, params={...})`` as its graph and keeps the
project's trace, retry and journal; a Python ``if`` on one shapes the graph when it is built."""

from __future__ import annotations

import asyncio

import pytest

from operonx import END, PARENT, START, ExecOp, graph
from operonx.app import JobOp, ServiceOp, http
from operonx.app.serve.app import engine_for
from operonx.core import transform
from operonx.core.policy import Retry
from operonx.durable import MemoryJournal

pytestmark = pytest.mark.unit


@transform
def asked(request: dict) -> dict:
    return {"q": request.get("q", "")}


@transform
def stored(q: str) -> dict:
    return {"answer": f"{q} (kept)"}


@transform
def plain(q: str) -> dict:
    return {"answer": q}


@graph
def summary(request: dict, redis: bool = False):
    a = asked(request=request)
    if redis:  # a build parameter: the graph has one shape or the other
        s = stored(q=a["q"])
    else:
        s = plain(q=a["q"])
    s["answer"] >> PARENT["answer"]
    START >> a >> s >> END


def _names(engine) -> set:
    return set(engine.graph._ops)


def test_a_service_binds_a_build_parameter_with_its_one_variant():
    spec = ServiceOp(
        "summary", http("POST", "/summary"), graph=summary, input="request",
        variants={"main": {"redis": True}},
    )  # fmt: skip
    engine = engine_for(spec, "main")
    assert "s" in _names(engine) and engine.inputs_expected == ("request",)
    out = asyncio.run(engine.run({"request": {"q": "hi"}}))
    assert out["answer"] == "hi (kept)"
    off = engine_for(
        ServiceOp("s2", http("POST", "/s2"), graph=summary, input="request",
                  variants={"main": {"redis": False}}), "main",
    )  # fmt: skip
    assert asyncio.run(off.run({"request": {"q": "hi"}}))["answer"] == "hi"


def test_a_job_takes_its_graph_with_build_parameters_and_the_projects_settings(tmp_path):
    job = JobOp(
        "summaries",
        graph=ExecOp(summary, params={"request": None, "redis": True}),
        items=[{"request": {"q": "a"}}, {"request": {"q": "b"}}],
        key=lambda item: item["request"]["q"],
    )
    # what `settle_jobs` gives a job of the project ([retry], [durable])
    job.op_retry = Retry(max_attempts=2)
    job.journal = MemoryJournal()
    engine = job.engine()
    assert engine._retry is job.op_retry and engine._journal is job.journal
    assert engine._params == {"redis": True} and engine.name == "summary"
    run = job.run_sync(record_dir=tmp_path / "rec")
    assert {k: v["answer"] for k, v in run.results.items()} == {"a": "a (kept)", "b": "b (kept)"}


def test_an_execop_keeps_the_settings_it_was_given():
    own = Retry(max_attempts=5)
    job = JobOp("j", graph=ExecOp(summary, params={"request": None}, retry=own), items=[])
    job.op_retry = Retry(max_attempts=2)
    assert job.engine()._retry is own
