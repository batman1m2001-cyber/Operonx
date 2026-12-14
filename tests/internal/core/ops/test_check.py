"""``@check``, ``Verdict`` and ending a graph early (operonx 2, step 4).

``docs/V2_BLOCK_CONTRACTS.md``, ``check`` and ``graph`` ("Ending early"): a check
answers ``ok`` and ``reason``; one declared ``-> Verdict`` that says no with a
``result`` ends the graph it is in, not the run. That graph gives ``result`` and
``decided``; the graph that holds it goes on and may branch on ``decided``. A
``bool`` check ends nothing. Any exception a check raises is ``invalid``.
"""

from __future__ import annotations

import asyncio

import pytest

from operonx import END, PARENT, START, ExecOp, Verdict, check, graph, op
from operonx.core.ops import GraphOp, if_

pytestmark = pytest.mark.unit

RAN: list = []


@check
def long_enough(text: str) -> bool:
    """At least three characters."""
    RAN.append("long_enough")
    return len(text) >= 3


@check
def in_scope(code: str) -> Verdict:
    """A third party's call is not judged."""
    RAN.append("in_scope")
    if code == "third":
        return Verdict(False, "third party", result={"verdict": "skipped"})
    if code == "odd":
        return Verdict(False, "odd, but judged")  # a no without a result ends nothing
    return Verdict(True)


@op
def judge(code: str):
    RAN.append("judge")
    return {"verdict": {"verdict": f"judged {code}"}}


@op
def polish(verdict: dict):
    RAN.append("polish")
    return {"verdict": {**verdict, "polished": True}}


@graph
def level(code: str):
    s = in_scope(code=code)
    j = judge(code=code)
    p = polish(verdict=j["verdict"])
    p["verdict"] >> PARENT["verdict"]
    START >> s >> j >> p >> END


@op
def keep_decided(result: dict = None):
    RAN.append("keep_decided")
    return {"final": {**result, "by": "level"}}


@op
def judged_after(verdict: dict = None):
    RAN.append("judged_after")
    return {"final": {**verdict, "by": "after"}}


@graph
def outer(code: str):
    lv = level(code=code)
    kept = keep_decided(result=lv["result"])
    after = judged_after(verdict=lv["verdict"])
    routed = if_(lv["decided"] == True, kept).else_(after)  # noqa: E712
    routed.join("final") >> PARENT["final"]
    START >> lv >> routed
    lv["decided"] >> PARENT["decided"]


async def _run(g, **inputs):
    RAN.clear()
    return await ExecOp(g, params={k: None for k in inputs}, errors="raise").invoke(inputs)


async def test_a_check_ends_a_nested_graph_and_the_outer_graph_branches_on_decided():
    out = await _run(outer, code="third")
    assert out["decided"] is True
    assert out["final"] == {"verdict": "skipped", "by": "level"}
    # nothing after the check ran in the nested graph; the outer graph went on
    assert RAN == ["in_scope", "keep_decided"]


async def test_a_graph_no_check_ended_is_decided_false():
    out = await _run(outer, code="own")
    assert out["decided"] is False
    assert out["final"] == {"verdict": "judged own", "polished": True, "by": "after"}
    assert RAN == ["in_scope", "judge", "polish", "judged_after"]


async def test_a_verdict_without_a_result_ends_nothing():
    out = await _run(outer, code="odd")
    assert out["decided"] is False
    assert RAN == ["in_scope", "judge", "polish", "judged_after"]


async def test_the_graph_gives_result_and_decided_and_nothing_else_it_did_not_reach():
    # run as the root graph: an output nothing wrote is not in the answer
    out = await _run(level, code="third")
    assert out["decided"] is True and out["result"] == {"verdict": "skipped"}
    assert "verdict" not in out
    out = await _run(level, code="own")
    assert out["decided"] is False and "result" not in out


@graph
def answers(text: str):
    c = long_enough(text=text)
    j = judge(code=text)
    c["ok"] >> PARENT["ok"]
    j["verdict"] >> PARENT["verdict"]
    START >> c >> j >> END


async def test_a_bool_check_only_answers():
    out = await _run(answers, text="ab")
    assert out["ok"] is False and out["verdict"] == {"verdict": "judged ab"}
    assert "decided" not in out and "result" not in out
    assert RAN == ["long_enough", "judge"]
    g = answers(text=PARENT["text"])
    g.build()
    assert set(g._ops) == {"c", "j"}  # no exit node
    assert g._ops["c"].kind == "check"
    assert set(g._ops["c"].outputs) == {"ok", "reason"}


@check
def strict(text: str) -> bool:
    RAN.append("strict")
    raise KeyError(text)


@op
def told(failed: dict = None):
    return {"type": failed["type"], "kind": failed["kind"]}


