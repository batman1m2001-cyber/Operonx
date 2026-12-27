"""Project IR extraction.

The interesting cases are the ones the tutorial cannot show: a rewritten
cycle, a factory-built node, and values that must never be probed.
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest

from operonx.core import END, PARENT, START, ExecOp, GraphOp, graph, op
from operonx.core.run_values import run_value_for
from operonx.ir.extract import (
    IR_VERSION,
    ExtractError,
    _binding,
    _edge_origin,
    build_entry,
    extract_project,
)
from operonx.ir.manifest import Manifest

pytestmark = pytest.mark.unit


_MODULE_SEQ = itertools.count()


def project(tmp_path: Path, source: str, manifest: str) -> Manifest:
    """Write a throwaway project, each with a unique module name.

    Top-level module names are global: resolving two projects that both
    define ``wf`` in one interpreter is exactly the collision the manifest
    loader refuses. One process, one project — including here.
    """
    module = f"wf_{next(_MODULE_SEQ)}"
    (tmp_path / f"{module}.py").write_text(source, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(manifest.replace("wf:", f"{module}:"), encoding="utf-8")
    return Manifest.load(tmp_path)


LINEAR = """
from operonx.core import END, PARENT, START, graph, op

@op
def first(x: int):
    return {"y": x + 1}

@op
def second(y: int):
    return {"z": y * 2}

@graph
def flow(x):
    a = first(x=x)
    b = second(y=a["y"])
    b["z"] >> PARENT["z"]
    START >> a >> b >> END
"""

LINEAR_MANIFEST = '[project]\nname="d"\n[[graph]]\nname="flow"\nentry="wf:flow"\n'


class TestShape:
    def test_ir_envelope(self, tmp_path):
        ir = extract_project(project(tmp_path, LINEAR, LINEAR_MANIFEST))
        assert ir["ir_version"] == IR_VERSION
        assert ir["project"] == "d"
        assert [g["name"] for g in ir["graphs"]] == ["flow"]

    def test_nodes_edges_and_boundary(self, tmp_path):
        g = extract_project(project(tmp_path, LINEAR, LINEAR_MANIFEST))["graphs"][0]
        assert [n["name"] for n in g["nodes"]] == ["a", "b"]
        assert [(e["from"], e["to"]) for e in g["edges"]] == [("a", "b")]
        assert g["entries"] == ["a"] and g["exits"] == ["b"]

    def test_each_node_carries_its_op_type(self, tmp_path):
        """The op's own ``type`` (operonx OpType: ``code``, ``llm``, ``graph``,
        ``agent``...): what the canvas and the tree key an op's look on,
        where the class name says nothing (two ops of one class)."""
        g = extract_project(project(tmp_path, LINEAR, LINEAR_MANIFEST))["graphs"][0]
        assert [n["op_type"] for n in g["nodes"]] == ["code", "code"]

    def test_node_ids_are_hierarchical_full_names(self, tmp_path):
        g = extract_project(project(tmp_path, LINEAR, LINEAR_MANIFEST))["graphs"][0]
        assert [n["id"] for n in g["nodes"]] == ["flow.a", "flow.b"]

    def test_graph_is_named_from_the_manifest_label(self, tmp_path):
        """auto_name reads the *caller's* frame — ours — unless we override."""
        m = project(
            tmp_path, LINEAR, '[project]\nname="d"\n[[graph]]\nname="my_label"\nentry="wf:flow"\n'
        )
        assert build_entry(m.graphs[0], m.root).name == "my_label"

    def test_input_provenance(self, tmp_path):
        g = extract_project(project(tmp_path, LINEAR, LINEAR_MANIFEST))["graphs"][0]
        b = next(n for n in g["nodes"] if n["name"] == "b")
        binding = b["inputs"][0]["binding"]
        assert binding["kind"] == "ref"
        assert binding["from"] == "flow.a" and binding["output"] == "y"

    def test_json_serialisable(self, tmp_path):
        ir = extract_project(project(tmp_path, LINEAR, LINEAR_MANIFEST))
        json.dumps(ir)  # must not raise — Refs hold op objects, not names


