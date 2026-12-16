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
    assert ir["ir_version"] == IR_VERSION == 2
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
    assert by_path["shop/main"]["steps"] == ["shop/books/close"]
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
