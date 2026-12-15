"""The ``memory`` block (operonx's ``docs/V2_BLOCK_CONTRACTS.md``, ``memory``): ``MemoryOp`` on a
``memory:<name>`` resource that stands on a ``store:`` (sqlite), its ports by verb, its
policies, the ``failed`` types of the store it stands on, and its entry in
``operonx blocks --json``. The items are this package's memory items, as today: the tools
``recall``, ``remember`` and ``forget`` and the block read and write the same ones.
"""

from __future__ import annotations

import textwrap

import pytest
from operonx import END, PARENT, START, ExecOp, graph, op
from operonx.cli.blocks import blocks
from operonx.core.ops import GraphOp
from operonx.core.registry import REGISTRY, ResourceHub

from operonx_agents import MemoryOp, SQLiteMemoryStore
from operonx_agents.memory import MemoryConfig, create_memory


@pytest.fixture
def memory_hub(tmp_path):
    yaml = textwrap.dedent(f"""
        store:main:
          api_type: sqlite
          path: {(tmp_path / "main.db").as_posix()}
        store:folder:
          api_type: sqlite
          path: {tmp_path.as_posix()}
        memory:assistant:
          on: store:main
        memory:broken:
          on: store:folder
    """)
    (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
    before = ResourceHub._instance
    hub = ResourceHub.from_yaml(str(tmp_path / "resources.yaml"))
    ResourceHub.set_instance(hub)
    try:
        yield hub
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


async def _run(g, errors="raise", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


# ─── the contract ───────────────────────────────────────────────────────


def test_its_ports_by_verb_and_its_policies():
    with GraphOp(name="g"):
        recall = MemoryOp.of(resource="assistant", verb="recall", owner="ann")
        keep = MemoryOp.of(resource="memory:assistant", verb="keep", owner="ann", item={})
        forget = MemoryOp.of(resource="assistant", verb="forget", owner="ann", key="k")
        memo = MemoryOp.of(resource="assistant", verb="recall", owner="ann", cache=True)
    assert (recall.kind, recall.type, recall.verb) == ("memory", "memory", "recall")
    assert (list(recall.inputs), list(recall.outputs)) == (
        ["owner", "query", "key", "limit"], ["items"],
    )  # fmt: skip
    assert (list(keep.inputs), list(keep.outputs)) == (["owner", "item", "key"], ["done"])
    assert (list(forget.inputs), list(forget.outputs)) == (["owner", "key"], ["done"])
    for block in (recall, keep, forget):
        ports = [*block.inputs.values(), *block.outputs.values()]
        assert all(p.description for p in ports) and block.bound == "io"
    assert keep._retry_off and not recall._retry_off and not forget._retry_off
    assert memo.cache is True  # a recall may be memoised; a write may not
    with pytest.raises(ValueError, match="never memoised"):
        MemoryOp(resource="assistant", verb="forget", cache=True)
    with pytest.raises(ValueError, match="recall, keep, forget"):
        MemoryOp(resource="assistant", verb="search")


def test_the_resource_stands_on_a_store():
    assert REGISTRY.get_class("memory") is MemoryConfig
    assert MemoryConfig.model_validate({True: "store:main"}).on == "store:main"  # YAML 1.1
    with pytest.raises(ValueError, match="store:<name>"):
        MemoryConfig(on="cache:main")
    with pytest.raises(NotImplementedError, match="recall by meaning"):
        create_memory(MemoryConfig(on="store:main", embed="embed:bge"))


def test_the_memory_kind_is_built_and_says_what_it_stands_on():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "memory"]
    assert (kind["status"], kind["tier"], kind["resource_category"]) == (
        "built", "composite", "memory",
    )  # fmt: skip
    assert kind["verbs"] == ["recall", "keep", "forget"]
    assert kind["built_on"] == ["store"]  # recall by meaning (embed, search) is not built
    (cls,) = kind["classes"]
    assert cls["name"] == "operonx_agents.memory.op.MemoryOp"
    assert list(cls["ports"]) == kind["verbs"]  # by verb
    assert [p["name"] for p in cls["ports"]["recall"]["out"]] == ["items"]


@op
def as_item(text: str, kind: str = None):
    item = {"text": text, "source": {"said": "told"}}
    return {
        "item": {**item, "kind": kind} if kind else item,
        "shout": {**item, "kind": kind, "text": text.upper()},
    }


@graph
def kept_and_recalled(owner: str, text: str, query: str):
    made = as_item(text=text, kind="preference")
    keep = MemoryOp.of(resource="memory:assistant", verb="keep", owner=owner, item=made["item"])
    again = MemoryOp.of(resource="memory:assistant", verb="keep", owner=owner, item=made["shout"])
    recall = MemoryOp.of(resource="memory:assistant", verb="recall", owner=owner, query=query)
    keep["done"] >> PARENT["kept"]
    recall["items"] >> PARENT["items"]
    START >> made >> keep >> again >> recall >> END


async def test_keep_recall_change_and_forget_on_the_store_s_file(memory_hub, tmp_path):
    out = await _run(kept_and_recalled, owner="ann", text="Thích báo cáo ngắn", query="báo cáo")
    assert out["kept"] is True
    (item,) = out["items"]  # the same text twice is one item, refreshed
    assert (item["owner"], item["kind"], item["text"]) == (
        "ann",
        "preference",
        "Thích báo cáo ngắn",
    )
    # the tools of today read the same items, in the store's file
    store = SQLiteMemoryStore(tmp_path / "main.db")
    try:
        assert [i.id for i in await store.items("ann")] == [item["id"]]
        assert await store.items("bob") == []
    finally:
        store.close()

    @graph
    def change_then_forget(owner: str, key: str):
        made = as_item(text="Thích báo cáo thật ngắn")
        change = MemoryOp.of(
            resource="memory:assistant", verb="keep", owner=owner, key=key, item=made["item"]
        )
        one = MemoryOp.of(resource="memory:assistant", verb="recall", owner=owner, key=key)
        gone = MemoryOp.of(resource="memory:assistant", verb="forget", owner=owner, key=key)
        again = MemoryOp.of(resource="memory:assistant", verb="forget", owner=owner, key=key)
        change["done"] >> PARENT["changed"]
        one["items"] >> PARENT["one"]
        gone["done"] >> PARENT["gone"]
        again["done"] >> PARENT["gone_again"]
        START >> made >> change >> one >> gone >> again >> END

    out = await _run(change_then_forget, owner="ann", key=item["id"])
    assert out["changed"] is True
    assert [i["text"] for i in out["one"]] == ["Thích báo cáo thật ngắn"]
    assert (out["gone"], out["gone_again"]) == (True, False)  # not there: no failure
    out = await _run(change_then_forget, owner="bob", key=item["id"])  # another owner's id
    assert (out["changed"], out["one"], out["gone"]) == (False, [], False)


def test_it_fails_as_the_store_it_stands_on(memory_hub):
    import sqlite3

    from operonx.core.policy import failed_of

    def typed(error):
        return failed_of(error, attempts=1, block="kept", kind="memory")["type"]

    # sqlite's errors as a store block's, and a file error typed as for a store
    assert typed(sqlite3.IntegrityError("UNIQUE constraint failed")) == "conflict"
    assert typed(sqlite3.OperationalError("database is locked")) == "timeout"
    assert typed(sqlite3.OperationalError("attempt to write a readonly database")) == "denied"
    assert typed(PermissionError("read-only share")) == "denied"
    # a store whose file cannot be opened fails when the engine starts, not on the first call
    with pytest.raises(KeyError, match="memory:broken"):
        memory_hub.get("memory:broken")