class TestDeterminism:
    def test_two_extractions_agree_byte_for_byte(self, tmp_path):
        m = project(tmp_path, LINEAR, LINEAR_MANIFEST)
        a = json.dumps(extract_project(m), sort_keys=True)
        b = json.dumps(extract_project(m), sort_keys=True)
        assert a == b

    def test_no_object_ids_leak(self, tmp_path):
        text = json.dumps(extract_project(project(tmp_path, LINEAR, LINEAR_MANIFEST)))
        assert "0x" not in text


class TestSourceAnchors:
    def test_funcop_reports_where_it_is_defined(self, tmp_path):
        g = extract_project(project(tmp_path, LINEAR, LINEAR_MANIFEST))["graphs"][0]
        src = next(n for n in g["nodes"] if n["name"] == "a")["source"]
        assert src["defined_at"]["file"].startswith("wf_")

    def test_wired_at_comes_from_the_ast(self, tmp_path):
        """The only anchor a class-based op has — its class lives in operonx."""
        g = extract_project(project(tmp_path, LINEAR, LINEAR_MANIFEST))["graphs"][0]
        wired = next(n for n in g["nodes"] if n["name"] == "a")["source"]["wired_at"]
        assert wired["file"].startswith("wf_") and wired["line"] > 0


class TestBindings:
    """Values are described, never probed — Ref.__getattr__ fabricates (S9)."""

    def test_a_value_the_run_gives(self):
        assert _binding(run_value_for("now", None, "f")) == {"kind": "run", "name": "now"}

    def test_literal_and_unset(self):
        assert _binding(7) == {"kind": "literal", "value": 7}
        assert _binding(None) == {"kind": "unset"}

    def test_unknown_object_is_repr_not_traversed(self):
        class Weird:
            def __getattr__(self, name):
                raise AssertionError(f"probed {name!r}")

        assert _binding(Weird())["kind"] == "opaque"

    def test_ref_is_read_through_slots(self):
        with GraphOp(name="g"):
            pass
        b = _binding(PARENT["thing"])
        assert b["kind"] == "ref" and b["output"] == "thing"


class TestEdgeOrigin:
    @pytest.mark.parametrize(
        "flags, expected",
        [
            ({}, "authored"),
            ({"soft": True}, "authored_soft"),
            ({"soft": True, "auto_soft": True}, "auto_soft"),
            ({"pinned_hard": True}, "pinned_hard"),
        ],
    )
    def test_origin_distinguishes_author_from_compiler(self, flags, expected):
        from operonx.core.configs.edge_config import EdgeConfig

        edge = EdgeConfig(from_node="a", to_node="b", **flags)
        assert _edge_origin(edge) == expected


CYCLIC = """
from operonx.core import END, PARENT, START, graph, op
from operonx.core.ops.flow import if_

@op
def step(n: int = 0):
    return {"n": n + 1, "done": n >= 2}

@op
def finish(n: int):
    return {"total": n}

@graph
def looping(seed):
    s = step(n=seed)
    gate = if_(s["done"], "out").else_("s")
    out = finish(n=s["n"])
    s["n"] >> PARENT["n"]
    START >> s >> gate
    gate >> [out, s]
    out >> END
"""


class TestLoops:
    """Cycle rewriting DELETES back-edges, so _rewritten_from is the only record."""

    def test_synthetic_loop_is_reported(self, tmp_path):
        m = project(
            tmp_path, CYCLIC, '[project]\nname="d"\n[[graph]]\nname="looping"\nentry="wf:looping"\n'
        )
        g = extract_project(m)["graphs"][0]
        loops = g.get("loops") or {}
        synthetic = [v for v in loops.values() if v["synthetic"]]
        assert synthetic, f"expected a rewritten cycle, got nodes {[n['name'] for n in g['nodes']]}"
        loop = synthetic[0]
        assert loop["mode"] == "synthetic"
        assert loop["back_edges"], "back-edges must survive in the IR"
        # A synthetic loop has no condition object — its exit lives in an
        # if_() inside the body, so a UI must point into the body instead.
        assert loop["until"] is None

    def test_rewritten_from_is_preserved(self, tmp_path):
        m = project(
            tmp_path, CYCLIC, '[project]\nname="d"\n[[graph]]\nname="looping"\nentry="wf:looping"\n'
        )
        g = extract_project(m)["graphs"][0]
        assert g.get("rewritten_from"), "audit dict is the only decompile record"


