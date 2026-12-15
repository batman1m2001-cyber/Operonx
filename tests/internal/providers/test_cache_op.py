"""The ``cache`` block (``docs/V2_BLOCK_CONTRACTS.md``, ``cache``): ``CacheOp`` on the memory
backend, its ports by verb, each ``failed`` type it gives and its default policies."""

from __future__ import annotations

import asyncio
import textwrap

import pytest

from operonx import END, PARENT, START, ExecOp, Retry, graph, op
from operonx.cli.blocks import blocks
from operonx.core.registry import ResourceHub
from operonx.providers.cache import CacheConfig, CacheType, create_cache
from operonx.providers.ops.cache import CacheOp

pytestmark = pytest.mark.unit


@pytest.fixture
def hub(tmp_path):
    yaml = textwrap.dedent("""
        cache:t5b:
          api_type: memory
        cache:t5b_short:
          api_type: memory
          ttl: 0.05
    """)
    (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:
        yield ResourceHub.instance()
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


async def _run(g, errors="raise", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


# ─── the contract: ports by verb, kind, policies ────────────────────────


def test_its_ports_by_verb():
    get, put, drop = (CacheOp(resource="cache:t5b", verb=v) for v in ("get", "set", "drop"))
    assert {(n.kind, n.type, n.verb) for n in (get, put, drop)} == {
        ("cache", "cache", "get"), ("cache", "cache", "set"), ("cache", "cache", "drop"),
    }  # fmt: skip
    assert (list(get.inputs), list(get.outputs)) == (["key"], ["value", "hit"])
    assert (list(put.inputs), list(put.outputs)) == (["key", "value", "ttl"], ["done"])
    assert (list(drop.inputs), list(drop.outputs)) == (["key"], ["done"])
    assert not put.inputs["ttl"].required and put.inputs["key"].required
    for n in (get, put, drop):
        assert all(p.description for p in [*n.inputs.values(), *n.outputs.values()])
    with pytest.raises(ValueError, match="verb"):
        CacheOp(resource="cache:t5b", verb="peek")


def test_no_default_retry_and_a_write_is_never_memoised():
    assert CacheOp(resource="r")._policy is None  # the run's default, as any block
    assert CacheOp(resource="r", retry=Retry(max_attempts=2))._policy.retry.max_attempts == 2
    assert CacheOp(resource="r", cache=True).cache is True  # a get may be memoised
    for verb in ("set", "drop"):
        with pytest.raises(ValueError, match="never memoised"):
            CacheOp(resource="r", verb=verb, cache=True)


# ─── the memory backend ─────────────────────────────────────────────────


async def test_set_get_drop_in_a_graph(hub):
    @graph
    def g(name: str, value: dict):
        before = CacheOp.of(resource="cache:t5b", verb="get", key=name)
        keep = CacheOp.of(resource="cache:t5b", verb="set", key=name, value=value)
        after = CacheOp.of(resource="cache:t5b", verb="get", key=name)
        gone = CacheOp.of(resource="cache:t5b", verb="drop", key=name)
        again = CacheOp.of(resource="cache:t5b", verb="drop", key=name)
        before["hit"] >> PARENT["first_hit"]
        after["value"] >> PARENT["value"]
        after["hit"] >> PARENT["hit"]
        gone["done"] >> PARENT["dropped"]
        again["done"] >> PARENT["dropped_again"]
        START >> before >> keep >> after >> gone >> again >> END

    out = await _run(g, name="k", value={"a": 1})
    assert (out["first_hit"], out["hit"], out["value"]) == (False, True, {"a": 1})
    assert (out["dropped"], out["dropped_again"]) == (True, False)


async def test_a_value_lives_for_its_ttl_or_the_resource_s(hub):
    long, short = hub.get("cache:t5b"), hub.get("cache:t5b_short")
    await long.set("a", 1, ttl=0.05)
    await long.set("b", 2)  # no ttl anywhere: it lives
    await short.set("c", 3)  # the resource's 0.05 s
    assert (await long.get("a"), await short.get("c")) == ((1, True), (3, True))
    await asyncio.sleep(0.08)
    assert await long.get("a") == (None, False)
    assert await long.get("b") == (2, True)
    assert await short.get("c") == (None, False)
    assert await short.drop("c") is False  # a value past its time is not dropped twice


def test_the_config_and_redis_not_built_yet():
    assert CacheConfig().api_type is CacheType.MEMORY and CacheConfig().ttl is None
    with pytest.raises(NotImplementedError):
        create_cache(CacheConfig(api_type="redis"))


# ─── failing ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "error,expected",
    [(ConnectionError("refused"), "transport"), (TimeoutError("slow"), "timeout")],
)
async def test_each_failure_type_on_the_error_edge(hub, monkeypatch, error, expected):
    from operonx.providers.cache.memory import MemoryCache

    async def broken(self, key):
        raise error

    monkeypatch.setattr(MemoryCache, "get", broken)
    seen = []

    @op
    def handler(failed: dict = None):
        seen.append(failed)
        return {"ok": True}

    @graph
    def g():
        c = CacheOp.of(resource="cache:t5b", verb="get", key="k")
        c.on_error(handler())
        START >> c >> END

    await _run(g)
    assert [(f["type"], f["kind"], f["block"]) for f in seen] == [(expected, "cache", "c")]


async def test_the_resource_may_be_a_graph_input(hub):
    @graph
    def g(where: str):
        c = CacheOp.of(resource=where, verb="get", key="nothing")
        START >> c >> END

    assert (await _run(g, where="cache:t5b"))["hit"] is False


# ─── operonx blocks --json, and the IR ─────────────────────────────────


def test_the_cache_kind_is_built_and_lists_its_class():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "cache"]
    assert kind["status"] == "built"
    assert (kind["resource_category"], kind["verbs"]) == ("cache", ["get", "set", "drop"])
    assert [c["name"] for c in kind["classes"]] == ["operonx.providers.ops.cache.CacheOp"]
    ports = kind["classes"][0]["ports"]  # by verb
    assert list(ports) == kind["verbs"]
    assert [p["name"] for p in ports["get"]["out"]] == ["value", "hit"]


IR_FLOW = """
from operonx import END, START, graph
from operonx.providers.ops.cache import CacheOp

@graph
def remember(name):
    got = CacheOp.of(resource="cache:t5b", verb="get", key=name)
    START >> got >> END
"""


def test_the_ir_node_has_its_resource_and_verb(tmp_path):
    from operonx.ir.extract import extract_project
    from operonx.ir.manifest import Manifest

    (tmp_path / "t5b_ir_cache_flow.py").write_text(IR_FLOW, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        '[project]\nname="d"\n[[graph]]\nname="remember"\nentry="t5b_ir_cache_flow:remember"\n',
        encoding="utf-8",
    )
    ir = extract_project(Manifest.load(tmp_path))
    (node,) = [n for g in ir["graphs"] for n in g["nodes"] if n["name"] == "got"]
    assert (node["block_kind"], node["op_type"], node["resource"], node["verb"]) == (
        "cache", "cache", "cache:t5b", "get",
    )  # fmt: skip
