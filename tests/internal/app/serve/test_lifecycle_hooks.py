"""`on_startup`, the hook the callbot migration demanded, and what a session
promises its runner.

Once `operonx serve` owns the process, it owns process startup. Warming an
LLM connection after the first caller has arrived is the same as not warming
it: measured at 0.6-1.2 s that the first caller of the day hears. (Closing
what a run opened, on every path, is the graph's `END >> op`.)
"""

import pytest

from operonx.app.manifest import ServeSpec
from operonx.app.serve import MemoryTransport, ServeRunner, egress, ingress
from operonx.core import END, START, Operon, graph
from operonx.core.ops import op

CALLS = {"started": 0}


def reset():
    CALLS["started"] = 0


@op(bound="sync")
def passthrough(item=None) -> dict:
    return {"out": item}


@graph
def tiny():
    src = ingress()
    mid = passthrough(item=src["item"])
    out = egress(item=mid["out"])
    START >> src >> mid >> out >> END


def note_startup():
    CALLS["started"] += 1


def test_on_startup_runs_before_any_endpoint_accepts():
    pytest.importorskip("starlette")
    import importlib

    from starlette.testclient import TestClient

    from operonx.app.serve.app import build_app

    # `load_object` imports by path, and pytest may hold this module under
    # a different name — so the hook increments that copy's counter, not
    # necessarily this one. Assert against the copy the loader actually got.
    here = "tests.internal.app.serve.test_lifecycle_hooks"
    mod = importlib.import_module(here)
    mod.reset()

    spec = ServeSpec(name="h", kind="http", path="/go", method="POST", graph=f"{here}:tiny")
    app = build_app((spec,), engines={"h": Operon(tiny)}, on_startup=(f"{here}:note_startup",))
    assert mod.CALLS["started"] == 0  # not at build time
    with TestClient(app) as client:
        assert mod.CALLS["started"] == 1  # before the first request
        assert client.post("/go", json="hi").json() == "hi"
    assert mod.CALLS["started"] == 1  # once, not per request


# -- the guard the callbot's worst bug asked for -------------------------


@pytest.mark.parametrize(
    "raw", ["[1,2,3]", '"hello"', "42", "true", "null", "not json at all", "", "{"]
)
def test_json_object_never_returns_a_non_dict(raw):
    """Five of these parse cleanly and are not objects.

    That is the whole trap: guarding `JSONDecodeError` guards only the
    last three. A callbot shipped this on a query parameter the telco
    controls, and every one of `[1,2,3]`, `"hello"`, `42`, `true` and
    `null` killed the call at accept.
    """
    from operonx.app.serve import json_object

    assert json_object(raw) == {}


def test_json_object_reports_what_it_rejected():
    """Falling back silently is how the same input goes unnoticed twice."""
    from operonx.app.serve import json_object

    seen = []
    assert json_object("[1,2,3]", default={"ok": 1}, on_reject=seen.append) == {"ok": 1}
    assert seen == [[1, 2, 3]]


def test_json_object_passes_a_real_object_through():
    from operonx.app.serve import json_object

    assert json_object('{"a": 1}') == {"a": 1}
    assert json_object({"already": "a dict"}) == {"already": "a dict"}


def test_send_reports_whether_the_item_reached_the_peer():
    """`Session.send` returns a bool so a pacing caller can audit itself.

    The callbot's `play_frame` sends forty-odd chunks per spoken frame and
    reports chunks/ok/fail/failed-indices — the row you read when audio
    sounds wrong. A fire-and-forget send would have forced that op to keep
    talking to the socket directly, which is the exact coupling this
    interface exists to remove.
    """
    import asyncio

    class DeadPeer(MemoryTransport().open().__class__):
        async def _send(self, item):
            return False

    async def check():
        good = MemoryTransport().open()
        assert await good.send("x") is True
        bad = DeadPeer()
        assert await bad.send("x") is False

    asyncio.run(check())
