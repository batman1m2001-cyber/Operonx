"""``@board``: what the blocks of one run share while they run (``operonx.boards``)."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Optional

import pytest

import operonx
from operonx import (
    END,
    PARENT,
    START,
    ExecOp,
    Retry,
    board,
    check,
    graph,
    op,
    reply,
    run_context,
    transform,
)
from operonx.cli.blocks import blocks

pytestmark = pytest.mark.unit


@dataclass
class Clock:
    turns: int = 0


@board
class Call:
    """One phone call."""

    clock: Clock
    keys: list = []
    seen: list[str]
    who: Optional[str]
    rate: int = 8000
    over: asyncio.Event = field(default_factory=asyncio.Event)

    def turn(self) -> int:
        self.clock.turns += 1
        return self.clock.turns


@op
def next_turn(by: int, call: Call) -> dict:
    for _ in range(by):
        n = call.turn()
    return {"turn": n}


@op
def press(key: str, board: Call) -> dict:
    board.keys.append(key)
    return {"keys": list(board.keys)}


@op
def turns(c: Call) -> int:
    return c.clock.turns


async def _run(g, **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors="raise").run(inputs)


# ─── the class ──────────────────────────────────────────────────────────


def test_each_field_is_made_fresh():
    a, b = Call(), Call()
    a.keys.append("1")
    a.clock.turns = 3
    assert (b.keys, b.clock.turns, b.seen, b.who, b.rate) == ([], 0, [], None, 8000)
    assert a.over is not b.over
    assert Call(rate=16000).rate == 16000


def test_a_field_that_was_not_declared_is_refused():
    with pytest.raises(AttributeError):
        Call().clok = 1
    with pytest.raises(TypeError, match="clok"):
        Call(clok=1)


def test_a_board_that_cannot_work_is_refused_where_it_is_declared():
    with pytest.raises(TypeError, match="no __init__"):

        @board
        class Own:
            x: int

            def __init__(self):
                self.x = 1

    with pytest.raises(TypeError, match="has no field"):

        @board
        class Empty:
            pass

    with pytest.raises(TypeError, match="`turns` has no type"):

        @board
        class Shared:
            clock: Clock
            turns = 0

    with pytest.raises(TypeError, match="marks a class"):
        board(3)


def test_a_type_that_needs_arguments_is_said_by_its_field():
    class Needs:
        def __init__(self, url):
            self.url = url

    @board
    class Bad:
        client: Needs

    with pytest.raises(TypeError, match="`client` cannot be made with no arguments"):
        Bad()
    assert Bad(client=Needs("u")).client.url == "u"


@board
class Early:
    later: Later


class Later:
    pass


def test_a_type_declared_after_the_board_is_found():
    assert isinstance(Early().later, Later)


# ─── asking for it ──────────────────────────────────────────────────────


@graph
def counted(a: str, b: str):
    one = next_turn(by=2)
    k1 = press(key=a)
    k2 = press(key=b)
    n = turns()
    k2["keys"] >> PARENT["keys"]
    n["value"] >> PARENT["turns"]
    START >> one >> k1 >> k2 >> n >> END


async def test_the_blocks_of_a_run_share_one_board_and_each_run_has_its_own():
    runs = await asyncio.gather(*[_run(counted, a=str(i), b="#") for i in range(20)])
    assert [(r["keys"], r["turns"]) for r in runs] == [([str(i), "#"], 2) for i in range(20)]


async def test_the_trace_never_holds_the_board():
    """It is the run's, and may carry a customer's data: no record repeats it."""

    @op
    def look(call: Call, n: int):
        return {"n": n + call.rate, "whole": call}

    @op
    async def many(call: Call, n: int):
        yield {"m": n}
        raise ValueError("no")

    @graph
    def flow():
        a = look(n=1)
        b = many(n=a["n"])
        START >> a >> b >> END

    handle = ExecOp(flow).start({}, boards=[Call(who="a customer")])
    await handle.result()
    rows = {r.op_name: r for r in handle.trace.nodes}
    assert rows["a"].inputs == {"n": 1} and rows["a"].outputs == {"n": 8001}
    assert rows["b"].inputs == {"n": 8001}
    assert "a customer" not in repr(handle.trace.nodes)


async def test_a_graph_in_a_graph_shares_the_run_s_board():
    @graph
    def inner():
        t = next_turn(by=1)
        START >> t >> END

    @graph
    def outer():
        i, j, n = inner(name="i"), inner(name="j"), turns()
        n["value"] >> PARENT["n"]
        START >> i >> j >> n >> END

    assert (await _run(outer))["n"] == 2


async def test_a_run_may_be_given_its_board():
    mine = Call(clock=Clock(turns=40))
    out = await ExecOp(counted, params={"a": None, "b": None}).run(
        {"a": "1", "b": "2"}, boards=[mine]
    )
    assert out["turns"] == 42 and mine.keys == ["1", "2"]
    with pytest.raises(TypeError, match="@board"):
        ExecOp(counted, params={"a": None, "b": None}).start({"a": "1", "b": "2"}, boards=[Clock()])
    with pytest.raises(TypeError, match="two Call"):
        ExecOp(counted, params={"a": None, "b": None}).start(
            {"a": "1", "b": "2"}, boards=[Call(), Call()]
        )


async def test_a_door_takes_the_board_and_stays_a_door():
    @reply(transient=True)
    def play(frame: int, b: Call) -> dict:
        b.clock.turns += 1
        return {"played": frame}

    @graph
    def g():
        p = play(frame=1)
        n = turns()
        n["value"] >> PARENT["n"]
        START >> p >> n >> END

    assert g()._ops["p"].kind == "reply" and g()._ops["n"].kind == "board"
    assert (await _run(g))["n"] == 1


async def test_a_block_class_is_given_the_board_as_an_input():
    from operonx.core.ops import BaseOp
    from operonx.core.utils.common import Param

    class Peek(BaseOp):
        type = "code"

        def __init__(self, inputs=None, **kwargs):
            super().__init__(**kwargs)
            self.inputs = self._merge_params({"b": Param()}, self._normalize_params(inputs))
            self.outputs = self._merge_params({"n": Param()}, {})
            self._set_core(self._peek)

        async def _peek(self, b=None):
            return {"n": b.clock.turns}

    @graph
    def g():
        t = next_turn(by=3)
        p = Peek(name="p", inputs={"b": Call})
        p["n"] >> PARENT["n"]
        START >> t >> p >> END

    assert (await _run(g))["n"] == 3


def test_a_speech_block_of_a_project_may_take_the_board():
    from operonx.core.utils.common import Param
    from operonx.providers.ops.speech import SpeechOp

    class Ear(SpeechOp):
        __slots__ = []

        @classmethod
        def static_ports(cls, verb=None):
            ports = super().static_ports(verb)
            ports["in"]["board"] = Param(default=None)
            return ports

    @graph
    def g(audio):
        s = Ear.of(resource="speech:ear", verb="stt", audio=audio, board=Call)
        START >> s >> END

    assert "board" in g(audio=None)._ops["s"].inputs
    with pytest.raises(TypeError, match="board= is for vad"):
        SpeechOp(resource="speech:ear", verb="stt", board=Call)


def test_a_board_is_refused_where_it_cannot_be():
    @transform
    def pure(x: int, call: Call) -> dict:
        return {"x": x}

    @check
    def ok(x: int, call: Call) -> bool:
        return True

    @graph
    def held(call: Call):
        START >> END

    @op
    def maybe(call: Call | None) -> dict:
        return {}

    with operonx.GraphOp(name="g"):
        with pytest.raises(TypeError, match="answers from its inputs alone"):
            pure(x=1)
        with pytest.raises(TypeError, match="answers from its inputs alone"):
            ok(x=1)
        with pytest.raises(TypeError, match="class alone"):
            maybe()
        with pytest.raises(TypeError, match="it is not wired"):
            turns(c=Call())
        with pytest.raises(ValueError, match="never memoised"):
            next_turn(by=1, cache=True)
    with pytest.raises(TypeError, match="does not pass one on"):
        held()


def test_a_board_this_module_does_not_have_is_said():
    space = {"op": op}
    exec(
        "from __future__ import annotations\n@op\ndef f(call: Call) -> dict:\n    return {}\n",
        space,
    )
    with operonx.GraphOp(name="g"), pytest.raises(TypeError, match="TYPE_CHECKING"):
        space["f"]()


async def test_a_run_s_default_retry_does_not_change_a_board_twice():
    tries = []

    @op
    def flaky(call: Call) -> dict:
        tries.append(1)
        raise ConnectionError("down")

    @graph
    def g():
        f = flaky()
        START >> f >> END

    await ExecOp(g, retry=Retry(max_attempts=3, initial=0)).run({})
    assert len(tries) == 1

    @graph
    def asked():
        f = flaky(retry=Retry(max_attempts=3, initial=0))
        START >> f >> END

    await ExecOp(asked).run({})
    assert len(tries) == 4


def test_a_journal_is_refused(tmp_path):
    from operonx.durable import SqliteJournal

    with pytest.raises(ValueError, match="empty one"):
        ExecOp(counted, params={"a": None, "b": None}, journal=SqliteJournal(tmp_path / "j.db"))


# ─── in a lane ──────────────────────────────────────────────────────────


async def test_a_replaced_run_of_a_lane_keeps_what_it_wrote_on_the_board():
    """A cell is a draft until the run says something; a board is written at once."""

    @op
    async def events():
        for n in range(2):
            yield {"n": n}
            await asyncio.sleep(0.02)

    @op
    async def think(n: int, call: Call) -> dict:
        call.keys.append(n)
        await asyncio.sleep(0.05)
        return {"n": n}

    @graph(lane=True)
    def answer(n):
        t = think(n=n)
        START >> t >> END

    @graph
    def g():
        e = events()
        a = answer(n=e["n"])
        START >> e >> a >> END

    mine = Call()
    await ExecOp(g).run({}, boards=[mine])
    assert mine.keys == [0, 1]


# ─── the run's connection ───────────────────────────────────────────────


async def test_the_run_context_has_the_caller_s_connection():
    @op
    def who() -> dict:
        return {"c": run_context().connection}

    @graph
    def g():
        w = who()
        w["c"] >> PARENT["c"]
        START >> w >> END

    line = object()
    assert (await ExecOp(g).run({}, connection=line))["c"] is line
    assert (await ExecOp(g).run({})).get("c") is None


# ─── the picture ────────────────────────────────────────────────────────


def test_the_kind_is_listed():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "board"]
    assert kind["status"] == "built"
    assert "session" not in {k["name"] for k in blocks()["kinds"]}


IR_FLOW = """
from operonx import END, START, board, graph, op


