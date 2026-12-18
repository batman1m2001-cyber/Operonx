"""The ``notify`` block (``docs/V2_BLOCK_CONTRACTS.md``, ``notify``): ``NotifyOp``, a composite on
``http`` or ``queue``, with its ports, the ``failed`` types of the kind it stands on, and its
default policy (``Retry(max_attempts=3)`` when the resource sets a ``key``, which makes it
idempotent; no retry when it sets none, as an ``http`` call that is not idempotent).

None of the three projects has a clean case (the contract says so: the call bot's
``call_result`` goes on the caller's websocket, a ``reply``). The use is a plain one: an order
paid tells the ops chat, over a local HTTP server, and the packing team, over a sqlite queue.
"""

from __future__ import annotations

import json
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from operonx import END, PARENT, START, ExecOp, Retry, graph, op
from operonx.cli.blocks import blocks, ports_of
from operonx.core.ops import GraphOp
from operonx.core.registry import ResourceHub
from operonx.providers.notify import Notifier, NotifyConfig, render
from operonx.providers.ops.notify import NotifyOp

pytestmark = pytest.mark.unit

POSTS: list = []


class _Chat(BaseHTTPRequestHandler):
    """``/hooks/ops`` keeps what it got and answers its id; ``/hooks/down`` answers 503."""

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"null")
        POSTS.append((self.path, body, self.headers.get("Idempotency-Key")))
        status, answer = (503, b"{}") if self.path == "/hooks/down" else (
            200, json.dumps({"ok": True, "id": f"m-{len(POSTS)}"}).encode())  # fmt: skip
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, *args) -> None:  # quiet
        pass


@pytest.fixture(scope="module")
def chat():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Chat)
    srv.daemon_threads = True
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


