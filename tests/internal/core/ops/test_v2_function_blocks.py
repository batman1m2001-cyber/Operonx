"""The blocks a project writes as a function (operonx 2, step 5): ``@transform``, ``@check``,
``@trigger``, ``@reply`` (``docs/V2_BLOCK_CONTRACTS.md``, ``transform``, ``check``,
``trigger``, ``reply``).

For each: its ports, each ``failed`` type it can give, its default policies, and its
entry in ``operonx blocks --json``. ``@op`` stays the 1.x name and behaves as before,
with no warning; ``@op(door=...)`` is found by the same one function, ``door_of``.
"""

from __future__ import annotations

import warnings

import pytest

from operonx import END, START, ExecOp, Verdict, check, graph, op, reply, transform, trigger
from operonx.app.doors import BindError, bind_item, has_doors, sends
from operonx.app.serve import egress, ingress
from operonx.cli.blocks import blocks
from operonx.core.kinds import door_of
from operonx.core.ops import EmitOp, FuncOp, GraphOp

pytestmark = pytest.mark.unit

FUNC = "operonx.core.ops.transform.func_op.FuncOp"


async def _run(g, **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors="raise").invoke(inputs)


def _kind(name: str) -> dict:
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == name]
    return kind


def _failed_of(make_failing) -> list:
    """The ``failed`` values an error handler gets from the block ``make_failing()`` builds."""
    seen = []

    @op
    def handler(failed: dict = None):
        seen.append(failed)
        return {"ok": True}

    @graph
    def g():
        b = make_failing()
        b.on_error(handler())
        START >> b >> END

    return seen, g


# ─── transform ──────────────────────────────────────────────────────────


@transform
def shout(text: str, times: int = 1) -> dict:
    """The text in capitals."""
    return {"loud": text.upper() * times}


@transform(cache=True, bound="cpu")
def broken(text: str) -> dict:
    return {"x": int(text)}


async def test_a_transform_is_a_function_block_with_its_ports():
    with GraphOp(name="g"):
        node = shout(text="a")
    assert isinstance(node, FuncOp)
    assert (node.kind, node.door, node.description) == ("transform", None, "The text in capitals.")
    assert list(node.inputs) == ["text", "times"] and list(node.outputs) == ["loud"]
    assert node._policy is None and not node._retry_off  # no policy of its own: the run's default

    @graph
    def g(text: str):
        s = shout(text=text, times=2)
        START >> s >> END

    assert (await _run(g, text="hi"))["loud"] == "HIHI"


async def test_a_transform_takes_ops_options_and_fails_internal():
    with GraphOp(name="g"):
        node = broken(text="x")
    assert (node.cache, node.bound) == (True, "cpu")
    seen, g = _failed_of(lambda: broken(text="not a number"))
    await _run(g)
    assert [(f["type"], f["kind"]) for f in seen] == [("internal", "transform")]
    assert seen[0]["message"].startswith("ValueError: ")


def test_a_transform_takes_no_door_and_no_store_names():
    with pytest.raises(TypeError, match="no door="):
        transform(door="ingress")
    for option in ("reads", "writes"):  # gone from @op too: a store has its own operations
        with pytest.raises(TypeError, match=option):
            transform(**{option: "ledger"})


def test_op_is_unchanged_and_says_nothing():
    with warnings.catch_warnings():
        warnings.simplefilter("error")

        @op
        def f(x: int):
            return {"y": x}

        @op(door="egress")
        def answer(item=None):
            return {"sent": True}

        with GraphOp(name="g"):
            a, b = f(x=1), answer(item=1)
    assert (a.kind, b.kind, b.door) == ("transform", "reply", "egress")


def test_the_transform_kind_in_blocks():
    kind = _kind("transform")
    assert kind["status"] == "built" and kind["resource_category"] is None
    assert [c["name"] for c in kind["classes"]] == [FUNC]


# ─── check ──────────────────────────────────────────────────────────────


@check
def short(text: str) -> bool:
    """At most ten characters."""
    return len(text) <= 10


@check
def scoped(code: str) -> Verdict:
    """A third party is not judged."""
    if code == "third":
        return Verdict(False, "third party", result={"skipped": True})
    return Verdict(True)


@check
def strict(text: str) -> bool:
    raise ConnectionError("a check that reaches out is still the data's fault")


def test_a_check_answers_ok_and_reason_and_has_no_policy():
    with GraphOp(name="g"):
        a, b = short(text="x"), scoped(code="x")
    assert (a.kind, list(a.outputs)) == ("check", ["ok", "reason"])
    assert list(b.outputs)[:2] == ["ok", "reason"]  # and the two its exit node reads
    assert a._policy is None and b._policy is None