class TestResources:
    def test_env_contract_is_derived(self, tmp_path):
        (tmp_path / "resources.yaml").write_text(
            "llm:main:\n"
            "  api_key: ${OPENAI_API_KEY}\n"
            "  base_url: ${BASE_URL:https://api.openai.com/v1}\n",
            encoding="utf-8",
        )
        m = project(
            tmp_path,
            LINEAR,
            '[project]\nname="d"\n[resources]\noverlay="resources.yaml"\n'
            '[[graph]]\nname="flow"\nentry="wf:flow"\n',
        )
        res = extract_project(m)["resources"]
        assert res["keys"] == ["llm:main"]
        assert res["env"]["required"] == ["OPENAI_API_KEY"]
        assert res["env"]["optional"] == {"BASE_URL": "https://api.openai.com/v1"}

    def test_an_empty_default_is_a_default(self, tmp_path):
        """``${STT_VERSION:}`` resolves to "" when unset: optional, never
        reported as a variable the project needs (the callbot's Services
        screen said it was not set)."""
        (tmp_path / "resources.yaml").write_text(
            "http:stt:\n  api_key: ${STT_API_KEY}\n  version: ${STT_VERSION:}\n",
            encoding="utf-8",
        )
        m = project(
            tmp_path,
            LINEAR,
            '[project]\nname="d"\n[resources]\noverlay="resources.yaml"\n'
            '[[graph]]\nname="flow"\nentry="wf:flow"\n',
        )
        env = extract_project(m)["resources"]["env"]
        assert env["required"] == ["STT_API_KEY"]
        assert env["optional"] == {"STT_VERSION": ""}

    def test_a_default_holding_a_reference_names_both(self, tmp_path):
        """``${MF_STATE:${MF_DATA:data}/state.db}``: both variables are read, each with its
        own default (the outer's whole, not cut at the inner ``}``)."""
        (tmp_path / "resources.yaml").write_text(
            "store:main:\n  path: ${MF_STATE:${MF_DATA:data}/state.db}\n",
            encoding="utf-8",
        )
        m = project(
            tmp_path,
            LINEAR,
            '[project]\nname="d"\n[resources]\noverlay="resources.yaml"\n'
            '[[graph]]\nname="flow"\nentry="wf:flow"\n',
        )
        env = extract_project(m)["resources"]["env"]
        assert env["required"] == []
        assert env["optional"] == {"MF_DATA": "data", "MF_STATE": "${MF_DATA:data}/state.db"}

    def test_secret_values_never_enter_the_ir(self, tmp_path):
        (tmp_path / "resources.yaml").write_text(
            "llm:main:\n  api_key: sk-do-not-leak\n", encoding="utf-8"
        )
        m = project(
            tmp_path,
            LINEAR,
            '[project]\nname="d"\n[resources]\noverlay="resources.yaml"\n'
            '[[graph]]\nname="flow"\nentry="wf:flow"\n',
        )
        assert "sk-do-not-leak" not in json.dumps(extract_project(m))

    def test_a_resource_built_on_another_shows_what_it_is_on(self, tmp_path):
        """A bare ``on:`` key is YAML 1.1's ``true``; the IR still says
        ``on``, so the viewer shows notify:ops on http:slack."""
        (tmp_path / "resources.yaml").write_text(
            "http:slack:\n  base_url: https://hooks.example.invalid\nnotify:ops:\n  on: http:slack\n",
            encoding="utf-8",
        )
        m = project(
            tmp_path,
            LINEAR,
            '[project]\nname="d"\n[resources]\noverlay="resources.yaml"\n'
            '[[graph]]\nname="flow"\nentry="wf:flow"\n',
        )
        details = extract_project(m)["resources"]["details"]
        assert details["notify:ops"]["on"] == "http:slack"
        assert True not in details["notify:ops"]


