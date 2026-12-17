"""`ServiceOp(variants=...)`: one door, one drawn graph, its variants listed.

The application declares the door (`[[serve]]` in operonx.toml was removed in
operonx 2); the extractor draws the door's graph once, unbound, and lists the
variants a run picks from.
"""

from __future__ import annotations

import textwrap
import uuid

import pytest

from operonx.ir.extract import extract_project
from operonx.ir.manifest import Manifest

# -- the application declared in Python -----------------------------------

APP_MODULE = """
from operonx.app import ServiceOp, http, operon
from operonx.app.serve import egress, ingress
from operonx.core import END, START, graph, op


@op(bound="sync")
def shout(item: str = "", style=None) -> dict:
    return {"reply": style(item)}


@graph
def door(style):
    src = ingress()
    loud = shout(item=src["item"], style=style)
    out = egress(item=loud["reply"])
    START >> src >> loud >> out >> END


@operon
def declared():
    ServiceOp("greet", http("POST", "/greet"), graph=door,
              variants={"loud": dict(style=str.upper), "quiet": dict(style=str.lower)})
"""


@pytest.fixture(scope="module")
def declared(tmp_path_factory):
    root = tmp_path_factory.mktemp("declared")
    tag = uuid.uuid4().hex[:6]
    (root / f"appmod_{tag}.py").write_text(textwrap.dedent(APP_MODULE), encoding="utf-8")
    (root / "operonx.toml").write_text(
        f'[project]\nname = "declared"\napp = "appmod_{tag}:declared"\n', encoding="utf-8"
    )
    return root


def test_a_manifest_that_points_at_an_app_loads_with_no_graphs_of_its_own(declared):
    m = Manifest.load(declared)
    assert m.app.endswith(":declared") and m.graphs == ()


def test_the_graphs_and_doors_come_from_the_application(declared):
    ir = extract_project(Manifest.load(declared))
    # a door's variants are ONE graph, named as its runs are, its variants listed
    assert [g["name"] for g in ir["graphs"]] == ["door"]
    assert ir["graphs"][0]["variants"] == ["loud", "quiet"]
    greet = ir["services"][0]
    assert greet["variants"] == ["loud", "quiet"]
    # the doors are the graph's own ops, which say what they are
    roles = {n["name"]: n.get("serve_role") for n in ir["graphs"][0]["nodes"]}
    assert roles["src"] == "ingress" and roles["out"] == "egress" and roles["loud"] is None


#: The door's graph run by a job too, handed over built with its parameters, as the jobs
#: guide writes it; and another graph only a job runs, built so.
BUILT_MODULE = APP_MODULE.replace("from operonx.core import END, START, graph, op", "from operonx.core import END, START, ExecOp, graph, op") + """

@graph
def plain(style):
    said = shout(item="a", style=style)
    START >> said >> END


@operon
def built():
    ServiceOp("greet", http("POST", "/greet"), graph=door,
              variants={"loud": dict(style=str.upper), "quiet": dict(style=str.lower)})
    JobOp("nightly", graph=ExecOp(door, params={"style": str.upper}), items=[{"item": "a"}])
    JobOp("plainly", graph=ExecOp(plain, params={"style": str.lower}), items=[{"n": 1}])
"""  # fmt: skip


def test_a_graph_a_job_is_handed_built_is_its_graph_function_s_once(tmp_path):
    """One graph function is one graph in the IR, whatever it is built with: a job's
    ``ExecOp(door, params=...)`` adds nothing beside the door's variants, and a graph only a
    job runs built is named after its function, not ``ExecOp('plain')``."""
    tag = uuid.uuid4().hex[:6]
    module = BUILT_MODULE.replace("from operonx.app import", "from operonx.app import JobOp,")
    (tmp_path / f"builtmod_{tag}.py").write_text(textwrap.dedent(module), encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        f'[project]\nname = "built"\napp = "builtmod_{tag}:built"\n', encoding="utf-8"
    )
    ir = extract_project(Manifest.load(tmp_path))
    names = [g["name"] for g in ir["graphs"]]
    assert sorted(names) == ["door", "plain"], names
    (door,) = [g for g in ir["graphs"] if g["name"] == "door"]
    assert door["variants"] == ["loud", "quiet"]


def test_the_anchor_walk_never_enters_a_skipped_folder(tmp_path, monkeypatch):
    """A project's .operonx holds a folder per run (2 million on mr-finance):
    the walk is pruned, so it is never listed, let alone read."""
    from operonx.ir import extract as X

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "flow.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / ".operonx" / "runs" / "r1").mkdir(parents=True)
    (tmp_path / ".operonx" / "runs" / "r1" / "junk.py").write_text("x = 1\n", encoding="utf-8")
    import os

    entered = []
    real = os.walk
    monkeypatch.setattr(
        os,
        "walk",
        lambda top, *a, **k: (
            (entered.append(d) or (d, dn, fn)) for d, dn, fn in real(top, *a, **k)
        ),
    )
    assert X._python_files(tmp_path) == [tmp_path / "pkg" / "flow.py"]
    assert not any(".operonx" in d for d in entered)
