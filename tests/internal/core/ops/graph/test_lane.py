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
    return await asyncio.wait_for(
        ExecOp(g(plan=PARENT["plan"])).run(inputs={"plan": plan}), timeout
    )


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
        (
            START
            >> heard
            >> (
                if_(heard["text"] == "hold", reply.hold)
                .if_(heard["text"] == "resume", reply.resume)
                .if_(heard["text"] == "stop", reply.stop)
                .else_(reply)
            )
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


# -- what a run reads is its own ------------------------------------------------


async def _in_place(plan, keep):
    """think changes the cell's value in place; it returns it only when *keep*."""
    seen = []

    @op
    async def think(text, state):
        seen.append((text, list(state["steps"])))
        state["steps"].append(text)
        await asyncio.sleep(0.05)
        return {"state": state} if keep else {"other": 1}

    @graph(lane=True)
    def answer(text):
        PARENT.declare(state={"steps": []})
        t = think(text=text, state=PARENT["state"])
        if keep:
            t["state"] >> PARENT["state"]
        START >> t >> END

    await _run(_flow(answer), plan)
    return seen


@pytest.mark.asyncio
async def test_a_value_changed_in_place_by_a_replaced_run_is_not_changed():
    assert await _in_place([(0, "a"), (0.01, "b"), (0.1, "c")], keep=True) == [
        ("a", []),
        ("b", []),  # "a" was replaced: its change went with it
        ("c", ["b"]),
    ]


@pytest.mark.asyncio
async def test_a_value_changed_in_place_and_not_returned_is_not_kept():
    assert await _in_place([(0, "a"), (0.1, "b")], keep=False) == [("a", []), ("b", [])]


@pytest.mark.asyncio
async def test_a_value_that_cannot_be_copied_is_refused_with_the_way_out():
    import threading

    @op
    async def opens(text):
        return {"held": threading.Lock()}

    @op
    async def think(text, held):
        return {"answer": text}

    @graph(lane=True)
    def answer(text, held):
        t = think(text=text, held=held)
        START >> t >> END

    @graph
    def call(plan):
        PARENT.declare(held=None)
        heard = says(plan=plan)
        lock = opens(text=heard["text"])
        lock["held"] >> PARENT["held"]
        reply = answer(text=heard["text"], held=PARENT["held"])
        START >> heard >> lock >> reply >> END

    handle = ExecOp(call(plan=PARENT["plan"])).start(inputs={"plan": [(0, "a")]})
    await asyncio.wait_for(handle.result(), 5)
    assert "belongs on a board" in str(handle.trace.errors)


@pytest.mark.asyncio
async def test_an_input_that_comes_from_a_cell_is_the_runs_copy_too():
    seen = []

    @op
    async def think(text, state):
        seen.append(list(state["steps"]))
        state["steps"].append(text)
        await asyncio.sleep(0.05)
        return {"answer": text}

    @graph(lane=True)
    def answer(text, state):
        t = think(text=text, state=state)
        START >> t >> END

    @graph
    def call(plan):
        PARENT.declare(state={"steps": []})
        heard = says(plan=plan)
        reply = answer(text=heard["text"], state=PARENT["state"])
        START >> heard >> reply >> END

    await _run(call, [(0, "a"), (0.01, "b"), (0.1, "c")])
    assert seen == [[], [], []]


# -- results as they come -------------------------------------------------------


def _speaking(heard_after, said=(0.0, 0.05, 0.05)):
    @op
    async def speak(text):
        for i, delay in enumerate(said):
            await asyncio.sleep(delay)
            yield {"said": f"{text}{i}"}

    @op
    async def after(said):
        heard_after.append((said, asyncio.get_running_loop().time()))
        return {"done": said}

    @graph(lane=True)
    def answer(text):
        s = speak(text=text)
        START >> s >> END

    @graph
    def call(plan):
        heard = says(plan=plan)
        reply = answer(text=heard["text"])
        a = after(said=reply["said"])
        START >> heard >> reply >> a >> END

    return call


@pytest.mark.asyncio
async def test_a_result_reaches_the_next_op_as_it_leaves():
    got = []
    await _run(_speaking(got), [(0, "a")])
    assert [g[0] for g in got] == ["a0", "a1", "a2"]
    assert got[1][1] - got[0][1] > 0.03 and got[2][1] - got[1][1] > 0.03


@pytest.mark.asyncio
async def test_what_left_before_the_run_was_replaced_stands_and_nothing_comes_after():
    got = []
    await _run(_speaking(got, said=(0.0, 0.2, 0.2)), [(0, "a"), (0.1, "b")])
    assert [g[0] for g in got] == ["a0", "b0", "b1", "b2"]


@pytest.mark.asyncio
async def test_an_op_after_the_items_sees_every_item_once():
    """Two ops inside: an item leaves when the last has run on it, and once."""
    got = []

    @op
    async def words(text):
        for i in range(3):
            yield {"word": f"{text}{i}"}
            await asyncio.sleep(0.01)

    @op
    async def voice(word):
        await asyncio.sleep(0.02)
        return {"audio": word.upper()}

    @op
    def after(audio):
        got.append(audio)
        return {"done": audio}

    @graph(lane=True)
    def answer(text):
        w = words(text=text)
        v = voice(word=w["word"])
        START >> w >> v >> END

    @graph
    def call(plan):
        heard = says(plan=plan)
        reply = answer(text=heard["text"])
        a = after(audio=reply["audio"])
        START >> heard >> reply >> a >> END

    await _run(call, [(0, "a")])
    assert got == ["A0", "A1", "A2"]


# -- hold, slots, nesting, journal, trace ----------------------------------------


@pytest.mark.asyncio
async def test_a_held_run_gives_its_slot_back():
    ticks, others = [], []

    @op
    async def speak(text):
        for i in range(4):
            ticks.append(i)
            yield {"said": i}
            await asyncio.sleep(0.02)

    @op
    async def other(text):
        others.append(text)
        return {"ok": 1}

    @graph(lane=True)
    def answer(text):
        s = speak(text=text)
        START >> s >> END

    @graph
    def call(plan):
        heard = says(plan=plan)
        reply = answer(text=heard["text"])
        o = other(text=heard["text"])
        (
            START
            >> heard
            >> (
                if_(heard["text"] == "hold", reply.hold)
                .if_(heard["text"] == "resume", reply.resume)
                .if_(heard["text"] == "other", o)
                .else_(reply)
            )
        )
        [reply, o] >> END

    g = ExecOp(call(plan=PARENT["plan"]), max_concurrency=2)
    plan = [(0, "a"), (0.03, "hold"), (0.05, "other"), (0.05, "resume")]
    await asyncio.wait_for(g.run(inputs={"plan": plan}), 5)
    assert others == ["other"] and ticks == [0, 1, 2, 3]


@pytest.mark.asyncio
async def test_a_lane_in_a_lane_writes_nothing_until_the_outer_one_has_spoken():
    seen = []

    @op
    async def think(text, step):
        seen.append((text, step))
        return {"step": f"after {text}"}

    @op
    async def slow(text):
        await asyncio.sleep(0.1)
        return {"said": text}

    @graph(lane=True)
    def inner(text):
        PARENT.declare(step="first")
        t = think(text=text, step=PARENT["step"])
        t["step"] >> PARENT["step"]
        START >> t >> END

    @graph(lane=True)
    def answer(text):
        i = inner(text=text)
        s = slow(text=text)
        START >> i >> s >> END

    await _run(_flow(answer), [(0, "a"), (0.03, "b"), (0.2, "c")])
    assert seen == [("a", "first"), ("b", "first"), ("c", "after b")]


def test_a_journal_is_refused():
    from operonx.durable import MemoryJournal

    with pytest.raises(ValueError, match="has a lane"):
        ExecOp(_speaking([])(plan=PARENT["plan"]), journal=MemoryJournal())


@pytest.mark.asyncio
async def test_the_trace_says_who_replaced_a_run_and_whether_it_counted():
    got = []
    g = _speaking(got, said=(0.3, 0.6))
    handle = ExecOp(g(plan=PARENT["plan"])).start(
        inputs={"plan": [(0, "a"), (0.02, "b"), (0.6, "c")]}
    )
    await asyncio.wait_for(handle.result(), 5)
    rows = [r for r in handle.trace.nodes if r.op_name == "reply" and not r.is_yield]
    assert [(r.status, r.attrs) for r in rows] == [
        ("cancelled", {"lane": "dropped", "replaced_by": "main.[1]"}),
        ("cancelled", {"lane": "kept", "replaced_by": "main.[2]"}),
    ]


@pytest.mark.asyncio
async def test_a_run_whose_lane_stopped_something_has_not_failed():
    """A caller who speaks again is not an error: the run is ok, and counts none."""
    from dataclasses import asdict

    from operonx.telemetry.runs.model import summarize

    g = _speaking([], said=(0.3, 0.6))
    handle = ExecOp(g(plan=PARENT["plan"])).start(
        inputs={"plan": [(0, "a"), (0.02, "b"), (0.6, "c")]}
    )
    await asyncio.wait_for(handle.result(), 5)
    rows = [asdict(r) for r in handle.trace.nodes]
    cut = [r for r in rows if r["status"] == "cancelled" and r["op_type"] != "subgraph"]
    assert cut and all(r["attrs"]["lane"] == "cut" for r in cut)
    summary = summarize("t", rows, {"status": "ok"})[0]
    assert (summary.status, summary.errors, summary.first_error) == ("ok", 0, None)
    # cancelled by anything else is still counted
    for r in cut:
        r["attrs"] = {}
    summary = summarize("t", rows, {"status": "ok"})[0]
    assert (summary.status, summary.errors) == ("error", len(cut))


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(20))
async def test_whatever_the_order_of_events_what_was_said_is_what_was_written(seed):
    """Random items, holds, resumes and stops. What must always hold: results
    come in order and once, the last item is answered whole, and the cell holds
    exactly the runs that said something."""
    import random

    rng = random.Random(seed)
    spoken, got = [], []

    @op
    async def events(plan):
        for delay, kind, n in plan:
            await asyncio.sleep(delay)
            yield {"kind": kind, "n": n}

    @op
    async def think(n, state):
        state["turns"].append(n)
        await asyncio.sleep(rng.choice([0, 0, 0.001, 0.003]))
        return {"state": state}

    @op
    async def speak(n):
        for i in range(3):
            spoken.append(n)
            yield {"said": (n, i)}
            await asyncio.sleep(rng.choice([0, 0.001, 0.002]))

    @op
    async def after(said):
        got.append(said)
        return {"done": True}

    @graph(lane=True)
    def answer(n):
        PARENT.declare(state={"turns": []})
        t = think(n=n, state=PARENT["state"])
        s = speak(n=n)
        t["state"] >> PARENT["state"]
        START >> t >> s >> END

    @graph
    def call(plan):
        e = events(plan=plan)
        reply = answer(n=e["n"])
        a = after(said=reply["said"])
        (
            START
            >> e
            >> (
                if_(e["kind"] == "hold", reply.hold)
                .if_(e["kind"] == "resume", reply.resume)
                .if_(e["kind"] == "stop", reply.stop)
                .else_(reply)
            )
        )
        reply >> a >> END

    kinds = rng.choices(["new", "hold", "resume", "stop"], [6, 1, 1, 1], k=30)
    plan = [(rng.choice([0, 0, 0.001, 0.004]), kind, i) for i, kind in enumerate(kinds)]
    handle = ExecOp(call(plan=PARENT["plan"])).start(inputs={"plan": [*plan, (0.001, "new", 99)]})
    await asyncio.wait_for(handle.result(), 10)

    assert not handle.trace.errors
    assert got == sorted(set(got))
    assert [g for g in got if g[0] == 99] == [(99, 0), (99, 1), (99, 2)]
    state = handle.state if hasattr(handle, "state") else handle._state
    held = [c.contexts.get(("main",)) for c in state._cells if c.is_shared]
    assert [h["turns"] for h in held if h] == [list(dict.fromkeys(spoken))]
    assert not state._lane_turns
