"""A graph that streams hands on, with each item, what an op before the stream wrote."""

import asyncio

import pytest

from operonx import END, PARENT, START, ExecOp, graph, op
from operonx.core.ops import if_


@op
def think(text: str, history: list):
    return {"answer": f"re {text}", "history": [*history, text]}


@op
async def speak(answer: str):
    for part in answer.split():
        yield {"audio": part}


@op
def see(history: list, audio: str):
    return {"seen": [*history, audio]}


def _flow(lane: bool, out: str):
    @graph(lane=lane)
    def answer(text, history):
        t = think(text=text, history=history)
        s = speak(answer=t["answer"])
        t["history"] >> PARENT[out]
        s["audio"] >> PARENT["audio"]
        START >> t >> s >> END

    @graph
    def flow():
        r = answer(text="x", history=["old"])
        s = see(history=r[out], audio=r["audio"])
        START >> r >> s >> END

    return flow


@pytest.mark.parametrize("lane", [False, True])
@pytest.mark.parametrize("out", ["history", "after"])  # named like an input, or not
def test_an_output_written_before_the_stream_is_in_every_item(lane, out):
    got = asyncio.run(ExecOp(_flow(lane, out)).run(inputs={}))
    assert got["seen"] == [["old", "x", "re"], ["old", "x", "x"]]


@op
async def numbers():
    for n in range(4):
        yield {"n": n}


@op
def even(n: int):
    return {"even": n % 2 == 0}


@op
def keep(n: int):
    return {"kept": n}


def test_an_item_that_ended_early_is_not_made_up_from_the_run():
    """Only an item that wrote something of its own is handed on."""

    @op
    def head():
        return {"title": "t"}

    @graph
    def inner():
        h = head()
        s = numbers()
        e = even(n=s["n"])
        k = keep(n=s["n"])
        h["title"] >> PARENT["title"]
        k["kept"] >> PARENT["kept"]
        START >> h >> s >> e
        e >> if_(e["even"], k).else_(END)
        k >> END

    @graph
    def flow():
        i = inner()
        s = see(history=[], audio=i["kept"])
        i["title"] >> PARENT["title"]
        s["seen"] >> PARENT["seen"]
        START >> i >> s >> END

    got = asyncio.run(ExecOp(flow).run(inputs={}))
    assert got["seen"] == [[0], [2]]
    assert set(got["title"] if isinstance(got["title"], list) else [got["title"]]) == {"t"}
