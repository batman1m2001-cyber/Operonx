"""The graph mechanics in the IR (operonx 2, step 4; ``docs/contracts/ir.md``).

A branch's join and the exit of a check that ends its graph are nodes with
``hidden``; build parameters are on the graph record and on the system zoom's
entry; a resource given as a parameter typed ``Literal[...]`` lists every
candidate.
"""

from __future__ import annotations

import sys
import uuid

import pytest

from operonx.ir.extract import extract_project
from operonx.ir.manifest import Manifest
from operonx.testing import fake_model

pytestmark = pytest.mark.unit

SRC = """
from typing import Literal

from operonx import ExecOp, Verdict, check
from operonx.app import JobOp, ServiceOp, http, operon
from operonx.core import END, PARENT, START, graph, op
from operonx.core.ops import if_
from operonx.providers import LLMOp

Model = Literal["small", "large"]  # LLMOp names its model without the category

@op(bound="sync")
def double(x: int = 0) -> dict:
    return {"y": x * 2}

@check
def in_scope(x: int = 0) -> Verdict:
    return Verdict(x >= 0, "negative", result=0)

@graph
def routed(x: int = 0):
    s = in_scope(x=x)
    d = double(x=x)
    r = if_(PARENT["x"] > 1, d).build()
    out = double(x=r.join("y", default=0))
    out["y"] >> PARENT["y"]
    START >> s >> r
    out >> END

@graph
def embedded(text: str = "", model: Model = "small", mode: str = "fast"):
    e = LLMOp.of(resource=model, prompt="Say {text}", text=text)
    START >> e >> END

@graph
def noted(text: str = "", model: Model = "small"):
    e = LLMOp.of(resource=model, prompt="Note {text}", text=text)
    START >> e >> END

@operon("mech")
def mech():
    ServiceOp("api", http("POST", "/api", port=8500), graph=embedded,
              variants={"small": {"model": "small"}, "large": {"model": "large"}})
    JobOp("batch", graph=ExecOp(embedded, params={"model": "large", "mode": "slow"}),
          items=[{"text": "a"}])
    JobOp("route", graph=routed, items=[{"x": 1}])
    JobOp("notes", graph=ExecOp(noted, params={"model": "large"}), items=[{"text": "a"}])
"""

MANIFEST = """
[project]
name = "mech"
app  = "wf:mech"
"""


@pytest.fixture
def ir(tmp_path):
    module = f"mech_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{module}.py").write_text(SRC, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(MANIFEST.replace("wf:", f"{module}:"), encoding="utf-8")
    # the two models the graph may use: a resource given as a value is looked up when built
    with fake_model("hi", key="llm:small"), fake_model("hi", key="llm:large"):
        yield extract_project(Manifest.load(tmp_path))
    sys.modules.pop(module, None)


def _graph(ir, name):
    (found,) = [g for g in ir["graphs"] if g["name"] == name]
    return found


def test_the_hidden_nodes_say_what_they_belong_to(ir):
    g = _graph(ir, "routed")
    nodes = {n["name"]: n for n in g["nodes"]}
    assert nodes["r__join"]["hidden"] == {"role": "join", "of": "r"}
    assert nodes["r__join"]["block_kind"] == "branch"
    assert nodes["s__end"]["hidden"] == {"role": "exit", "of": "s"}
    assert nodes["s__end"]["block_kind"] == "check"
    assert nodes["s"]["block_kind"] == "check"
    # every other node has no such key
    assert {n for n, node in nodes.items() if "hidden" in node} == {"s__end", "r__join"}
    # the branch's else routes to its join; the join's edges are drawn
    routes = {r["condition"]: r["target"] for r in nodes["r"]["routes"]}
    assert routes["else"] == "r__join"
    pairs = {(e["from"], e["to"]) for e in g["edges"]}
    assert {("r", "r__join"), ("d", "r__join"), ("r__join", "out"), ("s", "s__end")} <= pairs
    assert "s__end" in g["exits"]


def test_a_resource_typed_literal_lists_every_candidate(ir):
    # the service's graph, drawn with the default of the parameter its variants bind (W3)
    (g,) = [g for g in ir["graphs"] if g["name"] == "embedded"]
    assert g["variants"] == ["small", "large"] and g["params"] == {"model": "small"}
    (node,) = [n for n in g["nodes"] if n["name"] == "e"]
    assert node["resource"] == "small"
    assert node["resource_candidates"] == ["small", "large"]


def test_the_build_parameters_are_on_the_entry_and_the_graph_record(ir):
    entries = {e["name"]: e for e in ir["system"]["entries"]}
    assert entries["batch"]["params"] == {"model": "large", "mode": "slow"}
    assert entries["api"]["variants"] == {"small": {"model": "small"}, "large": {"model": "large"}}
    assert entries["route"]["params"] is None and entries["route"]["variants"] is None
    # one graph function is one record: `batch` runs the graph the door varies, so it adds
    # none beside it (its parameters are on its entry); `notes` alone runs `noted`, built
    names = [g["name"] for g in ir["graphs"]]
    assert sorted(names) == ["embedded", "noted", "routed"], names
    built = [g for g in ir["graphs"] if g.get("params") and not g.get("variants")]
    assert [(g["name"], g["params"]) for g in built] == [("noted", {"model": "large"})]
    # bound, the resource is the one chosen, and the candidates are still listed
    (node,) = [n for n in built[0]["nodes"] if n["name"] == "e"]
    assert node["resource"] == "large"
    assert node["resource_candidates"] == ["small", "large"]
