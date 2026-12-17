"""The branch join: ``routed.join("name")`` (operonx 2, step 4).

``docs/V2_BLOCK_CONTRACTS.md``, ``branch``: the join gives one value, the output of
the arm that ran. It is a hidden node added when the graph is built; an arm that
does nothing needs no node, and the join gives its default there. A block that
reads the join runs after it, with no edge written.
"""

from __future__ import annotations

import pytest

from operonx import END, PARENT, START, ExecOp, graph, op
from operonx.core.ops import if_

pytestmark = pytest.mark.unit

RAN: list = []


@op
def double(x: int):
    RAN.append("double")
    return {"y": x * 2}


@op
def triple(x: int):
    RAN.append("triple")
    return {"y": x * 3}


@op
def negate(x: int):
    RAN.append("negate")
    return {"y": -x}


@op
def plus_one(y: int):
    RAN.append("plus_one")
    return {"y": y + 1}


@op
def show(y: int = None):
    RAN.append("show")
    return {"z": y}


async def _run(g, **inputs):
    RAN.clear()
    return await ExecOp(g, params={k: None for k in inputs}, errors="raise").invoke(inputs)


@graph
def two_arms(x: int):
    d = double(x=x)
    t = triple(x=x)
    routed = if_(PARENT["x"] > 10, d).else_(t)
    s = show(y=routed.join("y"))
    s["z"] >> PARENT["z"]
    START >> routed
    s >> END


async def test_two_arms_joined_give_the_arm_that_ran():
    assert (await _run(two_arms, x=20))["z"] == 40
    assert RAN == ["double", "show"]
    assert (await _run(two_arms, x=2))["z"] == 6
    assert RAN == ["triple", "show"]


@graph
def three_arms(x: int):
    d = double(x=x)
    t = triple(x=x)
    n = negate(x=x)
    p = plus_one(y=t["y"])  # an arm of two ops: the last one gives the value
    routed = if_(PARENT["x"] > 10, d).if_(PARENT["x"] > 5, t).else_(n)
    t >> p
    s = show(y=routed.join("y"))
    s["z"] >> PARENT["z"]
    START >> routed
    s >> END


@pytest.mark.parametrize("x, z, ran", [(20, 40, "double"), (7, 22, "plus_one"), (1, -1, "negate")])
async def test_three_arms_joined(x, z, ran):
    assert (await _run(three_arms, x=x))["z"] == z
    assert RAN[-2:] == [ran, "show"] and RAN.count("show") == 1


@graph
def nothing_arm(x: int):
    d = double(x=x)
    routed = if_(PARENT["x"] > 10, d).build()  # no else: that arm does nothing
    s = show(y=routed.join("y", default=0))
    s["z"] >> PARENT["z"]
    START >> routed
    s >> END


async def test_an_arm_that_does_nothing_gives_the_default():
    assert (await _run(nothing_arm, x=20))["z"] == 40
    assert RAN == ["double", "show"]
    assert (await _run(nothing_arm, x=3))["z"] == 0
    assert RAN == ["show"]


@graph
def default_from_a_ref(x: int):
    d = double(x=x)
    routed = if_(PARENT["x"] > 10, d).build()
    s = show(y=routed.join("y", default=PARENT["x"]))
    s["z"] >> PARENT["z"]
    START >> routed
    s >> END


async def test_the_default_may_be_a_ref():
    assert (await _run(default_from_a_ref, x=20))["z"] == 40
    assert (await _run(default_from_a_ref, x=3))["z"] == 3


@graph
def used_twice(x: int):
    d = double(x=x)
    t = triple(x=x)
    routed = if_(PARENT["x"] > 10, d).else_(t)
    y = routed.join("y")
    first = show(y=y)
    second = plus_one(y=y)
    total = add(a=first["z"], b=second["y"])
    total["s"] >> PARENT["s"]
    START >> routed
    [first, second] >> total >> END


@op
def add(a: int, b: int):
    return {"s": a + b}


async def test_the_join_is_used_by_blocks_after_it_with_no_edge_written():
    # 2*20 + (2*20 + 1)
    assert (await _run(used_twice, x=20))["s"] == 81
    assert RAN.count("show") == 1 and RAN.count("plus_one") == 1
    assert (await _run(used_twice, x=1))["s"] == 3 + 4


@graph
def nested(x: int):
    d = double(x=x)
    t = triple(x=x)
    n = negate(x=x)
    inner = if_(PARENT["x"] > 5, t).else_(n)
    outer = if_(PARENT["x"] > 10, d).else_(inner)
    s = show(y=outer.join("y"))
    inner.join("y")  # the inner join is the last op of the outer arm
    s["z"] >> PARENT["z"]
    START >> outer
    s >> END


