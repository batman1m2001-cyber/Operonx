"""A lane: `@graph(lane=True)`, a graph of which one run is alive at a time."""

import asyncio

import pytest

from operonx.core import END, PARENT, START, ExecOp, graph, op
from operonx.core.ops.flow import if_


@op
async def says(plan):
    """One item per (delay, value) of the plan, each after its delay."""
    for delay, value in plan:
        await asyncio.sleep(delay)
        yield {"text": value}


def _flow(body, **cells):
    """`says` feeding a lane built from *body*; the cells are the outer graph's."""

    @graph
    def call(plan):
        PARENT.declare(**cells)
        heard = says(plan=plan)
        reply = body(text=heard["text"])
        START >> heard >> reply >> END

    return call


async def _run(g, plan, timeout=5):
    return await asyncio.wait_for(ExecOp(g(plan=PARENT["plan"])).run(inputs={"plan": plan}), timeout)


@pytest.mark.asyncio
async def test_a_newer_item_replaces_the_run_still_going():
    began, ended, stopped = [], [], []

    @op
    async def think(text):
        began.append(text)
        try:
            await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            stopped.append(text)
            raise
        ended.append(text)
        return {"answer": text}

    @graph(lane=True)
    def answer(text):
        t = think(text=text)
        START >> t >> END

    await _run(_flow(answer), [(0, "a"), (0.05, "b"), (0.05, "c")])
    assert began == ["a", "b", "c"]
    assert stopped == ["a", "b"]
    assert ended == ["c"]


@pytest.mark.asyncio
async def test_a_run_that_finished_is_not_touched():
    ended = []

    @op
    async def think(text):
        await asyncio.sleep(0.01)
        ended.append(text)
        return {"answer": text}

    @graph(lane=True)
    def answer(text):
        t = think(text=text)
        START >> t >> END

    await _run(_flow(answer), [(0, "a"), (0.1, "b")])
    assert ended == ["a", "b"]


@pytest.mark.asyncio
async def test_other_ops_of_a_replaced_item_go_on():
    kept = []

    @op
    async def think(text):
        await asyncio.sleep(0.2)
        return {"answer": text}

    @op
    async def record(text):
        await asyncio.sleep(0.08)
        kept.append(text)
        return {"ok": True}

    @graph(lane=True)
    def answer(text):
        t = think(text=text)
        START >> t >> END

    @graph
    def call(plan):
        heard = says(plan=plan)
        reply = answer(text=heard["text"])
        log = record(text=heard["text"])
        START >> heard >> [reply, log] >> END

    await _run(call, [(0, "a"), (0.03, "b")])
    assert sorted(kept) == ["a", "b"]


async def _cells(speak_s, plan):
    read = []

    @op
    async def think(text, step):
        read.append((text, step))
        return {"step": f"after {text}"}

    @op
    async def speak(text, step):
        read.append((f"{text} inside", step))
        await asyncio.sleep(0.1)
        yield {"said": 1}
        await asyncio.sleep(speak_s)
        yield {"said": 2}

    @graph(lane=True)
    def answer(text):
        PARENT.declare(step="first")
        t = think(text=text, step=PARENT["step"])
        s = speak(text=text, step=PARENT["step"])
        t["step"] >> PARENT["step"]
        START >> t >> s >> END

    await _run(_flow(answer), plan)
    return read


@pytest.mark.asyncio
async def test_replaced_before_its_first_result_a_run_wrote_nothing():
    read = await _cells(0, [(0, "a"), (0.05, "b")])
    assert read == [
        ("a", "first"),
        ("a inside", "after a"),  # a run reads its own draft
        ("b", "first"),  # which the next run never sees
        ("b inside", "after b"),
    ]


@pytest.mark.asyncio
async def test_replaced_after_its_first_result_what_a_run_wrote_stays():
    read = await _cells(1, [(0, "a"), (0.2, "b"), (0.2, "c")])
    assert [r for r in read if "inside" not in r[0]] == [
        ("a", "first"),
        ("b", "after a"),
        ("c", "after b"),
    ]