class TestBinding:
    def test_bind_supplies_a_module_level_graphs_parameter(self, tmp_path):
        source = """
from operonx.core import END, PARENT, START, graph, op

tag_value = "injected"

@op
def tagger(x: int, tag: str = ""):
    return {"out": f"{tag}:{x}"}

@graph
def flow(x, tag):
    t = tagger(x=x, tag=tag)
    t["out"] >> PARENT["out"]
    START >> t >> END
"""
        m = project(
            tmp_path,
            source,
            '[project]\nname="d"\n[[graph]]\nname="flow"\nentry="wf:flow"\n'
            '[graph.bind]\ntag="wf:tag_value"\n',
        )
        g = extract_project(m)["graphs"][0]
        assert [n["name"] for n in g["nodes"]] == ["t"]

    def test_a_graph_factory_is_refused_naming_the_rule(self, tmp_path):
        source = "def build(dep):\n    raise RuntimeError('never called')\n\nvalue = 1\n"
        m = project(
            tmp_path,
            source,
            '[project]\nname="d"\n[[graph]]\nname="g"\nentry="wf:build"\n'
            '[graph.bind]\ndep="wf:value"\n',
        )
        with pytest.raises(
            ExtractError, match="graph 'g'.*plain function.*guide 05"
        ):  # bound or not
            extract_project(m)


class TestFailures:
    def test_construction_error_names_the_graph(self, tmp_path):
        source = (
            "from operonx.core import graph\n\n@graph\ndef flow(x):\n    raise ValueError('nope')\n"
        )
        m = project(tmp_path, source, LINEAR_MANIFEST)
        with pytest.raises(ExtractError, match="graph 'flow'.*nope"):
            extract_project(m)

    def test_non_callable_entry(self, tmp_path):
        m = project(tmp_path, "flow = 42\n", LINEAR_MANIFEST)
        with pytest.raises(ExtractError):
            extract_project(m)


def test_extracted_graph_still_runs(tmp_path):
    """Extraction must not leave the graph in a state that cannot execute."""
    m = project(tmp_path, LINEAR, LINEAR_MANIFEST)
    built = build_entry(m.graphs[0], m.root)

    async def go():
        return await ExecOp(built).run(inputs={"x": 4})

    import asyncio

    assert asyncio.run(go())["z"] == 10


SHOW = """
from operonx.core import END, PARENT, START, graph, op

@op(show_keys="text")
def declared(x: int):
    return {"text": str(x), "n": x}

@op
def passthrough(text: str, n: int):
    # `text` goes in and comes out: plumbing. `flag` is this op's product.
    return {"text": text, "flag": n > 1, "n": n}

@op
def rare(text: str, flag: bool):
    # `text` is produced by two other ops; `verdict` only here.
    return {"verdict": flag, "text": text}

@op
def sink(verdict: bool, text: str):
    return {"done": verdict}

@graph
def flow(x):
    a = declared(x=x, show_keys=["n", "text"])
    b = passthrough(text=a["text"], n=a["n"])
    c = rare(text=b["text"], flag=b["flag"])
    d = sink(verdict=c["verdict"], text=c["text"])
    d["done"] >> PARENT["done"]
    START >> a >> b >> c >> d >> END
"""


class TestShowKeys:
    def _nodes(self, tmp_path):
        ir = extract_project(project(tmp_path, SHOW, LINEAR_MANIFEST))
        return {n["name"]: n for n in ir["graphs"][0]["nodes"]}

    def test_call_site_declaration_rides_the_ir(self, tmp_path):
        assert self._nodes(tmp_path)["a"]["show_keys"] == ["n", "text"]

    def test_auto_drops_passthrough_keys(self, tmp_path):
        # text and n go in and come out; flag is the one left
        assert self._nodes(tmp_path)["b"]["show_keys"] == ["flag"]

    def test_auto_prefers_the_rarest_key(self, tmp_path):
        # text is output by three ops, verdict by one
        assert self._nodes(tmp_path)["c"]["show_keys"] == ["verdict"]

    def test_auto_picks_exactly_one(self, tmp_path):
        nodes = self._nodes(tmp_path)
        assert all(len(nodes[k]["show_keys"]) == 1 for k in ("b", "c", "d"))

    def test_plain_case(self, tmp_path):
        assert self._nodes(tmp_path)["d"]["show_keys"] == ["done"]