@pytest.mark.parametrize("x, z", [(20, 40), (7, 21), (1, -1)])
async def test_nested_branches_each_join(x, z):
    assert (await _run(nested, x=x))["z"] == z
    assert RAN.count("show") == 1


@graph
def nested_nothing(x: int):
    t = triple(x=x)
    inner = if_(PARENT["x"] > 5, t).build()
    inner.join("y", default=100)
    outer = if_(PARENT["x"] > 0, inner).build()
    s = show(y=outer.join("y", default=-100))
    s["z"] >> PARENT["z"]
    START >> outer
    s >> END


@pytest.mark.parametrize("x, z", [(7, 21), (3, 100), (-1, -100)])
async def test_nested_branches_with_arms_that_do_nothing(x, z):
    assert (await _run(nested_nothing, x=x))["z"] == z


@graph
def two_names(x: int):
    a = pair(x=x)
    b = pair_neg(x=x)
    routed = if_(PARENT["x"] > 0, a).else_(b)
    s = add(a=routed.join("p"), b=routed.join("q"))
    s["s"] >> PARENT["s"]
    START >> routed
    s >> END


@op
def pair(x: int):
    return {"p": x, "q": 10 * x}


@op
def pair_neg(x: int):
    return {"p": -x, "q": -10 * x}


async def test_two_outputs_of_one_branch_are_joined_by_one_node():
    assert (await _run(two_names, x=2))["s"] == 22
    assert (await _run(two_names, x=-2))["s"] == 22
    g = two_names(x=PARENT["x"])
    g.build()
    joins = [n for n, o in g._ops.items() if getattr(o, "hidden", None)]
    assert joins == ["routed__join"]


def test_an_arm_without_the_output_is_refused_when_the_graph_is_built():
    @op
    def other(x: int):
        return {"w": x}

    @graph
    def bad(x: int):
        d = double(x=x)
        o = other(x=x)
        routed = if_(PARENT["x"] > 1, d).else_(o)
        s = show(y=routed.join("y"))
        START >> routed
        s >> END

    with pytest.raises(ValueError, match="arm that starts at 'o' has no op with an output 'y'"):
        bad(x=PARENT["x"]).build()


def test_an_arm_to_end_cannot_join():
    @graph
    def bad(x: int):
        d = double(x=x)
        routed = if_(PARENT["x"] > 1, d).else_(END)
        s = show(y=routed.join("y"))
        START >> routed
        s >> END

    with pytest.raises(TypeError, match="goes to END"):
        bad(x=PARENT["x"]).build()


def test_join_outside_the_branch_graph_is_refused():
    holder = {}

    @graph
    def keep(x: int):
        d = double(x=x)
        holder["r"] = if_(PARENT["x"] > 1, d).build()
        START >> holder["r"]

    keep(x=PARENT["x"])
    with pytest.raises(TypeError, match="outside the graph"):
        holder["r"].join("y")


def test_a_branch_with_no_join_is_built_as_before():
    @graph
    def plain(x: int):
        d = double(x=x)
        t = triple(x=x)
        routed = if_(PARENT["x"] > 1, d).else_(t)
        s = show(y=d["y"])
        START >> routed
        d >> s
        t >> s
        s >> END

    g = plain(x=PARENT["x"])
    g.build()
    assert set(g._ops) == {"d", "t", "routed", "s"}
    assert g._ops["routed"].default == "t"


@op
def risky(x: int):
    RAN.append("risky")
    if x > 100:
        raise ValueError("too big")
    return {"y": x + 1}


@op
def told(failed: dict):
    RAN.append("told")
    return {"why": failed["type"]}


@op
def finish(y: int = None, why: str = None):
    RAN.append("finish")
    return {"y": (y, why)}


@graph
def handled_arm(x: int):
    r = risky(x=x)
    routed = if_(PARENT["x"] > 10, r).build()
    h = told()
    r.on_error(h)
    f = finish(y=routed.join("y", default=None), why=h["why"])
    f["y"] >> PARENT["y"]
    START >> routed >> f >> END
    h >> f


async def test_an_arm_whose_handler_leads_past_the_join_ends_at_its_own_op():
    """The block after the join also gives ``y``; the handler's edge reaches it,
    yet it is no giver of the arm (it runs after the join)."""
    assert (await _run(handled_arm, x=20))["y"] == (21, None)
    assert RAN == ["risky", "finish"]
    assert (await _run(handled_arm, x=3))["y"] == (None, None)
    out = await ExecOp(handled_arm, params={"x": None}).invoke({"x": 500})
    assert out["y"] == (None, "internal")
