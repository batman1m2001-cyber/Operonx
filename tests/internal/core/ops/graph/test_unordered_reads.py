"""A read of another op's output needs an edge that makes the producer run first.

``s = slow(y=f["y"])`` reads ``f`` but orders nothing. With no ``f >> s``
both may start together: ``s`` got ``f``'s value when ``f`` happened to be
fast, and a missing argument (or its default) when it was not — the same
graph passing or failing on timing alone. A reviewer hit it with a retried
``f``: three attempts made ``f`` slow enough to lose the race.
"""

import asyncio
import operator

import pytest

from operonx import END, PARENT, START, ExecOp, board, graph, op
from operonx.core.ops import if_
from operonx.core.ops.graph.validation import GraphValidationError


@op
async def make(x: int) -> dict:
    await asyncio.sleep(0.03)
    return {"y": x + 1}


@op
async def use(y: int) -> dict:
    return {"z": y}


@graph
def g(x):
    f = make(x=x)
    s = use(y=f["y"])
    return s  # no edges: f and s both start as entries


def test_build_rejects_a_read_nothing_orders():
    with pytest.raises(GraphValidationError) as caught:
        ExecOp(g, params={"x": None})
    text = str(caught.value)
    assert "op 's' reads 'f'['y']" in text
    assert "START >> f >> s" in text
    assert "PARENT.declare(y=None)" in text  # the way to read whatever is there


@graph
def read_beside_producer(x):
    f = make(x=x)
    s = use(y=f["y"])
    START >> [f, s]
    [f, s] >> END


def test_a_read_beside_the_producer_is_rejected():
    with pytest.raises(GraphValidationError, match="nothing makes 'f' run first"):
        ExecOp(read_beside_producer, params={"x": None})


@graph
def push_form(x):
    f = make(x=x)
    s = use()
    f["y"] >> s["y"]
    START >> [f, s]
    [f, s] >> END


def test_the_push_form_is_checked_too():
    with pytest.raises(GraphValidationError, match="op 's' is fed 'f'\\['y'\\]"):
        ExecOp(push_form, params={"x": None})


@graph
def ordered_reads(x):
    f = make(x=x)
    s = use(y=f["y"])
    START >> f >> s >> END


async def test_ordered_reads_build_and_run():
    assert (await ExecOp(ordered_reads, params={"x": None}).run({"x": 1}))["z"] == 2


@op
async def cached() -> dict:
    return {"answer": "cached"}


@op
async def computed() -> dict:
    await asyncio.sleep(0.05)
    return {"answer": "computed"}


@op
def reply(a: str = None, b: str = None) -> dict:
    return {"text": a or b}


@op
def check(n: int) -> dict:
    return {"big": n > 10}


@op
def label(n: int) -> dict:
    return {"label": f"n={n}"}


@op
async def flaky(x: int) -> dict:
    raise ConnectionError("down")


@op
def note(error: str, last: str = None) -> dict:
    return {"noted": f"{error} / {last}"}


@op
def step(n: int) -> dict:
    return {"n": n + 1, "done": n + 1 >= 3}


@op
def after_loop(n: int) -> dict:
    return {"final": n}


@board
class Tag:
    tag: str


@op
def from_parent_and_board(x: int, held: Tag) -> dict:
    return {"out": f"{x}:{held.tag}"}


@graph
def race():
    c, s = cached(), computed()
    r = reply(a=c["answer"], b=s["answer"])
    START >> [c, s]
    c >> ~r
    s >> ~r
    r >> END


@graph
def branchy(n):
    c = check(n=n)
    b, s = label(n=n), label(n=n)
    r = reply(a=b["label"], b=s["label"])
    START >> c >> if_(c["big"] == True, b).else_(s)  # noqa: E712
    [b, s] >> r >> END


@graph
def handled(x):
    f = flaky(x=x)
    n = note(last=f.get("error"))
    START >> f >> END
    f.on_error(n)
    n >> END


@graph
def looped():
    PARENT.declare(n=0, total=[], reducers={"total": operator.add})
    s = step(n=PARENT["n"])
    s["n"] >> PARENT["n"]
    a = after_loop(n=PARENT["n"])
    START >> s >> if_(s["done"] == True, a).else_(s)  # noqa: E712
    a >> END


@graph
def inputs(x):
    o = from_parent_and_board(x=x)
    START >> o >> END


async def test_every_ordered_shape_builds():
    """Soft edges, branch arms, error edges, loops, PARENT reads and a board."""

    assert (await ExecOp(race).run({}))["text"] == "cached"
    assert (await ExecOp(branchy, params={"n": None}).run({"n": 30}))["text"] == "n=30"
    assert "ConnectionError" in (await ExecOp(handled, params={"x": None}).run({"x": 1}))["noted"]
    assert (await ExecOp(looped).run({}))["final"] == 3
    out = await ExecOp(inputs, params={"x": None}).run({"x": 4}, boards=[Tag(tag="t")])
    assert out["out"] == "4:t"


@op
def lonely() -> dict:
    return {"v": 1}


@op
def other() -> dict:
    return {"w": 2}


@graph
def edgeless_op():
    lonely()
    other()


