"""A reference inside a list, tuple or dict literal is wired (V2_SYSTEM_PLAN.md §13.2 F).

Operonx wires one input to one cell holding one reference. A literal holding references
(``sink(v={"one": s["a"], "two": [s["b"], 3]})``) makes each reference an input of its own,
named by its place (``v['one']``, ``v['two'][0]``): wired, ordered, checked for scope and drawn
as any input is. The op is handed the literal with their values in place, and never the parts.

Before 2.0 the form was refused at build (it used to hand the op ``Ref`` objects: an
``InterruptOp(payload={"tool": p["name"]})`` showed a human ``Ref`` objects to approve).
"""

from __future__ import annotations

import pytest

from operonx import END, PARENT, START, ExecOp, graph
from operonx.core import GraphOp, op
from operonx.core.ops._params import Packed, normalize_params, pack
from operonx.core.ops.flow.branch_op import if_
from operonx.core.states.ref import Ref

pytestmark = pytest.mark.unit

SEEN: dict = {}


@op
def src(x: int) -> dict:
    return {"a": x, "b": x * 2, "items": [x, x + 1]}


@op
def sink(v=None, w=None) -> dict:
    SEEN["kwargs"] = {"v": v, "w": w}
    return {"seen": v, "w": w}


@graph
def wired(x: int):
    s = src(x=x)
    k = sink(
        v={"one": s["a"], "two": [s["b"], 3], "x": PARENT["x"], "deep": {"in": (s["a"] + 1,)}},
        w=[s["a"] >= 5, s["items"][1], "lit"],
    )
    k["seen"] >> PARENT["seen"]
    k["w"] >> PARENT["w"]
    START >> s >> k >> END


async def _run(g, **inputs):
    return await ExecOp(g, params={k: None for k in inputs}).invoke(inputs)


async def test_the_op_gets_the_literal_with_the_values_in_place():
    out = await _run(wired, x=5)
    assert out["seen"] == {"one": 5, "two": [10, 3], "x": 5, "deep": {"in": (6,)}}
    assert out["w"] == [True, 6, "lit"]
    assert set(SEEN["kwargs"]) == {"v", "w"}  # the parts are never handed over alone
    out = await _run(wired, x=1)  # read again on each run, not kept
    assert out["seen"]["one"] == 1 and out["w"] == [False, 2, "lit"]


def test_each_reference_is_an_input_named_by_its_place():
    with GraphOp(name="g"):
        s = src(x=1, name="s")
        k = sink(v={"one": s["a"], "two": [s["b"], 3]}, w=(s["a"],), name="k")
    assert isinstance(k.inputs["v"].value, Packed)
    parts = {n: p.value for n, p in k.inputs.items() if n not in ("v", "w")}
    assert sorted(parts) == ["v['one']", "v['two'][0]", "w[0]"]
    assert all(isinstance(r, Ref) and r.source == "g.s" for r in parts.values())
    assert (parts["v['one']"].var, parts["v['two'][0]"].var) == ("a", "b")
    assert repr(k.inputs["v"].value) == "{'one': <v['one']>, 'two': [<v['two'][0]>, 3]}"
    assert k.metadata["input_connects"]["w"] == "(<w[0]>,)"


async def test_a_graph_is_given_a_literal_too():
    @op
    def total(values: list, second: int) -> dict:
        return {"sum": sum(values), "second": second}

    @graph
    def adds(values: list):
        t = total(values=PARENT["values"], second=PARENT["values"][1])
        t["sum"] >> PARENT["sum"]
        t["second"] >> PARENT["second"]
        START >> t >> END

    @graph
    def outer(x: int):
        s = src(x=x)
        a = adds(values=[s["a"], s["b"], 100])
        a["sum"] >> PARENT["sum"]
        a["second"] >> PARENT["second"]
        START >> s >> a >> END

    out = await _run(outer, x=2)
    assert (out["sum"], out["second"]) == (106, 4)  # the graph's cell holds the literal filled


def test_a_reference_to_another_graphs_op_is_still_refused():
    with GraphOp(name="other"):
        far = src(x=1, name="far")
    with pytest.raises(Exception, match="far"):
        with GraphOp(name="g") as g:
            k = sink(v=[far["a"]], name="k")
            START >> k >> END
        g.build()


def test_a_reference_combined_with_another_inside_a_literal_is_refused():
    with pytest.raises(TypeError, match=r"Input 'v\[0\]' reads 2 values"):
        with GraphOp(name="g"):
            a, b = _left(), _right()
            sink(v=[a["n"] + b["n"]])