def test_the_ir_carries_services_and_jobs_from_the_application_layer(tmp_path):
    src = """
from operonx.app import JobOp, ServiceOp, http, operon
from operonx.app.serve import egress, ingress
from operonx.core import graph, op, START, END

@op(bound="sync")
def echo(item: str = ""):
    return {"out": item}

@graph
def door():
    src = ingress()
    e = echo(item=src["item"])
    out = egress(item=e["out"])
    START >> src >> e >> out >> END

@operon("app-demo")
def app_demo():
    ServiceOp("echo", http("POST", "/echo"), graph=door)
    JobOp("echo_all", graph=door, items="in.jsonl", record_dir="records")
"""
    manifest = project(
        tmp_path,
        src,
        """
[project]
name = "app-demo"
app  = "wf:app_demo"

[[graph]]
name  = "door"
entry = "wf:door"
""",
    )
    ir = extract_project(manifest)
    assert ir["application"] is True
    assert [(s["name"], s["kind"]) for s in ir["services"]] == [("echo", "http")]
    (job,) = ir["jobs"]
    assert job["name"] == "echo_all" and job["kind"] == "job" and job["items"] == "in.jsonl"
    assert job["record_dir"] == str(manifest.root / "records")


def test_a_job_handed_a_built_graph_is_drawn_not_run(tmp_path):
    # JobOp(graph=score(item=PARENT, …)) is allowed: calling that instance again would run it
    src = '''
from operonx.app import JobOp, operon
from operonx.core import END, PARENT, START, graph, op

@op
def load(item: dict = None):
    return {"text": item["text"]}

@graph
def score(item: dict):
    """Score one call."""
    START >> load(item=item) >> END

@operon("built-demo")
def built_demo():
    JobOp("score_all", graph=score(item=PARENT, name="score"), items="in.jsonl")
'''
    manifest = project(
        tmp_path,
        src,
        """
[project]
name = "built-demo"
app  = "wf:built_demo"
""",
    )
    ir = extract_project(manifest)
    (g,) = [g for g in ir["graphs"] if g["name"] == "score"]
    assert g["entry"].endswith(":score") and g["description"] == "Score one call."
    assert [n["name"] for n in g["nodes"]] == ["load"]


THREE_TO_ONE = """
from operonx.core import END, PARENT, START, graph, op
from operonx.core.ops.flow import if_

@op
def score(x: int = 0):
    return {"s": x}

@op
def review(s: int = 0):
    return {"r": s}

@op
def reject(s: int = 0):
    return {"r": -s}

@graph
def flow(x):
    sc = score(x=x)
    rv = review(s=sc["s"])
    rj = reject(s=sc["s"])
    START >> sc >> (if_(sc["s"] >= 90, rv).if_(sc["s"] <= 10, rv)
                    .if_(sc["s"] == 50, rv).else_(rj))
    [rv, rj] >> END
"""


class TestBranchEdges:
    """operonx keeps one edge per pair; the IR keeps one edge per ROUTE."""

    def _graph(self, tmp_path):
        return extract_project(project(tmp_path, THREE_TO_ONE, LINEAR_MANIFEST))["graphs"][0]

    def test_three_conditions_to_one_target_are_three_edges(self, tmp_path):
        g = self._graph(tmp_path)
        router = next(n for n in g["nodes"] if n.get("routes"))
        to_rv = [e for e in g["edges"] if e["from"] == router["name"] and e["to"] == "rv"]
        assert len(to_rv) == 3
        assert len({e["id"] for e in to_rv}) == 3
        assert [e["route"] for e in to_rv] == [0, 1, 2]
        assert len({e["label"] for e in to_rv}) == 3
        assert all(e["kind"] == "branch" for e in to_rv)
        else_edge = [e for e in g["edges"] if e["from"] == router["name"] and e["to"] == "rj"]
        assert [e["label"] for e in else_edge] == ["else"]

    def test_every_edge_has_a_unique_id_and_plain_edges_are_untouched(self, tmp_path):
        g = self._graph(tmp_path)
        ids = [e["id"] for e in g["edges"]]
        assert len(ids) == len(set(ids))
        plain = [e for e in g["edges"] if e["from"] == "sc"]
        assert plain and all("kind" not in e and e["id"] == f"sc->{e['to']}" for e in plain)