@graph
def raising(text: str):
    c = strict(text=text)
    h = told()
    c.on_error(h)
    h["type"] >> PARENT["type"]
    h["kind"] >> PARENT["kind"]
    START >> c >> END


async def test_a_check_that_raises_is_invalid_on_the_error_edge():
    out = await _run(raising, text="x")
    assert (out["type"], out["kind"]) == ("invalid", "check")
    errors = out["$errors"]
    (record,) = errors.values()
    assert record["failed"] == "invalid" and record["handled"] is True


@check
def says_bool_ends(text: str) -> bool:
    return Verdict(False, "no", result=1)


@graph
def wrong_annotation(text: str):
    c = says_bool_ends(text=text)
    h = told()
    c.on_error(h)
    h["type"] >> PARENT["type"]
    START >> c >> END


async def test_a_check_not_declared_verdict_cannot_end_its_graph():
    out = await _run(wrong_annotation, text="x")
    assert out["type"] == "invalid"


@op
async def slow(code: str):
    RAN.append("slow:start")
    await asyncio.sleep(0.05)
    RAN.append("slow:end")
    return {"v": code}


@op
def after_slow(v: str):
    RAN.append("after_slow")
    return {"w": v}


@graph
def beside(code: str):
    s = in_scope(code=code)
    sl = slow(code=code)
    a = after_slow(v=sl["v"])
    j = judge(code=code)
    START >> [s, sl]
    s >> j >> END
    sl >> a >> END


async def test_a_block_already_running_beside_finishes_and_nothing_after_it_starts():
    out = await _run(beside, code="third")
    assert out["decided"] is True
    assert "slow:end" in RAN and "after_slow" not in RAN and "judge" not in RAN
    out = await _run(beside, code="own")
    assert "after_slow" in RAN and "judge" in RAN and out["decided"] is False


def test_a_graph_with_an_ending_check_may_not_declare_result_or_decided():
    @op
    def mine(code: str):
        return {"result": code}

    @graph
    def clash(code: str):
        s = in_scope(code=code)
        m = mine(code=code)
        m["result"] >> PARENT["result"]
        START >> s >> m >> END

    with pytest.raises(ValueError, match="declares its own output 'result'"):
        clash(code=PARENT["code"]).build()


def test_the_exit_node_is_hidden_and_feeds_end():
    g = level(code=PARENT["code"])
    g.build()
    end = g._ops["s__end"]
    assert end.hidden == {"role": "exit", "of": "s"}
    assert end.kind == "check" and "s__end" in g.exits
    assert {"result", "decided"} <= set(g.outputs)


def test_a_check_is_not_a_generator():
    with pytest.raises(TypeError, match="cannot be a generator"):

        @check
        def gen(x: int):
            yield x


async def test_an_async_check():
    @check
    async def later(code: str) -> Verdict:
        await asyncio.sleep(0)
        return Verdict(code != "stop", "stop", result="stopped")

    @graph
    def g(code: str):
        c = later(code=code)
        j = judge(code=code)
        j["verdict"] >> PARENT["verdict"]
        START >> c >> j >> END

    out = await _run(g, code="stop")
    assert (out["decided"], out["result"], out.get("verdict")) == (True, "stopped", None)
    out = await _run(g, code="go")
    assert out["decided"] is False and out["verdict"] == {"verdict": "judged go"}


def test_with_graph_op_too():
    with GraphOp(name="g") as g:
        s = in_scope(code=PARENT["code"])
        START >> s >> END
    g.build()
    assert "s__end" in g._ops


@check
def speaks(silent: bool) -> Verdict:
    if silent:
        return Verdict(False, "silent", result={"verdict": "silent"})
    return Verdict(True)


@graph
def two_checks(code: str, silent: bool = False):
    s = in_scope(code=code)
    q = speaks(silent=silent)
    START >> s >> q >> END  # the last check forwards its answer to the graph


@op
def after_two(decided: bool, result: dict = None):
    return {"seen": (decided, result)}


@graph
def holds_two(code: str, silent: bool = False):
    t = two_checks(code=code, silent=silent)
    a = after_two(decided=t["decided"], result=t["result"])
    a["seen"] >> PARENT["seen"]
    START >> t >> a >> END


@pytest.mark.parametrize(
    "code,silent,seen",
    [
        ("own", False, (False, None)),
        ("third", False, (True, {"verdict": "skipped"})),
        ("own", True, (True, {"verdict": "silent"})),
    ],
)
async def test_two_ending_checks_give_one_decided_and_the_last_one_may_go_to_end(
    code, silent, seen
):
    out = await _run(two_checks, code=code, silent=silent)
    assert out["decided"] is seen[0]
    out = await _run(holds_two, code=code, silent=silent)
    assert out["seen"] == seen
