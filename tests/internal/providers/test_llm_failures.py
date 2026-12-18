"""An llm's failures are failures of the op (operonx 2; ``V2_SYSTEM_PLAN.md`` §8.2).

``LLMOp(on_failure=)`` and the llm's ``error`` output are gone. A reply that does not parse
fails the op (``invalid``): a handler wired with ``op.on_error(handler)`` takes it; with none,
the run's ``errors=`` setting does, as for any op.

* ``on_failure=`` is refused when the op is built, with what to write instead.
* A reply that does not parse, with no handler, is an unhandled failure in ``"$errors"``.
* With a handler wired, the handler gets ``invalid``; nothing is warned of.
* A judge's own graph warns no one.
"""

from __future__ import annotations

import asyncio
import json
import warnings

import pytest

from operonx import END, PARENT, START, ExecOp, graph, op
from operonx.core.registry import ResourceHub
from operonx.core.workflow_trace import unhandled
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


@pytest.mark.parametrize("build", [LLMOp.of, LLMOp])
def test_on_failure_is_refused_with_what_to_write_instead(build):
    with pytest.raises(TypeError, match="removed in operonx 2") as caught:
        build(resource="dep", fields=["a: str"], on_failure="error")
    assert "on_error" in str(caught.value)


def test_a_structured_llm_has_no_error_output():
    llm = LLMOp(name="x", resource="dep", fields=["a: str"])
    assert "a" in llm.outputs and "error" not in llm.outputs


def _parse_failure_graph(with_handler: bool):
    @op
    def told(failed: dict = None) -> dict:
        return {"told": failed["type"]}

    @graph
    def g():
        llm = LLMOp.of(resource="dep", prompt="p", fields=["answer: str"], parser="xml")
        llm["answer"] >> PARENT["answer"]
        if with_handler:
            h = told()
            llm.on_error(h)
            h["told"] >> PARENT["told"]
        START >> llm >> END

    return g


def test_a_parse_failure_without_a_handler_fails_the_op(fake_llm):
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        out = asyncio.run(ExecOp(_parse_failure_graph(False)).invoke({}))
    (entry,) = unhandled(out["$errors"]).values()
    assert entry["type"] == "ParserError" and entry["failed"] == "invalid"
    assert out.get("answer") is None and "error" not in out
    assert [w for w in _deprecations(record) if "LLMOp" in str(w.message)] == []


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
    assert [w for w in _deprecations(record) if "LLMOp" in str(w.message)] == []