def test_an_op_with_no_edges_is_said_to_run():
    """The build said such an op 'will never be executed'; it runs, as an entry."""

    built = edgeless_op()
    built.build()
    messages = [i.message for i in built.validate().issues]
    assert any("runs as an entry of the graph" in m for m in messages), messages
    assert not any("never be executed" in m for m in messages)


@op
def may_fail(x: int) -> dict:
    raise RuntimeError("down")


@op
def noted(failed: dict) -> dict:
    return {"err": failed["message"]}


@op
def after(y: int = None, err: str = None) -> dict:
    return {"row": [y, err]}


@graph
def handler_read_unordered(x):
    f = may_fail(x=x)
    h = noted()
    f.on_error(h)
    a = after(y=f["y"], err=h["err"])
    START >> f >> a >> END


@graph
def handler_read_ordered(x):
    f = may_fail(x=x)
    h = noted()
    f.on_error(h)
    a = after(y=f["y"], err=h["err"])
    START >> f >> a >> END
    h >> a


async def test_a_handlers_value_is_read_through_an_edge_not_a_cell():
    """Round r4: the cell the general message offers leaves the reader unrun when the
    block failed (what comes after a failed block does not run); for a handler the
    message names the edge only, and that form runs after whichever ran."""
    with pytest.raises(GraphValidationError) as caught:
        ExecOp(handler_read_unordered, params={"x": None})
    text = str(caught.value)
    assert "'h' handles the failure of 'f': draw h >> a too" in text
    assert "PARENT.declare" not in text
    out = await ExecOp(handler_read_ordered, params={"x": None}).run({"x": 1})
    assert out["row"] == [None, "RuntimeError: down"]


# -- a cell only a handler writes, read where the handled block's failure never reaches --


@op
def need(x: int) -> dict:
    return {"yes": x > 0}


@op
def soften(x: int) -> dict:
    if x == 2:
        raise RuntimeError("model down")
    return {"text": f"soft {x}"}


@op
def finish(text: str = None, err: str = None) -> dict:
    return {"row": [text, err]}


@graph
def handler_cell(x):
    """Round r4, milestone 3: the handler's value through a declared cell."""
    n = need(x=x)
    s = soften(x=x)
    PARENT.declare(err=None)
    h = noted()
    s.on_error(h)
    h["err"] >> PARENT["err"]
    route = if_(n["yes"] == True, s).build()  # noqa: E712
    fin = finish(text=route.join("text", default=None), err=PARENT["err"])
    START >> n >> route >> fin >> END


@graph
def handler_edge(x):
    """The form the message names: the handler's edge into the reader."""
    n = need(x=x)
    s = soften(x=x)
    h = noted()
    s.on_error(h)
    route = if_(n["yes"] == True, s).build()  # noqa: E712
    fin = finish(text=route.join("text", default=None), err=h["err"])
    START >> n >> route >> fin >> END
    h >> fin


async def test_a_cell_only_a_handler_writes_read_after_the_handled_block_is_refused():
    """``fin`` comes after ``s``: when ``s`` fails it does not run, when ``s`` succeeds
    ``h`` does not; refused at ``fin``'s line, naming the edge."""
    with pytest.raises(GraphValidationError) as caught:
        ExecOp(handler_cell, params={"x": None})
    issue = caught.value.result.errors[0]
    assert issue.category == "Handler value never read"
    assert issue.op_name == "fin"
    assert issue.file == __file__
    import inspect

    lines, first = inspect.getsourcelines(handler_cell.__wrapped__)
    assert lines[issue.line - first].strip().startswith("fin = finish("), issue.line
    assert "only 'h' writes" in issue.message
    assert "Draw h >> fin, read h['err'] in 'fin'" in issue.message
    engine = ExecOp(handler_edge, params={"x": None})
    assert (await engine.run({"x": 2}))["row"] == [None, "RuntimeError: model down"]
    assert (await engine.run({"x": 1}))["row"] == ["soft 1", None]
    assert (await engine.run({"x": 0}))["row"] == [None, None]


@op
def also_writes(x: int) -> dict:
    return {"err": None}


@graph
def handler_cell_shared(x):
    """Another op writes the cell too: a reader may see its value, not reported."""
    s = soften(x=x)
    PARENT.declare(err=None, allow_race=True)
    h = noted()
    s.on_error(h)
    h["err"] >> PARENT["err"]
    o = also_writes(x=x)
    o["err"] >> PARENT["err"]
    fin = finish(text=s["text"], err=PARENT["err"])
    START >> o >> s >> fin >> END


@graph
def handler_cell_after_handler(x):
    """The reader comes after the handler too: it runs when ``s`` failed."""
    s = soften(x=x)
    PARENT.declare(err=None)
    h = noted()
    s.on_error(h)
    h["err"] >> PARENT["err"]
    fin = finish(text=s["text"], err=PARENT["err"])
    START >> s >> fin >> END
    h >> fin


@graph
def handler_cell_out(x):
    """The handler's cell is only the graph's output: nothing reads it inside."""
    s = soften(x=x)
    PARENT.declare(err=None)
    h = noted()
    s.on_error(h)
    h["err"] >> PARENT["err"]
    START >> s >> END


def test_a_handler_cell_another_writes_or_a_reader_after_the_handler_reads_builds():
    for g in (handler_cell_shared, handler_cell_after_handler, handler_cell_out):
        ExecOp(g, params={"x": None})
