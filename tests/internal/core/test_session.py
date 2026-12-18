"""The ``session`` block (``docs/V2_BLOCK_CONTRACTS.md``, ``session``): state shared by the blocks
of one run and gone when it ends.

Its operations (``@CALL.reads`` / ``@CALL.writes``) are nodes of kind ``session``; a block that
declares ``session=CALL`` gets the run's live object by reference, with no node added.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import List

import pytest

from operonx import END, PARENT, START, ExecOp, Retry, Session, Timeout, graph, op, reply, transform
from operonx.cli.blocks import blocks
from operonx.core.ops import GraphOp
from operonx.sessions import SessionOp

pytestmark = pytest.mark.unit


@dataclass
class Counter:
    n: int = 0


@dataclass
class Seen:
    items: List[str] = field(default_factory=list)


TALLY = Session("t5b_tally", "What one run counted.", fields={"counter": Counter, "seen": Seen})


@TALLY.writes
def bump(s, by: int = 1) -> int:
    """Count ``by`` more; the count."""
    s.counter.n += by
    return s.counter.n


@TALLY.reads
def count(s) -> int:
    """The count so far."""
    return s.counter.n


@TALLY.writes(idempotent=True)
def reset(s) -> None:
    s.counter.n = 0


@TALLY.writes
async def slow_bump(s) -> int:
    await asyncio.sleep(1.0)
    return 0


@TALLY.writes
def broken(s) -> int:
    raise RuntimeError("a bug in the operation")


@op(session=TALLY)
def note(word: str, session) -> dict:
    """A block that holds the session by reference."""
    session.seen.items.append(word)
    return {"n": len(session.seen.items)}


async def _run(g, errors="raise", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


# ─── the contract ───────────────────────────────────────────────────────


def test_an_operation_is_a_session_node_with_its_ports():
    with GraphOp(name="g"):
        b = bump(by=2)
        c = count()
    assert isinstance(b, SessionOp) and isinstance(c, SessionOp)
    assert (b.kind, b.verb, c.kind, c.verb) == ("session", "set", "session", "get")
    assert list(b.inputs) == ["by"] and not b.inputs["by"].required  # the live object is not a port
    assert list(c.inputs) == [] and list(c.outputs) == ["value"]
    assert b.outputs["value"].type is int and b.description == "Count ``by`` more; the count."
    assert b.operation == {
        "session": "t5b_tally",
        "name": "bump",
        "verb": "set",
        "idempotent": False,
        "parameters": [{"name": "by", "type": "int", "required": False}],
        "returns": "int",
    }


@TALLY.writes
async def claim(s, word: str = "") -> dict:
    """Count a word; the count and whether it was the first."""
    s.counter.n += 1
    s.seen.items.append(word)
    if s.counter.n == 1:
        return {"n": s.counter.n, "first": True}
    return {"n": s.counter.n, "first": False}


@TALLY.reads
def peek(s) -> dict:
    if s.counter.n:
        return {"n": s.counter.n}
    return {"n": 0, "empty": True}


async def test_an_operation_that_returns_dict_literals_gives_named_outputs():
    """As a store operation: every return a dict literal with constant keys gives those keys
    as outputs; any other return gives ``value``."""

    @graph
    def twice(word):
        a = claim(word=word, name="a")
        b = claim(word=word, name="b")
        p = peek(name="p")
        a["n"] >> PARENT["a_n"]
        b["first"] >> PARENT["b_first"]
        p["empty"] >> PARENT["empty"]
        START >> a >> b >> p >> END

    with GraphOp(name="g"):
        c, p = claim(), peek()
    assert sorted(c.outputs) == ["first", "n"] and sorted(p.outputs) == ["empty", "n"]
    with GraphOp(name="g2"):
        assert list(bump().outputs) == ["value"]
    out = await _run(twice, word="hi")
    assert (out["a_n"], out["b_first"], out.get("empty")) == (1, False, None)


async def test_a_block_class_given_the_session_as_an_input_holds_it_by_reference():
    """``inputs={"session": TALLY}`` on a block class: the run's live object, as
    ``session=TALLY`` gives a function block (no node added)."""
    from operonx.core.ops import BaseOp
    from operonx.core.utils.common import Param

    class Peek(BaseOp):
        type = "code"

        def __init__(self, inputs=None, **kwargs):
            super().__init__(**kwargs)
            self.inputs = self._merge_params({"session": Param()}, self._normalize_params(inputs))
            self.outputs = self._merge_params({"n": Param()}, {})
            self._set_core(self._peek)

        async def _peek(self, session=None):
            return {"n": session.counter.n}

    @graph
    def counted():
        b = bump(by=3)
        p = Peek(name="p", inputs={"session": TALLY})
        p["n"] >> PARENT["n"]
        START >> b >> p >> END

    assert (await _run(counted))["n"] == 3


def test_a_write_is_never_retried_unless_idempotent_and_nothing_is_memoised():
    with GraphOp(name="g"):
        b = bump()
        r = reset(retry=Retry(max_attempts=2))
        c = count(retry=Retry(max_attempts=3))
        with pytest.raises(ValueError, match="never retried"):
            bump(retry=Retry())
        with pytest.raises(ValueError, match="never memoised"):
            count(cache=True)
    assert b._retry_off and r._policy.retry.max_attempts == 2
    assert c._policy.retry.max_attempts == 3


def test_a_session_is_declared_with_its_fields():
    with pytest.raises(TypeError, match="fields="):
        Session("t5b_bad", fields={})
    with pytest.raises(TypeError, match="no arguments"):
        Session("t5b_bad", fields={"x": 3})
    with pytest.raises(TypeError, match="first parameter"):

        @TALLY.reads
        def nothing() -> int:
            return 1


def test_session_is_refused_where_a_block_must_not_read_it():
    with pytest.raises(TypeError, match="parameter `session`"):

        @op(session=TALLY)
        def no_param(x: int) -> dict:
            return {"x": x}

    with pytest.raises(TypeError, match="session"):

        @transform(session=TALLY)
        def pure(x: int, session) -> dict:
            return {"x": x}


# ─── one live object per run ────────────────────────────────────────────


@graph
def tally(first: str, second: str):
    a = note(word=first)
    b = bump(by=5)
    c = note(word=second)
    n = count()
    n["value"] >> PARENT["count"]
    c["n"] >> PARENT["notes"]
    START >> a >> b >> c >> n >> END


async def test_the_blocks_of_a_run_share_one_live_object_and_each_run_has_its_own():
    first = await _run(tally, first="a", second="b")
    second = await _run(tally, first="c", second="d")
    assert (first["count"], first["notes"]) == (5, 2)
    assert (second["count"], second["notes"]) == (5, 2)  # a run starts with a fresh session


@graph
def inner(word: str):
    n = note(word=word)
    b = bump()
    START >> n >> b >> END


@graph
def outer(word: str):
    i = inner(word=word)
    j = inner(word=word)
    c = count()
    c["value"] >> PARENT["count"]
    START >> i >> j >> c >> END


async def test_a_held_graph_shares_the_run_s_session():
    assert (await _run(outer, word="x"))["count"] == 2


async def test_session_given_where_the_block_is_called():
    @op
    def plain(word: str, session=None) -> dict:
        session.seen.items.append(word)
        return {"n": len(session.seen.items)}

    @graph
    def g(word: str):
        a = plain(word=word, session=TALLY)
        b = plain(word=word, session=TALLY)
        b["n"] >> PARENT["n"]
        START >> a >> b >> END

    assert (await _run(g, word="w"))["n"] == 2


async def test_outside_a_graph_an_operation_runs_on_the_live_object_given():
    live = TALLY._new()
    assert bump(live, by=3) == 3 and count(live) == 3
    with pytest.raises(TypeError, match="lives in a run"):
        count()


# ─── failing ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("which,expected", [("broken", "internal"), ("slow", "timeout")])
async def test_each_failure_type_on_the_error_edge(which, expected):
    seen = []

    @op
    def handler(failed: dict = None):
        seen.append(failed)
        return {"ok": True}

    @graph
    def g():
        if which == "broken":
            s = broken()
        else:
            s = slow_bump(timeout=Timeout(run=0.05))
        s.on_error(handler())
        START >> s >> END

    await _run(g)
    assert [(f["type"], f["kind"], f["block"]) for f in seen] == [(expected, "session", "s")]


# ─── the hot path: a reference, nothing more ───────────────────────────


@op
def frames(n: int):
    for i in range(n):
        yield {"frame": i}


@reply(transient=True, session=TALLY)
def play(frame: int, session) -> dict:
    session.counter.n += 1
    return {"played": frame}


@graph
def stream(n: int):
    f = frames(n=n)
    p = play(frame=f["frame"])
    c = count()
    c["value"] >> PARENT["count"]
    START >> f >> p
    p >> c >> END


async def test_a_hot_block_holds_the_session_by_reference():
    built = stream(n=1)
    assert sorted(o.kind for o in built._ops.values() if o.kind) == [
        "reply", "session", "transform",
    ]  # fmt: skip
    # `count` follows each frame; every frame bumped the one live object of the run
    counts = (await _run(stream, n=500))["count"]
    assert (len(counts), max(counts)) == (500, 500)


# ─── operonx blocks --json, and the IR ─────────────────────────────────


def test_the_session_kind_is_built_and_lists_its_class():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "session"]
    assert kind["status"] == "built"
    assert [c["name"] for c in kind["classes"]] == ["operonx.sessions.SessionOp"]
    assert kind["classes"][0]["ports"] is None  # an operation's ports are its own


IR_FLOW = """
from operonx import END, START, Session, graph, op

