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


@check
def built_at_run_time(text: str) -> Verdict:
    """Round r4: a yes with a dict built at run time names no output."""
    state = {"exit": "go", "text": text}
    return Verdict(True, result=state)


@check
def named_in_the_call(text: str) -> Verdict:
    """The form that works: the dict written in the Verdict call."""
    state = {"exit": "go", "text": text}
    return Verdict(True, result={"state": state})


@op
def why(failed: dict = None):
    return {"why": failed["message"]}


@graph
def unnamed_yes(text: str):
    c = built_at_run_time(text=text)
    h = why()
    c.on_error(h)
    h["why"] >> PARENT["why"]
    START >> c >> END


@graph
def named_yes(text: str):
    c = named_in_the_call(text=text)
    c["state"] >> PARENT["state"]
    START >> c >> END


async def test_a_yes_result_built_at_run_time_is_refused_when_the_graph_builds():
    """Round r4: refused at build time, at the Verdict's line, with the form that works."""
    from operonx.core.ops.graph.validation import GraphValidationError

    with pytest.raises(GraphValidationError) as caught:
        ExecOp(unnamed_yes, params={"text": None})
    issue = caught.value.result.errors[0]
    assert issue.category == "Check result"
    assert issue.file == __file__
    line = built_at_run_time.__wrapped__.__code__.co_firstlineno + 4
    assert issue.line == line, (issue.line, line)
    assert f"{__file__}:{line}: check 'built_at_run_time' says yes with result=state" in str(
        caught.value
    )
    assert "Verdict(True, result={'state': state}) and read c['state']" in issue.message
    assert (await _run(named_yes, text="x"))["state"] == {"exit": "go", "text": "x"}


@check
def computed_yes(text: str) -> Verdict:
    """A yes decided at run time with a dict built at run time: the run says so."""
    state = {"exit": "go", "text": text}
    return Verdict(len(text) > 0, result=state)


@graph
def computed_unnamed_yes(text: str):
    c = computed_yes(text=text)
    h = why()
    c.on_error(h)
    h["why"] >> PARENT["why"]
    START >> c >> END


async def test_a_computed_yes_with_keys_it_does_not_name_fails_the_run_saying_how():
    out = await _run(computed_unnamed_yes, text="x")
    assert "said yes with a result holding 'exit'" in out["why"]
    assert "Verdict(True, result={'state': value})" in out["why"]


@check
def spread_yes(text: str) -> Verdict:
    """A ** spread names no key either."""
    state = {"text": text}
    return Verdict(True, result={**state})


def test_a_spread_yes_result_is_refused_too():
    from operonx.core.ops.graph.validation import GraphValidationError

    @graph
    def spread(text: str):
        c = spread_yes(text=text)
        START >> c >> END

    with pytest.raises(GraphValidationError, match=r"says yes with result=\{\*\*state\}"):
        ExecOp(spread, params={"text": None})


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


def test_a_graph_with_an_ending_check_may_not_declare_decided():
    @op
    def mine(code: str):
        return {"decided": code}

    @graph
    def clash(code: str):
        s = in_scope(code=code)
        m = mine(code=code)
        m["decided"] >> PARENT["decided"]
        START >> s >> m >> END

    with pytest.raises(ValueError, match="declares its own output 'decided'"):
        clash(code=PARENT["code"]).build()


@op
def normal(code: str):
    RAN.append("normal")
    return {"result": {"verdict": f"judged {code}"}}


@op
async def slow_normal(code: str):
    RAN.append("slow_normal")
    await asyncio.sleep(0.05)  # still running when the check ends the graph
    return {"result": {"verdict": f"late {code}"}}


@graph
def both(code: str):
    s = in_scope(code=code)
    n = normal(code=code)
    START >> s >> n >> END


@graph
def both_beside(code: str):
    s = in_scope(code=code)
    n = slow_normal(code=code)
    START >> [s, n]
    s >> END
    n >> END


@graph
def holds_both(code: str):
    lv = both_beside(code=code)
    lv["result"] >> PARENT["result"]
    lv["decided"] >> PARENT["decided"]
    START >> lv >> END