AGENT = """
from operonx import END, START, graph
from operonx.agents import Agent, AgentOp, Model, tool

@tool(readonly=True)
def order_status(order_id: str) -> str:
    \"\"\"The shipping status of an order.

    Args:
        order_id: The order's id.
    \"\"\"
    return "shipped"

@tool(destructive=True, approval="always")
def refund(order_id: str, amount: int) -> str:
    \"\"\"Refund an order.\"\"\"
    return "refunded"

SUPPORT = Agent(name="support", model=Model("assistant", fallback=["backup"]),
                tools=[order_status, refund])

@graph
def flow(question):
    a = AgentOp.of(agent=SUPPORT, input=question)
    START >> a >> END
"""


AGENT_TOOLS = """
from operonx import END, START, graph, op
from operonx.agents import Agent, AgentOp, Model, UsageLimits, tool

@tool(readonly=True)
def order_status(order_id: str) -> str:
    \"\"\"The shipping status of an order.\"\"\"
    return "shipped"

@op
def lookup(order_id: str) -> dict:
    \"\"\"Look an order up.\"\"\"
    return {"row": order_id}

@op
def fetch(url: str) -> dict:
    return {"html": url}

@op
def visible(html: str) -> dict:
    return {"text": html}

@graph
def read_page(url: str):
    \"\"\"Read a page.\"\"\"
    f = fetch(url=url)
    v = visible(html=f["html"])
    START >> f >> v >> END

@op
def refund_op(order_id: str) -> dict:
    \"\"\"Refund an order.\"\"\"
    return {"done": True}

SUPPORT = Agent(name="support", model=Model("assistant"), instructions="Help.",
                tools=[order_status, lookup, tool(read_page, readonly=True),
                       tool(refund_op, destructive=True)],
                limits=UsageLimits(turns=4))

@graph
def flow(question):
    a = AgentOp.of(agent=SUPPORT, input=question)
    START >> a >> END
"""


AGENT_NESTED = """
from operonx import END, START, graph
from operonx.agents import Agent, AgentOp, InMemorySession, Model, agent_tool, tool

@tool(destructive=True)
def refund(order_id: str) -> str:
    \"\"\"Refund an order.\"\"\"
    return "refunded"

BILLING = Agent(name="billing", model=Model("assistant"), tools=[refund])

SUPPORT = Agent(name="support", model=Model("assistant"),
                tools=[agent_tool(BILLING, name="ask_billing", description="Ask billing.")])

_store = {}

def conversations(session_id):
    \"\"\"Each customer's conversation, kept in memory.\"\"\"
    return _store.setdefault(session_id, InMemorySession())

@graph
def flow(question):
    a = AgentOp.of(agent=SUPPORT, input=question, sessions=conversations)
    START >> a >> END
"""