@pytest.mark.asyncio
async def test_a_reducer_cell_merges_the_draft_once():
    seen = []

    @op
    async def think(text, log):
        seen.append(list(log))
        await asyncio.sleep(0.05)
        return {"log": [text]}

    @graph(lane=True)
    def answer(text):
        PARENT.declare(log=[], reducers={"log": lambda old, new: old + new})
        t = think(text=text, log=PARENT["log"])
        t["log"] >> PARENT["log"]
        START >> t >> END

    await _run(_flow(answer), [(0, "a"), (0.1, "b"), (0.01, "c"), (0.1, "d")])
    assert seen == [[], ["a"], ["a"], ["a", "c"]]


def _controlled(ticks, step=0.02, n=8):
    @op
    async def speak(text):
        for i in range(n):
            ticks.append((text, i))
            yield {"said": i}
            await asyncio.sleep(step)

    @graph(lane=True)
    def answer(text):
        s = speak(text=text)
        START >> s >> END

    @graph
    def call(plan):
        heard = says(plan=plan)
        reply = answer(text=heard["text"])
        START >> heard >> (
            if_(heard["text"] == "hold", reply.hold)
            .if_(heard["text"] == "resume", reply.resume)
            .if_(heard["text"] == "stop", reply.stop)
            .else_(reply)
        )
        reply >> END

    return call


@pytest.mark.asyncio
async def test_hold_pauses_the_run_and_resume_goes_on_where_it_was():
    ticks, marks = [], []
    g = _controlled(ticks)
    task = asyncio.ensure_future(_run(g, [(0, "a"), (0.05, "hold"), (0.4, "resume")]))
    await asyncio.sleep(0.2)
    marks.append(len(ticks))
    await asyncio.sleep(0.1)
    marks.append(len(ticks))
    await task
    assert 0 < marks[0] == marks[1] < 8
    assert ticks == [("a", i) for i in range(8)]


@pytest.mark.asyncio
async def test_a_held_run_is_replaced_and_the_new_one_is_not_held():
    ticks = []
    await _run(_controlled(ticks), [(0, "a"), (0.05, "hold"), (0.1, "b")])
    assert [t for t in ticks if t[0] == "b"] == [("b", i) for i in range(8)]
    assert len([t for t in ticks if t[0] == "a"]) < 8


@pytest.mark.asyncio
async def test_stop_ends_the_run_and_nothing_hangs():
    ticks = []
    await _run(_controlled(ticks), [(0, "a"), (0.05, "stop")])
    assert 0 < len(ticks) < 8


@pytest.mark.asyncio
async def test_acting_on_a_lane_with_no_run_does_nothing():
    ticks = []
    await _run(_controlled(ticks), [(0, "stop"), (0, "hold"), (0, "resume"), (0.01, "a")])
    assert len(ticks) == 8


@pytest.mark.asyncio
async def test_items_faster_than_a_task_starts_do_not_hang():
    ended = []

    @op
    async def think(text):
        await asyncio.sleep(0)
        ended.append(text)
        return {"answer": text}

    @op
    def burst(plan):
        for value in plan:
            yield {"text": value}

    @graph(lane=True)
    def answer(text):
        t = think(text=text)
        START >> t >> END

    @graph
    def call(plan):
        heard = burst(plan=plan)
        reply = answer(text=heard["text"])
        START >> heard >> reply >> END

    await _run(call, list("abcdef"))
    assert ended == ["f"]


def test_a_stream_policy_into_a_lane_is_refused():
    @op
    async def think(text):
        return {"answer": text}

    @graph(lane=True)
    def answer(text):
        t = think(text=text)
        START >> t >> END

    @graph
    def call(plan):
        heard = says(plan=plan)
        reply = answer(text=heard["text"].parallel())
        START >> heard >> reply >> END

    with pytest.raises(ValueError, match="is a lane"):
        call(plan=PARENT["plan"]).build()


def test_a_graph_that_is_no_lane_has_no_hold():
    @op
    async def think(text):
        return {"answer": text}

    @graph
    def answer(text):
        t = think(text=text)
        START >> t >> END

    with pytest.raises(AttributeError, match="not a lane"):
        answer(text=PARENT["text"]).hold  # noqa: B018
