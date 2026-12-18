"""The ``queue`` block (``docs/V2_BLOCK_CONTRACTS.md``, ``queue``): ``Queue`` and its nodes on the
memory and sqlite backends, a job that drains a queue, and the thread in the IR's system zoom.

The sqlite backend is shared by two processes in one test: a child process publishes, this
one takes.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
import uuid

import pytest

from operonx import END, PARENT, START, ExecOp, Queue, Retry, graph, op
from operonx.app import JobOp
from operonx.cli.blocks import blocks
from operonx.core.ops import GraphOp
from operonx.core.registry import ResourceHub
from operonx.providers.ops.queue import QueueOp
from operonx.providers.queue import QueueConfig, QueueType, create_queue

pytestmark = pytest.mark.unit

ORDERS = Queue("t5b_orders", "Orders paid and not yet packed.", resource="queue:t5b")
ON_DISK = Queue("t5b_disk", "The same, in a file.", resource="queue:t5b_disk")


@pytest.fixture
def hub(tmp_path):
    yaml = textwrap.dedent(f"""
        queue:t5b:
          api_type: memory
        queue:t5b_disk:
          api_type: sqlite
          path: {(tmp_path / "q" / "queue.db").as_posix()}
          timeout: 0.2
    """)
    (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:
        yield tmp_path / "q" / "queue.db"
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


async def _run(g, errors="raise", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


# ─── the contract: declared, ports by verb, policies ────────────────────


def test_the_nodes_and_their_ports():
    with GraphOp(name="g"):
        sent = ORDERS.publish(message={"id": 1}, key="1")
        taken = ORDERS.consume(max=5, wait=0.1)
    assert isinstance(sent, QueueOp) and isinstance(taken, QueueOp)
    assert (sent.name, taken.name) == ("sent", "taken")  # named after the variable
    assert (sent.kind, sent.type, sent.verb, sent.resource) == (
        "queue",
        "queue",
        "publish",
        "queue:t5b",
    )
    assert (list(sent.inputs), list(sent.outputs)) == (["message", "key"], ["id"])
    assert (list(taken.inputs), list(taken.outputs)) == (["max", "wait"], ["messages"])
    assert sent.inputs["message"].required and not sent.inputs["key"].required
    assert (taken.inputs["max"].default, taken.inputs["wait"].default) == (1, 0.0)
    for n in (sent, taken):
        assert all(p.description for p in [*n.inputs.values(), *n.outputs.values()])


def test_a_publish_is_not_retried_unless_asked_and_nothing_is_memoised():
    with GraphOp(name="g"):
        sent = ORDERS.publish(message=1)
        again = ORDERS.publish(message=1, retry=Retry(max_attempts=2))
        taken = ORDERS.consume()
        with pytest.raises(ValueError, match="never memoised"):
            ORDERS.consume(cache=True)
    assert sent._retry_off  # not even by the run's default
    assert again._policy.retry.max_attempts == 2
    assert not taken._retry_off and taken._policy is None


def test_a_queue_is_declared_with_its_resource():
    with pytest.raises(TypeError, match="queue:<name>"):
        Queue("t5b_bad", resource="store:x")
    with pytest.raises(TypeError):
        Queue("t5b_bad")  # resource= is required


# ─── the backends ───────────────────────────────────────────────────────


async def test_publish_then_consume_in_a_graph(hub):
    @graph
    def g(first: dict, second: dict):
        a = ORDERS.publish(message=first, key="a")
        b = ORDERS.publish(message=second)
        taken = ORDERS.consume(max=10)
        none_left = ORDERS.consume(max=10, wait=0.05)
        a["id"] >> PARENT["a"]
        b["id"] >> PARENT["b"]
        taken["messages"] >> PARENT["taken"]
        none_left["messages"] >> PARENT["left"]
        START >> a >> b >> taken >> none_left >> END

    out = await _run(g, first={"n": 1}, second={"n": 2})
    assert out["b"] == out["a"] + 1
    assert (out["taken"], out["left"]) == ([{"n": 1}, {"n": 2}], [])


@pytest.mark.parametrize("which", ["memory", "sqlite"])
async def test_a_duplicate_key_is_a_conflict(hub, which):
    q = ORDERS if which == "memory" else ON_DISK
    seen = []

    @op
    def handler(failed: dict = None):
        seen.append(failed)
        return {"ok": True}

    @graph
    def g():
        first = q.publish(message=1, key="k")
        second = q.publish(message=2, key="k")
        second.on_error(handler())
        START >> first >> second >> END

    await _run(g)
    assert [(f["type"], f["kind"], f["block"]) for f in seen] == [("conflict", "queue", "second")]


async def test_a_lock_held_too_long_is_a_timeout(hub):
    import sqlite3

    backend = ResourceHub.instance().get("queue:t5b_disk")
    await backend.publish("t5b_disk", 1)
    lock = sqlite3.connect(hub)
    lock.execute("begin immediate")
    try:
        out = await _run(_take_disk, errors="record")
    finally:
        lock.rollback()
        lock.close()
    assert [e["failed"] for e in out["$errors"].values()] == ["timeout"]


@graph
def _take_disk():
    taken = ON_DISK.consume()
    START >> taken >> END


async def test_consume_waits_for_the_first_message(hub):
    import asyncio

    backend = ResourceHub.instance().get("queue:t5b")

    async def later():
        await asyncio.sleep(0.1)
        await backend.publish("t5b_orders", "late")

    task = asyncio.create_task(later())
    got = await backend.consume("t5b_orders", 5, wait=2.0)
    await task
    assert got == ["late"]


def test_two_processes_share_a_sqlite_queue(hub, tmp_path):
    """A child process publishes on the file; this one takes what it published."""
    script = textwrap.dedent(f"""
        import asyncio
        from operonx.providers.queue import QueueConfig, create_queue
        q = create_queue(QueueConfig(api_type="sqlite", path={str(hub)!r}))
        for n in range(3):
            asyncio.run(q.publish("t5b_disk", {{"n": n}}, key=str(n)))
    """)
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60,
        env={**__import__("os").environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    import asyncio

    backend = ResourceHub.instance().get("queue:t5b_disk")
    assert asyncio.run(backend.consume("t5b_disk", 10)) == [{"n": 0}, {"n": 1}, {"n": 2}]


def test_the_config_and_the_backends_not_built_yet():
    assert QueueConfig().api_type is QueueType.MEMORY
    with pytest.raises(ValueError, match="path"):
        create_queue(QueueConfig(api_type="sqlite"))
    for name in ("postgres", "redis"):
        with pytest.raises(NotImplementedError):
            create_queue(QueueConfig(api_type=name))


# ─── a job whose items are a queue ──────────────────────────────────────

PACKED: list = []


@op
def pack(order: dict) -> dict:
    PACKED.append(order["id"])
    return {"packed": order["id"]}


@graph
def pack_one(order: dict):
    p = pack(order=order)
    START >> p >> END


@graph
def take_order(order: dict, ref: str):
    sent = ORDERS.publish(message=order, key=ref)
    START >> sent >> END


async def test_a_job_drains_what_is_waiting_and_ends(hub, tmp_path):
    for n in (1, 2, 3):
        await _run(take_order, order={"id": n}, ref=f"r{n}")
    job = JobOp("t5b_pack", graph=pack_one, items=ORDERS, input="order", key="id",
                concurrency=1, record_dir=tmp_path / "runs")  # fmt: skip
    PACKED.clear()
    run = await job.run()
    assert (run.status, PACKED) == ("ok", [1, 2, 3])
    assert run.counts["ok"] == 3
    # what is published after is the next run's; a run with nothing waiting has no item
    await _run(take_order, order={"id": 4}, ref="r4")
    assert ((await job.run()).counts["ok"], PACKED) == (1, [1, 2, 3, 4])
    assert (await job.run()).counts["ok"] == 0


def test_a_job_takes_a_queue_as_its_items():
    from operonx.app.jobs.items import check_items

    check_items(ORDERS, "t5b")  # no error


# ─── operonx blocks --json, and the IR ─────────────────────────────────


def test_the_queue_kind_is_built_and_lists_its_class():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "queue"]
    assert kind["status"] == "built"
    assert (kind["resource_category"], kind["verbs"]) == ("queue", ["publish", "consume"])
    assert [c["name"] for c in kind["classes"]] == ["operonx.providers.ops.queue.QueueOp"]
    ports = kind["classes"][0]["ports"]  # by verb
    assert list(ports) == kind["verbs"]
    assert [p["name"] for p in ports["publish"]["in"]] == ["message", "key"]
    assert [p["name"] for p in ports["consume"]["out"]] == ["messages"]


SRC = """
from operonx import END, START, Queue, graph, op
from operonx.app import JobOp, ServiceOp, http, operon

