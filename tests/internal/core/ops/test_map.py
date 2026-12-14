"""``map_``: one graph or block per item of a list (operonx 2, step 4).

``docs/V2_BLOCK_CONTRACTS.md``, ``map``: outputs ``results`` (in the order of the
items) and ``failures`` (each failed item with its typed ``failed``). It joins
strictly: what follows runs once, after every item, whatever each item did.
"""

from __future__ import annotations

import asyncio

import pytest

from operonx import END, PARENT, START, ExecOp, Verdict, check, graph, map_, op
from operonx.core.kinds import get_kind
from operonx.core.ops import MapOp

pytestmark = pytest.mark.unit

AFTER: list = []


@op
def score(n: int):
    if n == 3:
        raise ConnectionError("the scorer is down")
    return {"score": n * 10}


@op
def summary(results: list, failures: list):
    AFTER.append(len(results) + len(failures))
    return {
        "scores": [r["score"] for r in results],
        "failed": [(f["index"], f["item"], f["failed"]["type"]) for f in failures],
    }


@graph
def scored(items: list):
    m = map_(score, over=items, parallel=2)
    s = summary(results=m["results"], failures=m["failures"])
    s["scores"] >> PARENT["scores"]
    s["failed"] >> PARENT["failed"]
    START >> m >> s >> END


async def _run(g, errors="raise", **inputs):
    AFTER.clear()
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


@pytest.mark.parametrize("errors", ["record", "raise"])
async def test_one_failing_item_is_in_failures_and_what_follows_runs_once(errors):
    out = await _run(scored, errors=errors, items=[1, 2, 3, 4])
    assert out["scores"] == [10, 20, 40]
    assert out["failed"] == [(2, 3, "transport")]
    assert AFTER == [4]
    (record,) = out["$errors"].values()
    assert record["handled"] is True and record["failed"] == "transport"


async def test_an_empty_list_runs_what_follows_once():
    out = await _run(scored, items=[])
    assert (out["scores"], out["failed"], AFTER) == ([], [], [0])


@op
def told(failed: dict = None):
    return {"type": failed["type"], "message": failed["message"]}


@graph
def strict(items: list):
    m = map_(score, over=items, on_item_failed="fail")
    h = told()
    m.on_error(h)
    h["type"] >> PARENT["type"]
    h["message"] >> PARENT["message"]
    START >> m >> END


async def test_on_item_failed_fail_makes_the_map_fail():
    out = await _run(strict, items=[1, 3])
    assert out["type"] == "internal"
    assert "1 of 2 items failed" in out["message"] and "item 1" in out["message"]


@op
async def slow_score(n: int):
    await asyncio.sleep(0.01 * (5 - n))  # the first items finish last
    return {"score": n}


@graph
def ordered(items: list):
    m = map_(slow_score, over=items, parallel=8)
    m["results"] >> PARENT["results"]
    START >> m >> END


async def test_results_are_in_the_order_of_the_items():
    out = await _run(ordered, items=[1, 2, 3, 4])
    assert [r["score"] for r in out["results"]] == [1, 2, 3, 4]


@check
def in_scope(code: str) -> Verdict:
    if code == "skip":
        return Verdict(False, "out of scope", result="skipped")
    return Verdict(True)


@op
def judge(code: str, weight: int = 1):
    return {"verdict": f"{code}x{weight}"}


@graph
def one_item(code: str, weight: int = 1):
    s = in_scope(code=code)
    j = judge(code=code, weight=weight)
    j["verdict"] >> PARENT["verdict"]
    START >> s >> j >> END


@graph
def per_graph(items: list):
    m = map_(one_item, over=items)
    m["results"] >> PARENT["results"]
    START >> m >> END


async def test_a_graph_per_item_that_ends_early_is_a_result_and_the_map_goes_on():
    out = await _run(per_graph, items=[{"code": "a", "weight": 2}, {"code": "skip"}])
    assert out["results"] == [
        {"verdict": "ax2", "result": None, "decided": False},
        {"verdict": None, "result": "skipped", "decided": True},
    ]


async def test_an_item_that_does_not_fit_the_block_is_a_failure():
    @graph
    def g(items: list):
        m = map_(judge, over=items)
        m["results"] >> PARENT["results"]
        m["failures"] >> PARENT["failures"]
        START >> m >> END

    out = await _run(g, items=[{"code": "a"}, "not a dict"])
    assert out["results"] == [{"verdict": "ax1"}]
    (failure,) = out["failures"]
    assert failure["index"] == 1 and failure["failed"]["type"] == "internal"


def test_map_is_a_built_kind():
    kind = get_kind("map")
    assert kind.status == "built"
    m = None

    @graph
    def g(items: list):
        nonlocal m
        m = map_(score, over=items)
        START >> m >> END

    g(items=PARENT["items"]).build()
    assert isinstance(m, MapOp) and m.kind == "map" and m.name == "m"
    assert m.each.name == "score" and m.each.full_name.endswith("m.score")


def test_map_refuses_what_it_cannot_run():
    @op
    def gen(n: int):
        yield {"n": n}

    @graph
    def g(items: list):
        map_(gen, over=items)

    with pytest.raises(TypeError, match="generator"):
        g(items=PARENT["items"])

    @op
    def takes_over(over: int):
        return {"x": over}

    @graph
    def h(items: list):
        map_(takes_over, over=items)

    with pytest.raises(ValueError, match="named 'over'"):
        h(items=PARENT["items"])

    @graph
    def k(items: list):
        map_(score, over=items, on_item_failed="ignore")

    with pytest.raises(ValueError, match="'skip' or 'fail'"):
        k(items=PARENT["items"])