@board
class Call:
    "One call."

    turns: list
    notes: list
    rate: int = 8000

    def add(self, text):
        self.turns.append(text)


def helper(call):
    call.rate = 1


@op
def turn(text: str, call: Call) -> dict:
    call.add(text)
    return {"n": len(call.turns)}


@op
def speak(text: str, call: Call) -> dict:
    helper(call)
    return {"said": text}


@graph
def talk(text):
    t = turn(text=text)
    s = speak(text=text)
    START >> t >> s >> END
"""


def test_the_ir_says_which_fields_a_block_touches(tmp_path):
    import sys

    from operonx.ir.extract import extract_project
    from operonx.ir.manifest import Manifest

    module = f"board_ir_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{module}.py").write_text(IR_FLOW, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        f'[project]\nname="d"\n[[graph]]\nname="talk"\nentry="{module}:talk"\n', encoding="utf-8"
    )
    try:
        ir = extract_project(Manifest.load(tmp_path))
    finally:
        sys.modules.pop(module, None)
    nodes = {n["name"]: n for g in ir["graphs"] for n in g["nodes"]}
    t, s = nodes["t"], nodes["s"]
    assert t["block_kind"] == s["block_kind"] == "board"
    held = {"name": "Call", "description": "One call."}
    assert t["boards"] == [{**held, "fields": ["turns"], "all": True}]
    assert s["boards"] == [{**held, "fields": [], "all": False}]
    (bound,) = [i for i in t["inputs"] if i["name"] == "call"]
    assert bound["binding"] == {"kind": "board", "board": "Call"}
