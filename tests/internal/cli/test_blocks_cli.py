"""``operonx blocks --json``: every kind, each class with the ports its ``static_ports()`` gives."""

from __future__ import annotations

import json

import pytest

from operonx.cli import main as cli
from operonx.cli.blocks import blocks, ports_of
from operonx.core.kinds import KINDS, resolve_class

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def data():
    return blocks()


def test_the_json_lists_every_kind_and_the_removed_op_types(data):
    assert data["version"] == 1
    assert [k["name"] for k in data["kinds"]] == [k.name for k in KINDS]
    assert data["removed"] == [
        "data", "lambda", "prompt", "doc-processor", "default", "tool-executor", "mcp",
    ]  # fmt: skip
    keys = {
        "name", "tier", "verbs", "description", "resource_category", "category_1x",
        "built_on", "status", "classes",
    }  # fmt: skip
    for kind in data["kinds"]:
        assert set(kind) == keys
        assert kind["status"] == ("built" if kind["classes"] else "planned")
        for c in kind["classes"]:
            assert set(c) == {"name", "verbs", "ports"}
    json.dumps(data)


def _instance(cls, verb):
    """An instance of *cls* (for *verb* when its ports are the verb's)."""
    from operonx import Queue, board
    from operonx.core.ops.flow.interrupt_op import InterruptOp
    from operonx.providers.ops.queue import QueueOp

    if cls is InterruptOp:
        return cls()
    if cls is QueueOp:
        return cls(Queue("q", "A queue.", resource="queue:r"), verb=verb)
    if verb == "vad":
        from operonx.providers.speech import VadState

        return cls(
            resource="r",
            verb=verb,
            board=board(type("S", (), {"__annotations__": {"v": VadState}})),
        )
    return cls(resource="r", verb=verb) if verb else cls(resource="r")


def _same(static, instance, where):
    for side, params in (("in", instance.inputs), ("out", instance.outputs)):
        for name, p in static[side].items():
            assert name in params, (where, side, name)
            got = params[name]
            assert (got.type, got.required, got.default, got.description) == (
                p.type,
                p.required,
                p.default,
                p.description,
            ), (where, side, name)
    assert "resource" not in static["in"]


def test_a_class_has_its_static_ports_and_an_instance_has_at_least_those(data):
    flat, by_verb = [], []
    for kind in data["kinds"]:
        for c in kind["classes"]:
            cls = resolve_class(c["name"])
            if cls is None:  # its package is not installed
                assert not c["name"].startswith("operonx.")
                continue
            assert c["ports"] == ports_of(cls, c["verbs"])
            static = cls.static_ports()
            if static is not None:
                flat.append(cls.__name__)
                _same(static, _instance(cls, None), c["name"])
                continue
            per_verb = [cls.static_ports(v) for v in c["verbs"]]
            if not c["verbs"] or None in per_verb:
                assert c["ports"] is None
                continue
            by_verb.append(cls.__name__)
            if len(c["verbs"]) == 1:  # the kind gives it one verb: that verb's ports
                assert c["ports"] == ports_of(cls, c["verbs"]) and list(c["ports"]) == ["in", "out"]
                _same(per_verb[0], _instance(cls, c["verbs"][0]), c["name"])
                continue
            assert list(c["ports"]) == c["verbs"]
            for verb, ports in zip(c["verbs"], per_verb):
                _same(ports, _instance(cls, verb), (c["name"], verb))
    assert len(flat) == 12, flat  # the provider ops, HttpOp, ..., InterruptOp
    # RunsOp twice: a job's record (store: read), and a run's files (blob: put, get, list)
    assert sorted(by_verb) == [
        "BlobOp", "CacheOp", "DecisionOp", "QueueOp", "RunsOp", "RunsOp", "SpeechOp",
    ]  # fmt: skip


def test_a_class_with_verbs_answers_per_verb_and_none_without_one():
    from operonx.providers.ops.blob import BlobOp

    assert BlobOp.static_ports() is None
    assert set(BlobOp.static_ports("get")["out"]) == {"data"}
    assert set(BlobOp.static_ports("put")["out"]) == {"ref"}


def test_ports_are_set_per_instance_only_where_a_block_sets_them(data):
    by = {c["name"]: c for k in data["kinds"] for c in k["classes"]}
    per_instance = {name for name, c in by.items() if c["ports"] is None}
    assert per_instance == {
        "operonx.core.ops.transform.func_op.FuncOp",
        "operonx.core.ops.flow.emit_op.EmitOp",
        "operonx.core.ops.graph.graph_op.GraphOp",
        "operonx.core.ops.flow.branch_op.BranchOp",
        "operonx.core.ops.flow.map_op.MapOp",
        # an operation's inputs are its own parameters
        "operonx.providers.ops.store.StoreOp",
        # not installed here: `operonx-agents` is its own package (its tests check its ports)
        "operonx_agents.step.LLMStepOp",
        "operonx_agents.compose.AgentOp",
        "operonx_agents.serve.AgentDoorOp",
        "operonx_agents.memory.op.MemoryOp",
    } - {name for name in by if name.startswith("operonx_agents") and resolve_class(name)}


def test_ports_are_set_per_instance_for_code_graphs_and_branches(data):
    by = {c["name"]: c for k in data["kinds"] for c in k["classes"]}
    for name in (
        "operonx.core.ops.transform.func_op.FuncOp",
        "operonx.core.ops.graph.graph_op.GraphOp",
        "operonx.core.ops.flow.branch_op.BranchOp",
    ):
        assert by[name]["ports"] is None


def test_an_llm_lists_its_fixed_ports(data):
    (llm,) = [c for k in data["kinds"] for c in k["classes"] if c["name"].endswith(".LLMOp")]
    names = [p["name"] for p in llm["ports"]["in"]]
    assert names[:2] == ["prompt", "messages"] and "resource" not in names
    prompt = llm["ports"]["in"][0]
    assert prompt == {"name": "prompt", "type": "str | dict", "required": False, "description": ""}
    assert "error" not in [p["name"] for p in llm["ports"]["out"]]


def test_a_hidden_part_has_its_kind_in_the_registry_and_is_not_listed(data):
    from operonx.core.ops.flow.branch_op import _BranchJoin
    from operonx.core.ops.transform.check import _GraphEnd

    hidden = {c.name: k.name for k in KINDS for c in k.classes if c.hidden}
    assert hidden == {
        "operonx.core.ops.flow.branch_op._BranchJoin": "branch",
        "operonx.core.ops.flow.lane_op.LaneOp": "branch",
        "operonx.core.ops.transform.check._GraphEnd": "check",
    }
    assert (_BranchJoin.kind_default, _GraphEnd.kind_default) == ("branch", "check")
    listed = {c["name"] for k in data["kinds"] for c in k["classes"]}
    assert not listed & set(hidden)


def test_the_command_prints_the_json(capsys, data):
    assert cli.main(["blocks", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == data


def test_the_command_without_json_prints_a_line_per_kind(capsys):
    assert cli.main(["blocks"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 28 and lines[0].split()[0] == "trigger"