ORDERS = Queue("orders", "Orders paid and not yet packed.", resource="queue:main")


@op
def pack(order: dict) -> dict:
    return {"packed": order}


@graph
def take_order(order: dict):
    sent = ORDERS.publish(message=order)
    START >> sent >> END


@graph
def pack_one(order: dict):
    p = pack(order=order)
    START >> p >> END


@operon
def shop():
    ServiceOp("orders_in", http("POST", "/orders"), graph=take_order)
    JobOp("pack", graph=pack_one, items=ORDERS, input="order")
"""


def test_the_system_zoom_shows_the_thread(tmp_path):
    from operonx.ir.extract import extract_project
    from operonx.ir.manifest import Manifest

    module = f"t5b_zoom_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{module}.py").write_text(SRC, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        f'[project]\nname = "shop"\napp = "{module}:shop"\n', encoding="utf-8"
    )
    try:
        ir = extract_project(Manifest.load(tmp_path))
    finally:
        sys.modules.pop(module, None)
    system = ir["system"]
    by = {e["path"]: e for e in system["entries"]}
    assert by["shop/orders_in"]["queues"] == [
        {"queue": "orders", "resource": "queue:main", "verb": "publish", "op": "take_order.sent"}
    ]
    assert by["shop/pack"]["items"] == {"queue": "orders", "resource": "queue:main"}
    assert (by["shop/pack"]["queues"], by["shop/orders_in"]["items"]) == ([], None)
    assert system["queues"] == [
        {
            "name": "orders",
            "resource": "queue:main",
            "description": "Orders paid and not yet packed.",
            "publishers": [{"entry": "shop/orders_in", "op": "take_order.sent"}],
            "consumers": [],
            "drained_by": ["shop/pack"],
        }
    ]
    (node,) = [n for g in ir["graphs"] for n in g["nodes"] if n["name"] == "sent"]
    assert (node["block_kind"], node["verb"], node["resource"]) == (
        "queue",
        "publish",
        "queue:main",
    )
