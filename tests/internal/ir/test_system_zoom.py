"""IR 2 (``V2_SYSTEM_PLAN.md`` §3, "In the IR"): the system zoom, ``system``,
and ``source`` on a held graph."""

from __future__ import annotations

import sys
import uuid

import pytest

from operonx.ir.extract import IR_VERSION, extract_project
from operonx.ir.manifest import Manifest

pytestmark = pytest.mark.unit

SRC = """
from operonx.app import JobOp, ServiceOp, asgi, http, operon, schedule
from operonx.core import END, START, GraphOp, graph, op

@op(bound="sync")
def double(x: int = 0) -> dict:
    return {"y": x * 2}

@graph
def inner(x: int = 0):
    d = double(x=x)
    START >> d >> END

@graph
def outer(x: int = 0):
    i = inner(x=x)
    with GraphOp(name="by_hand") as h:
        e = double(x=x)
        START >> e >> END
    START >> i >> h >> END

def warm():
    pass

def change(row):
    pass

async def admin(scope, receive, send):
    pass

class Gate:  # a middleware that calls `change` on each request: outside any graph
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        change(None)
        await self.app(scope, receive, send)

@operon(description="the books")
def books():
    JobOp("close", graph=outer, items=[{"x": 1}], schedule=schedule(every="1h", port=8501))

@operon("shop", middleware=[Gate], uses=[change, "books/close"])
def shop():
    books()
    ServiceOp("api", http("POST", "/api", port=8500), graph=outer, on_startup=[warm])
    ServiceOp("web", asgi("/", port=8502), app=admin, uses=[change, "books/close"])
    JobOp("main", steps=["close"])
"""

MANIFEST = """
[project]
name = "shop"
app  = "wf:shop"
"""


@pytest.fixture
def project(tmp_path):
    """The project above, under a module name no other test has imported."""
    module = f"zoom_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{module}.py").write_text(SRC, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(MANIFEST.replace("wf:", f"{module}:"), encoding="utf-8")
    yield Manifest.load(tmp_path)
    sys.modules.pop(module, None)


def test_the_system_zoom_is_the_tree(project):
    manifest = project
    module = manifest.app.partition(":")[0]
    ir = extract_project(manifest)
    assert ir["ir_version"] == IR_VERSION == 3
    system = ir["system"]
    assert system["name"] == "shop" and system["source"] == f"{module}:shop"
    assert system["zones"] == [
        {
            "name": "books",
            "path": "shop/books",
            "parent": "shop",
            "source": f"{module}:books",
            "description": "the books",
        }
    ]
    by_path = {e["path"]: e for e in system["entries"]}
    assert list(by_path) == ["shop/books/close", "shop/api", "shop/web", "shop/main"]
    close = by_path["shop/books/close"]
    assert close["zone"] == "shop/books" and close["graph"] == f"{module}:outer"
    assert close["trigger"] == "schedule" and close["schedule"] == {"every": "1h", "port": 8501}
    api = by_path["shop/api"]
    assert (api["kind"], api["trigger"], api["graph"]) == ("service", "http", f"{module}:outer")
    assert api["on_startup"] == [f"{module}:warm"]
    web = by_path["shop/web"]
    assert web["graph"] is None and web["app"] == f"{module}:admin"
    assert web["uses"] == [f"{module}:change", "shop/books/close"]
    assert by_path["shop/main"]["steps"] == [
        {
            "label": "shop/books/close",
            "kind": "entry",
            "entry": "shop/books/close",
            "graph": f"{module}:outer",
            "graph_name": "outer",
        }
    ]
    # what the middleware reaches outside any graph (`@operon(uses=)`): drawn, never run
    assert system["uses"] == [f"{module}:change", "shop/books/close"]


def test_a_held_graph_names_the_graph_function_that_built_it(project):
    manifest = project
    module = manifest.app.partition(":")[0]
    ir = extract_project(manifest)
    (outer,) = [g for g in ir["graphs"] if g["name"] == "outer"]
    held = {n["name"]: n["graph"] for n in outer["nodes"] if isinstance(n.get("graph"), dict)}
    assert held["i"]["source"] == f"{module}:inner"
    assert "source" not in held["by_hand"]  # written `with GraphOp(...)`: no function
    assert "source" not in outer  # the top graph has its entry already


STEPS_SRC = """
from operonx.app import Eval, JobOp, operon
from operonx.core import END, START, graph, op

@op(bound="sync")
def double(x: int = 0) -> dict:
    return {"y": x * 2}

@graph
def scale(x: int = 0):
    d = double(x=x)
    START >> d >> END

@graph
def check(x: int = 0):
    d = double(x=x)
    START >> d >> END

# made outside the @operon: steps only, no entry of their own
prepare = JobOp("prepare", graph=scale)
gate = Eval("gate", graph=check, dataset="cases.jsonl")

@operon("lab")
def lab():
    JobOp("load", graph=scale)
    JobOp("main", steps=[prepare, "load", gate])
"""


def test_a_job_s_steps_name_what_they_run(tmp_path):
    """Each step says what it is and which graph it runs: an inline job, an entry named by
    its address, an eval. ``graph_name`` is the drawn graph's ``name`` when there is one."""
    module = f"steps_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{module}.py").write_text(STEPS_SRC, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        f'[project]\nname = "lab"\napp = "{module}:lab"\n'
        f'[[graph]]\nname = "scale"\nentry = "{module}:scale"\n',
        encoding="utf-8",
    )
    try:
        ir = extract_project(Manifest.load(tmp_path))
    finally:
        sys.modules.pop(module, None)
    (main,) = [e for e in ir["system"]["entries"] if e["name"] == "main"]
    assert main["steps"] == [
        {
            "label": "JobOp('prepare')",
            "kind": "job",
            "entry": None,
            "graph": f"{module}:scale",
            "graph_name": "scale",
        },
        {
            "label": "lab/load",
            "kind": "entry",
            "entry": "lab/load",
            "graph": f"{module}:scale",
            "graph_name": "scale",
        },
        {
            "label": "Eval('gate')",
            "kind": "eval",
            "entry": None,
            "graph": f"{module}:check",
            # no `[[graph]]` names it: drawn because a step runs it
            "graph_name": "check",
        },
    ]