class TestAgentOp:
    """An agent op's node says which agent it runs, on which models, with which tools."""

    def test_the_node_lists_the_agents_tools(self, tmp_path):
        pytest.importorskip("operonx_agents")
        ir = extract_project(project(tmp_path, AGENT, LINEAR_MANIFEST))
        (node,) = [n for n in ir["graphs"][0]["nodes"] if n.get("op_type") == "agent"]
        assert node["agent"]["name"] == "support"
        assert node["agent"]["model"] == ["assistant", "backup"]
        assert node["resource"] == ["assistant", "backup"]
        keys = ("name", "description", "readonly", "destructive", "approval")
        assert [{k: t[k] for k in keys} for t in node["agent"]["tools"]] == [
            {"name": "order_status", "description": "The shipping status of an order.",
             "readonly": True, "destructive": False, "approval": "never"},
            {"name": "refund", "description": "Refund an order.",
             "readonly": False, "destructive": True, "approval": "always"},
        ]  # fmt: skip
        json.dumps(ir)

    def test_the_agents_parts_are_real_ops(self, tmp_path):
        agents = pytest.importorskip("operonx_agents")
        if not hasattr(agents.Agent, "describe"):
            pytest.skip("operonx-agents < 0.2: no op or graph tools")
        ir = extract_project(project(tmp_path, AGENT_TOOLS, LINEAR_MANIFEST))
        (node,) = [n for n in ir["graphs"][0]["nodes"] if n.get("op_type") == "agent"]
        a = node["agent"]
        assert a["instructions"] == {"text": "Help.", "dynamic": False, "from": None}
        assert a["limits"] == {"turns": 4} and a["session"] is False
        by = {t["name"]: t for t in a["tools"]}
        assert [by[n]["kind"] for n in ("order_status", "lookup", "read_page")] == [
            "function",
            "op",
            "graph",
        ]
        assert by["refund_op"]["policy"] == "ask", "destructive asks by default"
        assert "graph" not in node, "an agent opens onto its parts, not a loop"
        parts = {p["name"]: p for p in node["parts"]}
        # the model first, then each tool in order; no session store, no memory
        assert [(p["part"], p["name"]) for p in node["parts"]] == [
            ("model", "assistant"),
            ("tool", "order_status"),
            ("tool", "lookup"),
            ("tool", "read_page"),
            ("tool", "refund_op"),
        ]
        assert (parts["assistant"]["kind"], parts["assistant"]["resource"]) == (
            "LLMOp",
            ["assistant"],
        )
        # each tool is the op it is: a @graph opens onto its graph, an @op shows its code
        assert [parts[n]["kind"] for n in ("order_status", "lookup", "read_page")] == [
            "FuncOp",
            "FuncOp",
            "GraphOp",
        ]
        assert [m["name"] for m in parts["read_page"]["graph"]["nodes"]] == ["f", "v"]
        assert "def lookup" in parts["lookup"]["code"]
        assert "def order_status" in parts["order_status"]["code"]
        assert parts["refund_op"]["tool"]["policy"] == "ask"
        assert all(p["id"].startswith(node["id"] + ".") for p in node["parts"])
        # each part's kind of block: the model an llm, a tool the kind of what backs it
        assert node["block_kind"] == "agent"
        assert [p["block_kind"] for p in node["parts"]] == [
            "llm",
            "transform",
            "transform",
            "graph",
            "transform",
        ]
        json.dumps(ir)

    def test_an_agent_tool_brings_its_parts_and_a_session_its_memory(self, tmp_path):
        agents = pytest.importorskip("operonx_agents")
        if not hasattr(agents.Agent, "describe"):
            pytest.skip("operonx-agents < 0.2: no op or graph tools")
        ir = extract_project(project(tmp_path, AGENT_NESTED, LINEAR_MANIFEST))
        (node,) = [n for n in ir["graphs"][0]["nodes"] if n.get("op_type") == "agent"]
        assert [(p["part"], p["name"]) for p in node["parts"]] == [
            ("model", "assistant"),
            ("memory", "conversations"),
            ("tool", "ask_billing"),
        ]
        assert node["parts"][1]["description"] == "Each customer's conversation, kept in memory."
        billing = node["parts"][2]
        assert (billing["kind"], billing["op_type"], billing["agent"]["name"]) == (
            "AgentOp",
            "agent",
            "billing",
        )
        assert [(p["part"], p["name"]) for p in billing["parts"]] == [
            ("model", "assistant"),
            ("tool", "refund"),
        ]
        assert [p["block_kind"] for p in node["parts"]] == ["llm", "memory", "agent"]
        assert [p["block_kind"] for p in billing["parts"]] == ["llm", "transform"]
        json.dumps(ir)

    def test_an_op_without_an_agent_has_no_agent_entry(self, tmp_path):
        ir = extract_project(project(tmp_path, LINEAR, LINEAR_MANIFEST))
        assert all("agent" not in n for n in ir["graphs"][0]["nodes"])


ENDED = """
from operonx.core import END, PARENT, START, graph, op

@op
def work(x: int):
    return {"y": x + 1}

@op
def close(x: int = 0):
    return {}

@graph
def flow(x):
    w = work(x=x)
    c = close(x=x)
    START >> w >> END
    END >> c
"""


