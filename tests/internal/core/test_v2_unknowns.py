"""What the projects' rewrites lean on, checked (V2_SYSTEM_PLAN.md §13.2, "verified, not built").

Each test answers one question the rewrites asked of the library:

- an op that is both the next op after a block and its ``on_error`` handler: runs once when
  the block ends, either way (success: the block's outputs, ``error`` None; failure: the
  outputs None, ``error`` set);
- one handler on several blocks: runs for the first of them to fail;
- several nodes wired to ``END``: their outputs are merged into the reply, a key two of them
  give becomes the list of both;
- a block after ``END``: finishes before the run returns; its failure is in ``$errors``;
- ``map_`` over a ``@graph`` with ``on_item_failed="fail"``: the map fails, naming the first
  item; a map node in a replay is stubbed by the ops inside it (a core set on the map node
  itself is not consulted, as on any graph);
- a build parameter passed down three graph levels: each level gets it, the shape follows it
  (and lint B6 is quiet on it: ``tests/internal/lint/test_blocks.py``).
"""

from __future__ import annotations

import asyncio

import pytest

from operonx import END, PARENT, START, ExecOp, graph, op
from operonx.core.ops.flow.map_op import map_

pytestmark = pytest.mark.unit

SEEN: list = []


async def _run(g, errors="record", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


def _errors(out) -> dict:
    return {name: (e["type"], e["failed"]) for name, e in (out.get("$errors") or {}).items()}


@op
def maybe_fail(x: int) -> dict:
    if x < 0:
        raise ValueError("negative")
    return {"y": x * 2}


@op
def handle(error: str = None, op: str = None, y: int = None) -> dict:
    SEEN.append((op, error))
    return {"handled": op, "y": y}


# ── an op after a block and its handler at once ─────────────────────────


def _both(handler_first: bool):
    @graph
    def both(x: int):
        a = maybe_fail(x=x, name="a")
        h = handle(y=a["y"], name="h")
        if handler_first:
            a.on_error(h)
            a >> h
        else:
            a >> h
            a.on_error(h)
        h["handled"] >> PARENT["handled"]
        h["y"] >> PARENT["y"]
        START >> a
        h >> END

    return both


@pytest.mark.parametrize("handler_first", [False, True])
async def test_one_op_as_the_next_and_the_handler_of_a_block_runs_once_on_success(
    handler_first,
):
    SEEN.clear()
    out = await _run(_both(handler_first), x=2)
    assert SEEN == [(None, None)]  # once; `error` is None
    assert out["y"] == 4  # it read the block's outputs
    assert not _errors(out)


@pytest.mark.parametrize("handler_first", [False, True])
async def test_one_op_as_the_next_and_the_handler_of_a_block_runs_once_on_failure(
    handler_first,
):
    SEEN.clear()
    out = await _run(_both(handler_first), x=-1)
    assert len(SEEN) == 1
    op_name, error = SEEN[0]
    assert op_name.endswith("a") and "negative" in error  # `error` is set
    assert out["y"] is None  # the block's outputs are None
    assert out["handled"] == op_name


def test_one_op_as_the_next_and_the_handler_keeps_both_edges_in_the_graph():
    g = ExecOp(_both(False), params={"x": None}).graph
    edges = [(e["from"], e["to"], e.get("kind")) for e in g.serialize()["edges"]]
    assert ("a", "h", None) in edges and ("a", "h", "error") in edges


async def test_the_form_that_runs_an_op_after_a_block_either_way():
    """The longer form, still taken: a handler of its own, merged with the block."""

    @op
    def sorry(error: str = None) -> dict:
        return {"said": f"sorry: {error}"}

    @op
    def reply(y: int = None, said: str = None) -> dict:
        return {"reply": said or y}

    @graph
    def either(x: int):
        a = maybe_fail(x=x)
        s = sorry()
        r = reply(y=a["y"], said=s["said"])
        a.on_error(s)
        [a, s] >> r
        r["reply"] >> PARENT["reply"]
        START >> a
        r >> END

    assert (await _run(either, x=2))["reply"] == 4
    assert (await _run(either, x=-1))["reply"] == "sorry: ValueError: negative"


# ── one handler on several blocks ───────────────────────────────────────


@op
def fail_a(x: int) -> dict:
    raise ValueError("a")


@op
def fail_b(x: int) -> dict:
    raise KeyError("b")


@op
def ok_b(x: int) -> dict:
    return {"b": x}


@pytest.mark.parametrize("b_fails", [False, True])
async def test_one_handler_on_several_blocks_runs_for_the_first_to_fail(b_fails):
    @graph
    def shared(x: int):
        a = fail_a(x=x, name="a")
        b = (fail_b if b_fails else ok_b)(x=x, name="b")
        h = handle(name="h")
        a.on_error(h)
        b.on_error(h)
        h["handled"] >> PARENT["handled"]
        START >> [a, b]
        h >> END

    SEEN.clear()
    out = await _run(shared, x=1)
    assert len(SEEN) == 1  # once, not once per failure, and not only when all failed
    assert out["handled"] in ("shared.a", "shared.b") and out["handled"] == SEEN[0][0]
    failed = {"shared.a", "shared.b"} if b_fails else {"shared.a"}
    assert set(_errors(out)) == failed  # every failure is still recorded


# ── several nodes wired to END ──────────────────────────────────────────


@op
def one(x: int) -> dict:
    return {"a": x, "same": "one"}


@op
def two(x: int) -> dict:
    return {"b": x + 1, "same": "two"}


async def test_several_nodes_to_end_merge_into_the_reply():
    @graph
    def ends(x: int):
        p = one(x=x)
        q = two(x=x)
        START >> [p, q] >> END

    out = await _run(ends, errors="raise", x=1)
    assert (out["a"], out["b"]) == (1, 2)  # each one's keys
    assert sorted(out["same"]) == ["one", "two"]  # a key both give: the list of both


# ── a block after END ───────────────────────────────────────────────────


async def test_a_block_after_end_finishes_before_the_run_returns_and_its_failure_is_recorded():
    @op
    async def late(x: int = 0) -> dict:
        SEEN.append("late started")
        await asyncio.sleep(0.05)
        SEEN.append("late ended")
        raise RuntimeError("late failed")

    @graph
    def with_final(x: int):
        p = one(x=x)
        START >> p >> END
        END >> late(x=x)

    SEEN.clear()
    out = await _run(with_final, x=1)
    assert SEEN == ["late started", "late ended"]  # done when invoke returns
    assert (out["a"], out["same"]) == (1, "one")  # the reply is the graph's, untouched
    assert _errors(out) == {"with_final.late": ("RuntimeError", "internal")}


# ── map_ over a graph ───────────────────────────────────────────────────


@graph
def item(n: int):
    m = maybe_fail(x=n)
    m["y"] >> PARENT["y"]
    START >> m >> END


@graph
def mapped(ns: list):
    m = map_(item, over=PARENT["ns"], on_item_failed="fail")
    m["results"] >> PARENT["results"]
    m["failures"] >> PARENT["failures"]
    START >> m >> END


async def test_map_over_a_graph_with_on_item_failed_fail():
    out = await _run(mapped, ns=[1, 2])
    assert (out["results"], out["failures"]) == ([{"y": 2}, {"y": 4}], [])
    out = await _run(mapped, ns=[1, -1, 3])
    assert "results" not in out  # the map failed: no results
    errors = _errors(out)
    assert errors["mapped.m"] == ("RuntimeError", "internal")
    assert errors["mapped.m.item.m"] == ("ValueError", "internal")  # the item's own failure


def _walk(g, prefix=""):
    """``(full name, op)`` of every op, into subgraphs: qc-snatcher's replay walk."""
    for name, node in (getattr(g, "_ops", None) or {}).items():
        yield f"{prefix}{name}", node
        yield from _walk(node, f"{prefix}{name}.")


async def test_a_map_node_in_a_replay_is_stubbed_by_the_ops_inside_it():
    """A replay (qc-snatcher's harness) walks ``_ops`` into subgraphs and sets each recorded
    op's core. A map is a graph: its item ops are reached and answered, each item in turn.
    A core set on the map node itself is not consulted, as on any graph."""
    g = ExecOp(mapped, params={"ns": None}, errors="record")
    ops = dict(_walk(g.graph))
    assert sorted(ops) == ["m", "m.item", "m.item.m"]
    ops["m.item.m"]._set_core(lambda x=None: {"y": f"recorded {x}"})
    ops["m"]._set_core(lambda **_inputs: {"results": ["never"], "failures": []})
    out = await g.invoke({"ns": [1, -1]})
    assert (out["results"], out["failures"]) == ([{"y": "recorded 1"}, {"y": "recorded -1"}], [])
    assert _errors(out) == {}  # the failing item ran the stub, not its code


# ── a build parameter three levels down ─────────────────────────────────


@op
def loud(text: str = "") -> dict:
    return {"text": text.upper()}


@op
def quiet(text: str = "") -> dict:
    return {"text": text.lower()}


@graph
def low(text: str, mode: str = "loud"):
    t = loud(text=text) if mode == "loud" else quiet(text=text)
    t["text"] >> PARENT["text"]
    START >> t >> END


@graph
def mid(text: str, mode: str = "loud"):
    m = low(text=text, mode=mode)
    m["text"] >> PARENT["text"]
    START >> m >> END


@graph
def top(text: str, mode: str = "loud"):
    m = mid(text=text, mode=mode)
    m["text"] >> PARENT["text"]
    START >> m >> END


@pytest.mark.parametrize("mode, said", [("loud", "HI THERE"), ("quiet", "hi there")])
async def test_a_build_parameter_reaches_three_levels_down(mode, said):
    g = ExecOp(top, params={"text": None, "mode": mode})
    assert (await g.invoke({"text": "Hi There"}))["text"] == said
