"""A subgraph writes a declared cell once for each value it wrote, and no other."""

import asyncio
import operator

import pytest

from operonx import END, PARENT, START, ExecOp, graph, op
from operonx.core.ops import if_

pytestmark = pytest.mark.unit


@op
async def words():
    yield {"w": "question", "turn": True}
    await asyncio.sleep(0.08)
    yield {"w": "um", "turn": False}  # arrives while the reply goes out
    await asyncio.sleep(0.25)


@op
def mark(history: list, w: str):
    return {"history": [*history, w]}


@op
def look(history: list):
    return {"n": len(history)}


@op
async def speak(n: int):
    for i in range(6):
        await asyncio.sleep(0.03)
        yield {"said": i}


@op
def note(history: list):
    return {"history": [*history, "um"]}


END_VALUE: list = []


@op
def last(cell):
    END_VALUE.append(cell)
    return {}


def _reply(lane: bool, writes: bool):
    @graph(lane=lane)
    def reply(w, history):
        m = mark(history=history, w=w) if writes else look(history=history)
        p = speak(n=1)
        if writes:
            m["history"] >> PARENT["history"]
        else:
            kept = if_(p["said"] == 99, x := mark(name="never", history=history, w=w)).else_(END)
            x["history"] >> PARENT["history"]
        p["said"] >> PARENT["said"]
        START >> m >> p
        if writes:
            p >> END
        else:
            p >> kept
            x >> END

    return reply


def _wrap(inner):
    """The same subgraph, one graph deeper."""

    @graph
    def outer(w, history):
        r = inner(w=w, history=history)
        r["history"] >> PARENT["history"]
        r["said"] >> PARENT["said"]
        START >> r >> END

    return outer


def _flow(reply):
    @graph
    def flow():
        PARENT.declare(cell=[])
        h = words()
        r = reply(w=h["w"], history=PARENT["cell"])
        n = note(history=PARENT["cell"])
        r["history"] >> PARENT["cell"]
        n["history"] >> PARENT["cell"]
        z = last(cell=PARENT["cell"])
        START >> h >> if_(h["turn"] == True, r).else_(n)  # noqa: E712
        r >> END
        n >> END
        END >> z

    return flow


@pytest.mark.parametrize("deeper", [False, True])
@pytest.mark.parametrize("lane", [False, True])
@pytest.mark.parametrize("writes, end", [(True, ["question", "um"]), (False, ["um"])])
def test_a_later_result_does_not_undo_a_newer_write(lane, deeper, writes, end):
    reply = _reply(lane, writes)
    if writes and (deeper or not lane):
        # A graph that is not a lane hands its results on when it ends: it
        # writes the cell last, over what came meanwhile. That takes a reducer.
        end = ["question"]
    flow = _flow(_wrap(reply) if deeper else reply)
    asyncio.run(ExecOp(flow, errors="raise").run(inputs={}))
    assert END_VALUE.pop() == end


@op
def one():
    return {"n": 1}


@op
async def thrice(n: int):
    for i in range(3):
        yield {"i": i, "each": 1}


def _count(var: str, lane: bool, deeper: bool):
    @graph(lane=lane)
    def inner():
        a = one()
        s = thrice(n=a["n"])
        (a["n"] if var == "once" else s["each"]) >> PARENT["n"]
        s["i"] >> PARENT["i"]
        START >> a >> s >> END

    @graph
    def outer():
        r = inner()
        r["n"] >> PARENT["n"]
        r["i"] >> PARENT["i"]
        START >> r >> END

    @graph
    def flow():
        PARENT.declare(total=0, reducers={"total": operator.add})
        r = outer() if deeper else inner()
        z = last(cell=PARENT["total"])
        r["n"] >> PARENT["total"]
        START >> r >> END
        END >> z

    return flow


@pytest.mark.parametrize("deeper", [False, True])
@pytest.mark.parametrize("lane", [False, True])
@pytest.mark.parametrize("var, total", [("once", 1), ("each", 3)])
def test_a_reducer_gets_each_value_once(var, total, lane, deeper):
    asyncio.run(ExecOp(_count(var, lane, deeper), errors="raise").run(inputs={}))
    assert END_VALUE.pop() == total


@op
def maybe(x: int):
    return {"seen": x} if x < 0 else {"seen": x, "note": "n"}


@pytest.mark.parametrize("x, end", [(-1, "kept"), (1, "n")])
def test_an_output_left_out_leaves_the_cell_alone(x, end):
    @graph
    def inner(x):
        m = maybe(x=x)
        m["note"] >> PARENT["note"]
        m["seen"] >> PARENT["seen"]
        START >> m >> END

    @graph
    def flow(x):
        PARENT.declare(note="kept")
        r = inner(x=x)
        r["note"] >> PARENT["note"]
        START >> r >> END

    got = asyncio.run(ExecOp(flow, params={"x": None}, errors="raise").run(inputs={"x": x}))
    assert got["$cells"]["note"] == end