@pytest.fixture
def hub(chat, tmp_path):
    yaml = textwrap.dedent(f"""
        http:t5c_chat:
          base_url: {chat}
          timeout: 2
        queue:t5c_packing:
          api_type: sqlite
          path: {(tmp_path / "packing.db").as_posix()}
        notify:t5c_ops:
          on: http:t5c_chat
          path: /hooks/ops
          template: {{text: "Order {{order_id}} is {{status}}", channel: "{{to}}"}}
          key: "order-{{order_id}}-{{status}}"
        notify:t5c_down:
          on: http:t5c_chat
          path: /hooks/down
          key: "k-{{order_id}}"
        notify:t5c_down_nokey:
          on: http:t5c_chat
          path: /hooks/down
        notify:t5c_pack:
          on: queue:t5c_packing
          topic: to_pack
          template: {{order: "{{order_id}}", items: "{{items}}"}}
          key: "{{order_id}}"
        notify:t5c_bad:
          on: store:t5c_x
    """)
    (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    POSTS.clear()
    try:
        yield
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


async def _run(g, errors="raise", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


# ─── the contract: ports and the default policy ─────────────────────────


def test_its_ports():
    with GraphOp(name="g"):
        told = NotifyOp.of(resource="notify:t5c_ops", data={"order_id": 1})
    assert (told.kind, told.type, told.verb, told.resource) == (
        "notify", "notify", "send", "notify:t5c_ops",
    )  # fmt: skip
    assert (list(told.inputs), list(told.outputs)) == (["to", "data"], ["sent", "id"])
    assert not told.inputs["to"].required and told.outputs["sent"].required
    assert all(p.description for p in [*told.inputs.values(), *told.outputs.values()])
    assert told.bound == "io"
    with pytest.raises(ValueError, match="never memoised"):
        NotifyOp.of(resource="notify:t5c_ops", cache=True)


def test_retried_three_times_only_when_the_resource_sets_a_key(hub):
    with GraphOp(name="g"):
        keyed = NotifyOp.of(resource="notify:t5c_ops")
        bare = NotifyOp.of(resource="notify:t5c_down_nokey")
        asked = NotifyOp.of(resource="notify:t5c_down_nokey", retry=Retry(max_attempts=2))
        unknown = NotifyOp.of(resource="notify:t5c_not_declared")
    assert (keyed.idempotent, keyed._policy.retry.max_attempts) == (True, 3)
    assert (bare.idempotent, bare._retry_off) == (False, True)  # not even by the run's default
    assert asked._policy.retry.max_attempts == 2
    assert unknown._retry_off  # not declared when built: the safe default
    assert keyed.specific_metadata == {
        "resource": "notify:t5c_ops", "verb": "send", "idempotent": True,
    }  # fmt: skip


def test_without_a_hub_it_is_not_retried():
    before = ResourceHub._instance
    ResourceHub._instance = None
    try:
        with GraphOp(name="g"):
            told = NotifyOp.of(resource="notify:t5c_ops")
    finally:
        ResourceHub._instance = before
    assert told._retry_off and not told.idempotent


def test_the_notify_kind_is_built_and_lists_its_ports():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "notify"]
    assert kind["status"] == "built"
    assert (kind["resource_category"], kind["verbs"]) == ("notify", ["send"])
    (cls,) = kind["classes"]
    assert cls["name"] == "operonx.providers.ops.notify.NotifyOp"
    assert cls["ports"] == ports_of(NotifyOp)


def test_the_template():
    values = {"order_id": 7, "items": ["a", "b"], "to": None}
    assert render({"text": "Order {order_id}", "items": "{items}", "n": 1}, values) == {
        "text": "Order 7", "items": ["a", "b"], "n": 1,
    }  # fmt: skip
    with pytest.raises(ValueError, match="http:<name> or queue:<name>"):
        Notifier(NotifyConfig(on="store:x"))


# ─── the failures: those of the kind it stands on ───────────────────────


async def test_a_keyed_message_is_tried_three_times_and_one_without_a_key_once(hub):
    seen = []

    @op
    def handler(failed: dict = None):
        seen.append(failed["type"])
        return {"ok": True}

    @graph
    def g(order: dict):
        keyed = NotifyOp.of(resource="notify:t5c_down", data=order)
        keyed.on_error(handler())
        bare = NotifyOp.of(resource="notify:t5c_down_nokey", data=order)
        bare.on_error(handler())
        START >> keyed
        START >> bare

    await _run(g, order={"order_id": 9})
    assert seen == ["transport", "transport"]  # a 503
    assert (
        sorted((p[0], p[2] or "") for p in POSTS)
        == [("/hooks/down", "")] + [("/hooks/down", "k-9")] * 3
    )


async def test_a_resource_on_another_kind_is_refused_when_the_engine_starts(hub):
    @graph
    def g():
        told = NotifyOp.of(resource="notify:t5c_bad", data={})
        START >> told >> END

    with pytest.raises(KeyError, match="http:<name> or queue:<name>"):
        await _run(g, errors="record")


# ─── the use: an order paid tells the ops chat and the packing team ─────


@graph
def order_paid(order: dict):
    chat = NotifyOp.of(resource="notify:t5c_ops", to="#ops", data=order)
    pack = NotifyOp.of(resource="notify:t5c_pack", data=order)
    chat["sent"] >> PARENT["told_chat"]
    chat["id"] >> PARENT["chat_id"]
    pack["id"] >> PARENT["pack_id"]
    START >> chat >> pack >> END


async def test_an_order_paid_tells_the_chat_and_the_packing_team(hub):
    order = {"order_id": 41, "status": "paid", "items": ["tea", "cup"]}
    out = await _run(order_paid, order=order)
    assert (out["told_chat"], out["chat_id"]) == (True, "m-1")
    assert POSTS == [
        ("/hooks/ops", {"text": "Order 41 is paid", "channel": "#ops"}, "order-41-paid"),
    ]  # fmt: skip
    packing = ResourceHub.instance().get("queue:t5c_packing")
    assert await packing.consume("to_pack", 5) == [{"order": 41, "items": ["tea", "cup"]}]
    assert isinstance(out["pack_id"], int)


async def test_the_same_key_twice_on_a_queue_is_one_message(hub):
    """The queue keeps one message for a key: the second is the queue's ``conflict``."""
    order = {"order_id": 42, "status": "paid", "items": []}
    await _run(order_paid, order=order)
    out = await _run(order_paid, errors="record", order=order)
    assert [e["failed"] for e in out["$errors"].values()] == ["conflict"]
    packing = ResourceHub.instance().get("queue:t5c_packing")
    assert await packing.consume("to_pack", 5) == [{"order": 42, "items": []}]
