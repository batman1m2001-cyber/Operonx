"""The ``memory`` block (operonx's ``docs/V2_BLOCK_CONTRACTS.md``, ``memory``; ``V2_SYSTEM_PLAN.md``
§17): a ``Memory``'s operations called in a ``@graph`` are ``MemoryOp`` nodes, kind ``memory``,
on the store's resource; their ports by verb, their policies (a store operation's), their IR
record, the ``failed`` types of the store, and the kind's entry in ``operonx blocks --json``.
"""

from __future__ import annotations

import textwrap

import pytest
from operonx import END, PARENT, START, ExecOp, graph, op
from operonx.cli.blocks import blocks
from operonx.core.ops import GraphOp
from operonx.core.registry import ResourceHub
from operonx.stores import declared, touched_by

from operonx_agents import Memory, MemoryOp

ASSISTANT = Memory("t17n_assistant", "What the assistant keeps.", resource="store:t17n")


@pytest.fixture
def memory_hub(tmp_path):
    yaml = textwrap.dedent(f"""
        store:t17n:
          api_type: sqlite
          path: {(tmp_path / "main.db").as_posix()}
    """)
    (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
    before = ResourceHub._instance
    hub = ResourceHub.from_yaml(str(tmp_path / "resources.yaml"))
    ResourceHub.set_instance(hub)
    ResourceHub.revision += 1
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
        recall = ASSISTANT.recall(owner="ann")
        keep = ASSISTANT.keep(owner="ann", item={})
        forget = ASSISTANT.forget(key="k")
        memo = ASSISTANT.recall(owner="ann", cache=True)
    for block, verb in ((recall, "recall"), (keep, "keep"), (forget, "forget")):
        assert isinstance(block, MemoryOp)
        assert (block.kind, block.type, block.verb, block.resource) == (
            "memory", "memory", verb, "store:t17n",
        )  # fmt: skip
        assert block.bound == "cpu"  # a worker thread, as a plain store operation
    assert (list(recall.inputs), list(recall.outputs)) == (
        ["owner", "query", "key", "limit"], ["items"],
    )  # fmt: skip
    assert (list(keep.inputs), list(keep.outputs)) == (["item", "owner", "key"], ["item"])
    assert (list(forget.inputs), list(forget.outputs)) == (["key", "owner"], ["done"])
    assert keep._retry_off and not recall._retry_off and not forget._retry_off
    assert memo.cache is True  # a recall may be memoised; a write may not
    with pytest.raises(ValueError, match="never memoised"):
        with GraphOp(name="g2"):
            ASSISTANT.forget(key="k", cache=True)
    assert recall.operation["stores"] == ["t17n_assistant"]
    assert recall.operation["tables"] == ["operonx_agents_memory"]
    assert (recall.operation["name"], recall.operation["verb"]) == ("recall", "recall")


def test_a_memory_is_a_store_of_kind_memory_in_the_picture():
    (entry,) = [s for s in declared()["stores"] if s["name"] == "t17n_assistant"]
    assert entry == {
        "name": "t17n_assistant", "description": "What the assistant keeps.",
        "resource": "store:t17n", "tables": ["operonx_agents_memory"], "kind": "memory",
    }  # fmt: skip

    def uses_it(owner: str = "ann") -> dict:
        return {"items": ASSISTANT.recall(owner=owner)["items"]}

    assert ("store", "t17n_assistant", "reads") in touched_by(uses_it)


def test_the_memory_kind_is_built_and_stands_on_a_store():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "memory"]
    assert (kind["status"], kind["tier"], kind["resource_category"]) == (
        "built", "composite", "store",
    )  # fmt: skip
    assert kind["verbs"] == ["recall", "keep", "forget"]
    assert kind["built_on"] == ["store"]
    (cls,) = kind["classes"]
    assert cls["name"] == "operonx_agents.memory.op.MemoryOp"
    assert list(cls["ports"]) == kind["verbs"]  # by verb
    assert [p["name"] for p in cls["ports"]["recall"]["out"]] == ["items"]
    assert [p["name"] for p in cls["ports"]["keep"]["out"]] == ["item"]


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
    keep = ASSISTANT.keep(owner=owner, item=made["item"])
    again = ASSISTANT.keep(owner=owner, item=made["shout"])
    recall = ASSISTANT.recall(owner=owner, query=query)
    keep["item"] >> PARENT["kept"]
    recall["items"] >> PARENT["items"]
    START >> made >> keep >> again >> recall >> END


async def test_keep_recall_change_and_forget_in_a_graph(memory_hub):
    out = await _run(kept_and_recalled, owner="ann", text="Thích báo cáo ngắn", query="báo cáo")
    (item,) = out["items"]  # the same text twice is one item, refreshed
    assert out["kept"]["id"] == item["id"]
    assert (item["owner"], item["kind"], item["text"]) == (
        "ann",
        "preference",
        "Thích báo cáo ngắn",
    )
    # the same rows, read outside the graph
    assert [i["id"] for i in ASSISTANT.recall(owner="ann")["items"]] == [item["id"]]
    assert ASSISTANT.recall(owner="bob")["items"] == []

    @graph
    def change_then_forget(owner: str, key: str):
        made = as_item(text="Thích báo cáo thật ngắn")
        change = ASSISTANT.keep(owner=owner, key=key, item=made["item"])
        one = ASSISTANT.recall(owner=owner, key=key)
        gone = ASSISTANT.forget(owner=owner, key=key)
        again = ASSISTANT.forget(owner=owner, key=key)
        change["item"] >> PARENT["changed"]
        one["items"] >> PARENT["one"]
        gone["done"] >> PARENT["gone"]
        again["done"] >> PARENT["gone_again"]
        START >> made >> change >> one >> gone >> again >> END

    out = await _run(change_then_forget, owner="ann", key=item["id"])
    assert out["changed"]["text"] == "Thích báo cáo thật ngắn"
    assert [i["text"] for i in out["one"]] == ["Thích báo cáo thật ngắn"]
    assert (out["gone"], out["gone_again"]) == (True, False)  # not there: no failure
    out = await _run(change_then_forget, owner="bob", key=item["id"])  # another owner's id
    assert (out["changed"], out["one"], out["gone"]) == (None, [], False)


def test_it_fails_as_the_store_it_stands_on():
    import sqlite3

    from operonx.core.policy import failed_of

    def typed(error):
        return failed_of(error, attempts=1, block="kept", kind="memory")["type"]

    assert typed(sqlite3.IntegrityError("UNIQUE constraint failed")) == "conflict"
    assert typed(sqlite3.OperationalError("database is locked")) == "timeout"
    assert typed(sqlite3.OperationalError("attempt to write a readonly database")) == "denied"
    assert typed(PermissionError("read-only share")) == "denied"
