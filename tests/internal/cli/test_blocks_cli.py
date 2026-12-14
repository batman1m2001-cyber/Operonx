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


def test_a_class_has_its_static_ports_and_an_instance_has_at_least_those(data):
    checked = 0
    for kind in data["kinds"]:
        for c in kind["classes"]:
            cls = resolve_class(c["name"])
            if cls is None:  # its package is not installed
                assert not c["name"].startswith("operonx.")
                continue
            assert c["ports"] == ports_of(cls)
            static = cls.static_ports()
            if static is None:
                assert c["ports"] is None
                continue
            checked += 1
            instance = cls(resource="r")
            for side, params in (("in", instance.inputs), ("out", instance.outputs)):
                for name, p in static[side].items():
                    assert name in params, (c["name"], side, name)
                    got = params[name]
                    assert (got.type, got.required, got.default, got.description) == (
                        p.type,
                        p.required,
                        p.default,
                        p.description,
                    ), (c["name"], side, name)
            assert "resource" not in static["in"]
    assert checked == 13, (
        "the eight provider ops, HttpOp, RunsOp, OcrOp, NotifyOp and GuardrailOp have static ports"
    )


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


def test_the_command_prints_the_json(capsys, data):
    assert cli.main(["blocks", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == data


def test_the_command_without_json_prints_a_line_per_kind(capsys):
    assert cli.main(["blocks"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 28 and lines[0].split()[0] == "trigger"
