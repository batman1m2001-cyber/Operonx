"""`Service(variants=...)`: one door, one drawn graph, its variants listed.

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
from operonx.app import Application, Service, http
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


APP = Application(
    "declared",
    services=[Service("greet", http("POST", "/greet"), graph=door,
                      variants={"loud": dict(style=str.upper), "quiet": dict(style=str.lower)})],
)
"""


@pytest.fixture(scope="module")
def declared(tmp_path_factory):
    root = tmp_path_factory.mktemp("declared")
    tag = uuid.uuid4().hex[:6]
    (root / f"appmod_{tag}.py").write_text(textwrap.dedent(APP_MODULE), encoding="utf-8")
    (root / "operonx.toml").write_text(
        f'[project]\nname = "declared"\napp = "appmod_{tag}:APP"\n', encoding="utf-8"
    )
    return root


def test_a_manifest_that_points_at_an_app_loads_with_no_graphs_of_its_own(declared):
    m = Manifest.load(declared)
    assert m.app.endswith(":APP") and m.graphs == ()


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