def test_the_op_after_end_is_carried_apart_from_the_exits(tmp_path):
    """`END >> op` (operonx 1.20): the canvas draws it after the END
    terminal, wired from it — not as an exit, not as an entry."""
    ir = extract_project(project(tmp_path, ENDED, LINEAR_MANIFEST))
    g = ir["graphs"][0]
    assert g["finals"] == ["c"]
    assert g["exits"] == ["w"] and g["entries"] == ["w"]
    assert "c" in {n["name"] for n in g["nodes"]}


STORES = """
from operonx import Store
from operonx.core import END, PARENT, START, graph, op

INBOX = Store("inbox", resource="store:main")
EVENTS = Store("events", resource="store:main")

@INBOX.writes
def keep(db, rows: list) -> int:
    \"\"\"Keep the new rows.\"\"\"
    return len(rows)

@INBOX.reads
def waiting(db) -> list:
    return []

@EVENTS.reads
def happened(db) -> list:
    return []

@op
def feed(tick: int):
    return {"items": waiting() + happened()}

@graph
def ingest(rows):
    \"\"\"Fetch the news and keep it.

    A second paragraph nobody shows.\"\"\"
    k = keep(rows=rows)
    START >> k >> END

@graph
def pages(tick):
    f = feed(tick=tick)
    START >> f >> END
"""

STORES_MANIFEST = (
    '[project]\nname="d"\n[[graph]]\nname="ingest"\nentry="wf:ingest"\n[[graph]]\nname="pages"\nentry="wf:pages"\n'
    '[stores.inbox]\ndescription = "News waiting\\n  for the CIO."\n[stores.audit]\ndescription = "Who did what."\n'
)


def test_a_flow_says_what_it_is_for_and_ops_say_their_stores(tmp_path):
    """PROJECT_DECLARATIONS_PLAN D2: a graph's docstring is its description; the stores an op's
    operations touch reach the node; `stores` lists every store with who reads and writes it,
    described from `[stores.*]`."""
    ir = extract_project(project(tmp_path, STORES, STORES_MANIFEST))
    by = {g["name"]: g for g in ir["graphs"]}
    assert by["ingest"]["description"] == "Fetch the news and keep it."
    assert "description" not in by["pages"]  # nobody described it
    assert (
        by["ingest"]["nodes"][0]["writes"] == ["inbox"] and "reads" not in by["ingest"]["nodes"][0]
    )
    assert by["pages"]["nodes"][0]["reads"] == ["events", "inbox"]
    stores = {s["name"]: s for s in ir["stores"]}
    assert list(stores) == ["audit", "events", "inbox"]
    assert stores["inbox"]["description"] == "News waiting for the CIO."
    assert stores["inbox"]["writers"] == [{"graph": "ingest", "op": "ingest.k"}]
    assert stores["inbox"]["readers"] == [{"graph": "pages", "op": "pages.f"}]
    assert stores["events"] == {
        "name": "events",
        "description": "",
        "readers": [{"graph": "pages", "op": "pages.f"}],
        "writers": [],
        "resource": "store:main",
        "tables": [],
    }
    assert (
        stores["audit"]["readers"] == [] and stores["audit"]["writers"] == []
    )  # described, used by no op


def test_a_project_with_no_stores_has_an_empty_list(tmp_path):
    assert extract_project(project(tmp_path, LINEAR, LINEAR_MANIFEST))["stores"] == []


LANE = """
from operonx.core import END, START, graph, op
from operonx.core.ops import if_

@op
async def hear():
    yield {"kind": "new"}

@op
def think(kind):
    return {"out": kind}

@graph(lane=True)
def answer(kind):
    t = think(kind=kind)
    START >> t >> END

@graph
def flow():
    h = hear()
    said = answer(kind=h["kind"])
    START >> h >> if_(h["kind"] == "new", said).else_(said.hold)
    said >> END
"""


def test_a_lane_and_what_acts_on_it(tmp_path):
    (g,) = extract_project(project(tmp_path, LANE, LINEAR_MANIFEST))["graphs"]
    nodes = {n["name"]: n for n in g["nodes"]}
    assert nodes["said"]["lane"] is True and "lane" not in nodes["h"]
    (acts,) = [n for n in nodes.values() if "acts_on" in n]
    assert (acts["acts_on"], acts["action"], acts["block_kind"]) == ("said", "hold", "branch")