CALL = Session("t5b_ir_call", "One call.", fields={"turns": list})


@CALL.writes
def turn(s, text: str) -> int:
    s.turns.append(text)
    return len(s.turns)


@op(session=CALL)
def speak(text: str, session) -> dict:
    return {"said": text}


@graph
def call(text):
    t = turn(text=text)
    s = speak(text=text)
    START >> t >> s >> END
"""


def test_the_ir_shows_the_session_of_each_block(tmp_path):
    import sys

    from operonx.ir.extract import extract_project
    from operonx.ir.manifest import Manifest

    module = f"t5b_ir_session_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{module}.py").write_text(IR_FLOW, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        f'[project]\nname="d"\n[[graph]]\nname="call"\nentry="{module}:call"\n', encoding="utf-8"
    )
    try:
        ir = extract_project(Manifest.load(tmp_path))
    finally:
        sys.modules.pop(module, None)
    nodes = {n["name"]: n for g in ir["graphs"] for n in g["nodes"]}
    t, s = nodes["t"], nodes["s"]
    assert (t["block_kind"], t["verb"], t["session"]) == ("session", "set", "t5b_ir_call")
    assert t["operation"]["name"] == "turn" and t["operation"]["session"] == "t5b_ir_call"
    assert (s["block_kind"], s["session"]) == ("transform", "t5b_ir_call")
    (bound,) = [i for i in s["inputs"] if i["name"] == "session"]
    assert bound["binding"] == {"kind": "session", "session": "t5b_ir_call"}
