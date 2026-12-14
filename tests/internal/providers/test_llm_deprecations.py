"""``LLMOp(on_failure=)`` and the llm's ``error`` output are deprecated (``V2_SYSTEM_PLAN.md``
§8.2): kept, since the library, its tests and its judges still use them, and now warned of at
run time. ``failed`` on the error edge does both.

* ``on_failure="error"`` warns when the op is built, at the line that built it.
* A reply that does not parse, reported in ``error`` (no handler wired), warns when it happens.
* With a handler wired, or with the default ``on_failure="raise"``, nothing is warned of.
* A judge's own graph, which still uses ``on_failure="error"``, warns no one.
"""

from __future__ import annotations

import asyncio
import json
import warnings

import pytest

from operonx import END, PARENT, START, ExecOp, graph, op
from operonx.core.registry import ResourceHub
from operonx.providers.ops import LLMOp

pytestmark = pytest.mark.unit


@pytest.fixture
def fake_llm(tmp_path):
    before = ResourceHub._instance
    path = tmp_path / "resources.yaml"
    script = json.dumps(["no tags here, just prose"] * 4)
    path.write_text(f"llm:dep:\n  api_type: fake\n  script: {script}\n", encoding="utf-8")
    ResourceHub.set_instance(ResourceHub.from_yaml(str(path)))
    try:
        yield
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


def _deprecations(record):
    return [w for w in record if issubclass(w.category, DeprecationWarning)]


def test_on_failure_error_warns_at_the_line_that_built_it():
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        LLMOp.of(resource="dep", prompt="p", fields=["a: str"], on_failure="error")
    (w,) = _deprecations(record)
    assert "on_failure='error'" in str(w.message) and "on_error" in str(w.message)
    assert w.filename == __file__


def test_the_default_on_failure_warns_nothing():
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        LLMOp.of(resource="dep", prompt="p", fields=["a: str"])
        LLMOp.of(resource="dep", prompt="p", fields=["a: str"], on_failure="raise")
    assert _deprecations(record) == []


def _parse_failure_graph(with_handler: bool):
    @op
    def told(failed: dict = None) -> dict:
        return {"told": failed["type"]}

    @graph
    def g():
        llm = LLMOp.of(resource="dep", prompt="p", fields=["answer: str"], parser="xml")
        llm["error"] >> PARENT["error"]
        if with_handler:
            h = told()
            llm.on_error(h)
            h["told"] >> PARENT["told"]
        START >> llm >> END

    return g


def test_a_parse_failure_in_the_error_output_warns_when_it_happens(fake_llm):
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        out = asyncio.run(ExecOp(_parse_failure_graph(False)).invoke({}))
    assert out["error"]  # as in 1.57: the fields None, `error` set, the run goes on
    (w,) = [w for w in _deprecations(record) if "does not parse" in str(w.message)]
    assert "invalid" in str(w.message)


def test_a_parse_failure_on_the_error_edge_warns_nothing(fake_llm):
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        out = asyncio.run(ExecOp(_parse_failure_graph(True)).invoke({}))
    assert out["told"] == "invalid"
    assert [w for w in _deprecations(record) if "LLMOp" in str(w.message)] == []


def test_a_judge_s_own_graph_warns_no_one():
    from operonx.app.evals.judges import judge, pairwise

    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        judge("llm:dep", "The reply answers what the user asked.", name="on_topic")
        pairwise("llm:dep", "The better answer.", name="better")
    assert [w for w in _deprecations(record) if "on_failure" in str(w.message)] == []