async def test_a_check_fails_only_invalid():
    seen, g = _failed_of(lambda: strict(text="x"))
    await _run(g)
    assert [(f["type"], f["kind"]) for f in seen] == [("invalid", "check")]


def test_the_check_kind_in_blocks():
    kind = _kind("check")
    assert kind["status"] == "built"
    assert [c["name"] for c in kind["classes"]] == [FUNC]  # its end is hidden


# ─── trigger and reply: the doors ───────────────────────────────────────


@trigger(transient=True)
async def frames(items=None):
    """Each audio frame the caller sends (a hot door: transient)."""
    for item in items or ():
        yield {"item": item}


SENT: list = []


@reply
async def play(item=None) -> dict:
    """One frame back to the caller."""
    SENT.append(item)
    return {"sent": item is not None}


@reply
async def hung_up(item=None) -> dict:
    raise ConnectionResetError("the caller has gone")


def test_trigger_and_reply_are_the_1x_doors_by_their_v2_names():
    with GraphOp(name="g"):
        t, r = frames(items=[1]), play(item=1)
    assert (t.kind, t.door, t.transient) == ("trigger", "ingress", True)
    assert (r.kind, r.door) == ("reply", "egress")
    assert door_of(t) == "trigger" and door_of(r) == "reply"
    for option in ("door", "reads", "writes"):
        with pytest.raises(TypeError, match=option):
            trigger(**{option: "x"})
        with pytest.raises(TypeError, match=option):
            reply(**{option: "x"})


@trigger(verb="schedule")
async def prompts(items=None):
    """A nudge each tick, its timer inside: no dispatch per tick (V2_SYSTEM_PLAN.md §13.2 G)."""
    for item in items or ():
        yield {"item": item}


async def test_a_trigger_says_its_verb_and_runs_as_any_door():
    with GraphOp(name="g"):
        tick, plain = prompts(items=[1]), frames(items=[1])
    assert (tick.kind, tick.verb, tick.door) == ("trigger", "schedule", "ingress")
    assert getattr(plain, "verb", None) is None  # unset: no verb said
    with GraphOp(name="g2"):
        sent = op(door="egress", verb="stream")(lambda item=None: {"sent": True})(name="sent")
    assert sent.verb == "stream"  # the 1.x spelling takes it too
    with pytest.raises(ValueError, match="schedule, queue; got 'cron'"):
        trigger(verb="cron")
    with pytest.raises(TypeError, match="verb"):
        transform(verb="http")
    with pytest.raises(TypeError, match="a door's"):
        op(verb="http")

    @graph
    def ticks():
        t = prompts(items=["a", "b"])
        p = play(item=t["item"])
        START >> t >> p >> END

    SENT.clear()
    await ExecOp(ticks).invoke({})
    assert SENT == ["a", "b"]  # a door with its timer inside runs as any door


def test_one_function_finds_every_door():
    with GraphOp(name="g") as g:
        lib_in, lib_out = ingress(), egress(item=1)
        old_in = op(door="ingress")(lambda items=None: {"item": 1})()
        emit = EmitOp(channel="progress")
        plain = shout(text="x")
    assert [door_of(n) for n in (lib_in, lib_out, old_in, emit, plain)] == [
        "trigger",
        "reply",
        "trigger",
        None,  # an event to whoever follows the run, not the caller's connection
        None,
    ]
    assert has_doors(g) and sends(g)


async def test_a_graph_with_a_trigger_and_a_reply_is_a_stream():
    @graph
    def echo():
        f = frames(items=["a", "b"])
        p = play(item=f["item"])
        START >> f >> p >> END

    assert has_doors(echo) and sends(echo)
    SENT.clear()
    await ExecOp(echo).invoke({})
    assert SENT == ["a", "b"]  # one reply for each item the trigger took in


async def test_a_reply_that_cannot_send_is_recorded_and_the_run_goes_on():
    @graph
    def answer():
        e = egress(item={"text": "hi"})  # no connection: the library's reply reports it
        START >> e >> END

    assert (await _run(answer))["sent"] is False
    seen, g = _failed_of(lambda: hung_up(item=1))  # a project's own reply that raises
    await _run(g)
    assert [(f["type"], f["kind"]) for f in seen] == [("transport", "reply")]


def test_a_trigger_refuses_an_item_that_does_not_fit_before_any_run():
    with pytest.raises(BindError):
        bind_item(["text"], {"txt": "a"})


def test_the_door_kinds_in_blocks():
    trig, rep = _kind("trigger"), _kind("reply")
    assert trig["status"] == rep["status"] == "built"
    assert [c["name"] for c in trig["classes"]] == [FUNC]
    assert [c["name"] for c in rep["classes"]] == [FUNC, "operonx.core.ops.flow.emit_op.EmitOp"]