async def test_a_graph_with_an_ending_check_gives_result_from_its_normal_path_too():
    out = await _run(both, code="own")
    assert out["decided"] is False and out["result"] == {"verdict": "judged own"}
    out = await _run(both, code="third")
    assert out["decided"] is True and out["result"] == {"verdict": "skipped"}
    assert "normal" not in RAN


async def test_the_checks_result_wins_over_one_the_normal_path_wrote_beside_it():
    out = await _run(both_beside, code="third")  # the root graph
    assert out["decided"] is True and out["result"] == {"verdict": "skipped"}
    assert "slow_normal" in RAN
    out = await _run(holds_both, code="third")  # a nested graph
    assert out["decided"] is True and out["result"] == {"verdict": "skipped"}
    out = await _run(holds_both, code="own")
    assert out["decided"] is False and out["result"] == {"verdict": "late own"}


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


# ─── two checks side by side; an item queued when the graph ends ───────

ENDS: list = []


@check
async def first_to_end(code: str) -> Verdict:
    await asyncio.sleep(0.01)
    ENDS.append("first")
    return Verdict(False, "first", result="first")


@check
async def second_to_end(code: str) -> Verdict:
    await asyncio.sleep(0.05)
    ENDS.append("second")
    return Verdict(False, "second", result="second")


@graph
def side_by_side(code: str):
    a = first_to_end(code=code)
    b = second_to_end(code=code)
    START >> [a, b]
    a >> END
    b >> END


async def test_two_checks_beside_each_other_that_both_end_give_the_first_result_once():
    ENDS.clear()
    state_out = await _run(side_by_side, code="x")
    assert ENDS == ["first", "second"]  # the second was already running: it finishes
    assert (state_out["decided"], state_out["result"]) == (True, "first")
    state = state_out["$state"]
    wrote = [
        name
        for name in ("a__end", "b__end")
        if state.get(f"side_by_side.{name}", "decided") is not None
    ]
    assert wrote == ["a__end"]


@graph
def holds_side_by_side(code: str):
    inner = side_by_side(code=code)
    inner["result"] >> PARENT["result"]
    inner["decided"] >> PARENT["decided"]
    START >> inner >> END


async def test_two_checks_beside_each_other_in_a_nested_graph_give_the_first_result_once():
    out = await _run(holds_side_by_side, code="x")
    assert (out["decided"], out["result"]) == (True, "first")


WORKED: list = []


@op
async def items(n: int):
    for i in range(n):
        yield {"item": i}


@op
async def work(item: int):
    WORKED.append(item)
    await asyncio.sleep(0.03)
    return {"done": item}


@check
async def stop_soon(n: int) -> Verdict:
    await asyncio.sleep(0.01)
    return Verdict(False, "stopped", result="stopped")


@graph
def queued_when_ended(n: int):
    it = items(n=n)
    w = work(item=it["item"])
    s = stop_soon(n=n)
    START >> [it, s]
    it >> w >> END
    s >> END


async def test_an_item_queued_when_the_graph_ends_does_not_start():
    # Items 1 and 2 wait on the sequential edge when the check ends the graph;
    # the edge's advance skips them (they are unparked, not started).
    WORKED.clear()
    out = await _run(queued_when_ended, n=3)
    assert out["decided"] is True
    assert WORKED == [0]  # item 0 was running when the check ended the graph


@graph
def bounded_when_ended(n: int):
    it = items(n=n)
    w = work(item=it["item"].sequential(max_pending=1))
    s = stop_soon(n=n)
    START >> [it, s]
    it >> w >> END
    s >> END


async def test_skipped_items_give_their_room_back_to_a_waiting_producer():
    # The producer waits on a full edge; the skipped item's place wakes it, and
    # what it yields after the end is not started either: the run finishes.
    WORKED.clear()
    out = await asyncio.wait_for(_run(bounded_when_ended, n=6), timeout=5)
    assert out["decided"] is True
    assert WORKED == [0]
