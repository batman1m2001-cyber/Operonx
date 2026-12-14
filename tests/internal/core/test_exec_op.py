"""`ExecOp`, the unit of execution, and `Operon`, its deprecated 1.x name;
`>>` that no graph receives (``V2_SYSTEM_PLAN.md`` §2.1, §2.2)."""

from __future__ import annotations

import warnings

import pytest

from operonx.core import END, START, ExecOp, GraphOp, Operon, graph, op
from operonx.core import engine as engine_module

pytestmark = pytest.mark.unit


@op(bound="sync")
def double(x: int = 0) -> dict:
    return {"y": x * 2}


@graph
def flow(x: int = 0):
    d = double(x=x)
    START >> d >> END


async def test_an_exec_op_runs_a_graph():
    out = await ExecOp(flow, params={"x": None}).run(inputs={"x": 4})
    assert out["y"] == 8


async def test_operon_is_a_deprecated_exec_op_that_warns_once(monkeypatch):
    monkeypatch.setattr(engine_module, "_OPERON_WARNED", False)
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        first = Operon(flow, params={"x": None})
        Operon(flow, params={"x": None})
    deprecations = [w for w in seen if issubclass(w.category, DeprecationWarning)]
    assert len(deprecations) == 1 and "ExecOp" in str(deprecations[0].message)
    assert isinstance(first, ExecOp)
    assert (await first.run(inputs={"x": 1}))["y"] == 2


def test_an_engine_the_library_built_is_still_an_operon():
    built = ExecOp(flow, params={"x": None})
    assert isinstance(built, Operon) and type(built) is ExecOp
    assert not isinstance(object(), Operon)


def test_rshift_with_no_graph_to_receive_it_raises():
    a, b = double(x=1), double(x=2)  # made outside any graph
    with pytest.raises(TypeError, match="outside any graph"):
        a >> b  # noqa: B015
    with pytest.raises(TypeError, match="outside any graph"):
        START >> a  # noqa: B015
    with pytest.raises(TypeError, match="outside any graph"):
        [a, b] >> double(x=3)  # noqa: B015


def test_rshift_after_the_graph_block_still_wires_its_ops():
    with GraphOp(name="g") as g:
        a = double(x=1)
        b = double(x=2)
    a >> b  # noqa: B015 — the ops belong to g, which receives the edge
    assert "b" in g.nexts.get("a", ()) or any(
        e.from_node == "a" and e.to_node == "b" for e in g._edges.values()
    )