class TestPack:
    """``pack`` in isolation: total, and no false positives."""

    def test_a_literal_without_references_is_left_as_it_is(self):
        tpl = {"system": "You are helpful.", "user": [1, (2, 3)]}
        assert pack("v", tpl, None) is tpl
        assert pack("v", None, None) is None and pack("v", "text", None) == "text"
        node = sink(v={}, w=[])
        assert node.inputs["v"].value == {} and node.inputs["w"].value == []

    def test_the_walk_is_not_depth_capped(self):
        s = src(x=1)
        deep = s["a"]
        for _ in range(50):
            deep = {"n": deep}
        packed = pack("v", deep, None)
        assert list(packed.parts) == ["v" + "['n']" * 50]

    def test_a_literal_that_holds_itself_ends(self):
        s = src(x=1)
        loop: dict = {}
        loop["self"] = loop
        loop["other"] = {"buried": s["b"]}
        packed = pack("v", loop, None)
        assert list(packed.parts) == ["v['other']['buried']"]

    def test_a_shared_subtree_is_walked_at_each_place(self):
        s = src(x=1)
        shared = {"r": s["a"]}
        assert sorted(pack("v", {"a": shared, "b": shared}, None).parts) == [
            "v['a']['r']",
            "v['b']['r']",
        ]

    def test_normalize_params_adds_the_parts(self):
        s = src(x=1)
        params = normalize_params({"v": {"one": s["a"]}}, parent=None)
        assert sorted(params) == ["v", "v['one']"]

    @pytest.mark.parametrize(
        "make",
        [
            pytest.param(lambda s: s["a"] + 1, id="arithmetic"),
            pytest.param(lambda s: s["a"] >= 5, id="comparison"),
            pytest.param(lambda s: s["a"]["k"], id="getitem"),
            pytest.param(lambda s: s["a"].parallel(max=4), id="parallel"),
            pytest.param(lambda s: s["a"].collect(), id="collect"),
        ],
    )
    def test_a_transformed_reference_keeps_what_it_carries(self, make):
        s = src(x=1)
        node = sink(v={"k": make(s)})
        ref, given = node.inputs["v['k']"].value, make(s)
        assert isinstance(ref, Ref) and ref.transforms == given.transforms
        assert (ref._stream_parallel, ref._stream_collect) == (
            given._stream_parallel,
            given._stream_collect,
        )


class TestStillAsBefore:
    def test_bare_ref(self):
        s = src(x=1)
        assert isinstance(sink(v=s["a"]).inputs["v"].value, Ref)

    def test_params_mapping_is_not_a_literal(self):
        """`inputs={"v": ref}` is the params mapping, not a value holding a Ref."""
        s = src(x=1)
        node = sink(inputs={"v": s["a"]})
        assert isinstance(node.inputs["v"].value, Ref) and sorted(node.inputs) == ["v", "w"]

    def test_op_passed_directly(self):
        s = src(x=1)
        assert isinstance(sink(v=s).inputs["v"].value, Ref)

    def test_stream_policy_survives_top_level(self):
        s = src(x=1)
        ref = sink(v=s["a"].parallel(max=4)).inputs["v"].value
        assert (ref._stream_parallel, ref._stream_parallel_max) == (True, 4)


# ── A Ref combined with another Ref ───────────────────────────────────────


@op
def _left() -> dict:
    return {"n": 1}


@op
def _right() -> dict:
    return {"n": 2}


class TestRefCombinedWithRef:
    """``sink(v=a["n"] + b["n"])`` reads two cells through one param.

    An op input holds one pull-ref on one cell, so the second Ref was
    never read: the transform saw None (``1 + None`` at run time, recorded
    as an op error) or the Ref object itself. A branch condition does read
    every Ref; an op input refuses the form when the graph is built.
    """

    @pytest.mark.parametrize(
        "build",
        [
            pytest.param(lambda a, b: a["n"] + b["n"], id="add"),
            pytest.param(lambda a, b: a["n"] > b["n"], id="compare"),
            pytest.param(lambda a, b: (a["n"] > 0) & (b["n"] > 0), id="and"),
            pytest.param(lambda a, b: a["items"][b["n"]], id="getitem"),
        ],
    )
    def test_is_refused_at_build(self, build):
        with pytest.raises(TypeError, match=r"reads 2 values(.|\n)*compute it in an op"):
            with GraphOp(name="g"):
                a, b = _left(), _right()
                sink(v=build(a, b))

    def test_the_message_names_both_refs(self):
        with pytest.raises(TypeError) as e:
            with GraphOp(name="g"):
                # named explicitly: auto-naming a tuple unpack differs by
                # Python version (3.10 reads `_left`/`_right`, 3.11+ `b`)
                a, b = _left(name="left"), _right(name="right")
                sink(v=a["n"] + b["n"])
        assert "g.left.n" in str(e.value) and "g.right.n" in str(e.value)

    def test_one_ref_with_literals_still_works(self):
        with GraphOp(name="g"):
            a = _left()
            c = sink(v=(a["n"] + 1) > 0)
        assert c.inputs["v"].value.var == "n"

    def test_a_branch_still_compares_two_refs(self):
        with GraphOp(name="g"):
            a, b = _left(), _right()
            if_(a["n"] > b["n"], "x").else_("y")
