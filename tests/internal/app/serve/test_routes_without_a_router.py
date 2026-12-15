"""Rule 3 of the blocks plan: a REST controller is not a flow. Each route is its
own ``ServiceOp`` with its own graph (``V2_BLOCKS_PLAN.md`` §2, step 7).

The project here has the shape of mr-finance's ledger: six http routes on one
port. In the 1.57 form they share one router graph and a route picks its
``action``; in the 2.0 form each route runs a small graph of its own. Served
together, both answer every request the same."""

from __future__ import annotations

import sys
import textwrap
import uuid

import pytest

from operonx.app import Application

pytestmark = pytest.mark.unit

PORT = 8131

OPS = """
from typing import List, Optional

from operonx.core import op


@op(bound="sync")
def book(owner=None, month=None) -> dict:
    return {"accounts": [owner or "all"], "month": month, "transactions": []}


@op(bound="sync")
def proof(id: int = 0) -> dict:
    return {"id": id, "proofs": [f"receipt-{id}"]}


@op(bound="sync")
def remove(id: int = 0) -> dict:
    return {"removed": id}


@op(bound="sync")
def setup(accounts=None, assets=None) -> dict:
    return {"accounts": len(accounts or []), "assets": len(assets or [])}


@op(bound="sync")
def check(changes=None) -> dict:
    return {"checked": [{"change": c, "ok": "amount" in c} for c in changes or []]}


@op(bound="sync")
def apply(changes=None, source=None) -> dict:
    return {"made": len(changes or []), "source": source}


def book_body(owner: Optional[str] = None, month: Optional[str] = None): ...
def proof_body(id: int): ...
def remove_body(id: int): ...
def setup_body(accounts: Optional[List[dict]] = None, assets: Optional[List[dict]] = None): ...
def check_body(changes: List[dict]): ...
def apply_body(changes: List[dict], source: Optional[str] = None): ...
"""

ROUTER = f"""
from operonx.app import Application, Service, http
from operonx.core import END, START, graph
from operonx.core.ops import if_


@graph
def keep_ledger_flow(
    action="book", owner=None, month=None, id=None, accounts=None, assets=None, changes=None, source=None
):
    read = book(owner=owner, month=month)
    shown = proof(id=id)
    gone = remove(id=id)
    made = setup(accounts=accounts, assets=assets)
    checked = check(changes=changes)
    done = apply(changes=changes, source=source)
    START >> (if_(action == "proof", shown).if_(action == "remove", gone).if_(action == "setup", made)
              .if_(action == "check", checked).if_(action == "apply", done).else_(read))
    read >> END
    shown >> END
    gone >> END
    made >> END
    checked >> END
    done >> END


def _service(name, path, action, body):
    return Service(name, http("POST", path, port={PORT}), graph=keep_ledger_flow,
                   variants={{action: {{"action": action}}}}, body=body)


APP = Application("ledger", services=[
    _service("ledger", "/api/ledger", "book", book_body),
    _service("ledger_proof", "/api/ledger/proof", "proof", proof_body),
    _service("ledger_remove", "/api/ledger/remove", "remove", remove_body),
    _service("ledger_setup", "/api/ledger/setup", "setup", setup_body),
    _service("ledger_check", "/api/ledger/check", "check", check_body),
    _service("ledger_apply", "/api/ledger/apply", "apply", apply_body),
])
"""

ROUTES = f"""
from operonx.app import ServiceOp, http, operon
from operonx.core import END, START, graph


@graph
def read_ledger(owner=None, month=None):
    read = book(owner=owner, month=month)
    START >> read >> END


@graph
def show_proof(id=None):
    shown = proof(id=id)
    START >> shown >> END


@graph
def remove_transaction(id=None):
    gone = remove(id=id)
    START >> gone >> END


@graph
def set_up(accounts=None, assets=None):
    made = setup(accounts=accounts, assets=assets)
    START >> made >> END


@graph
def check_changes(changes=None):
    checked = check(changes=changes)
    START >> checked >> END


@graph
def apply_changes(changes=None, source=None):
    done = apply(changes=changes, source=source)
    START >> done >> END


@operon
def ledger():
    ServiceOp("ledger", http("POST", "/api/ledger", port={PORT}), graph=read_ledger, body=book_body)
    ServiceOp("ledger_proof", http("POST", "/api/ledger/proof", port={PORT}), graph=show_proof, body=proof_body)
    ServiceOp("ledger_remove", http("POST", "/api/ledger/remove", port={PORT}), graph=remove_transaction,
              body=remove_body)
    ServiceOp("ledger_setup", http("POST", "/api/ledger/setup", port={PORT}), graph=set_up, body=setup_body)
    ServiceOp("ledger_check", http("POST", "/api/ledger/check", port={PORT}), graph=check_changes,
              body=check_body)
    ServiceOp("ledger_apply", http("POST", "/api/ledger/apply", port={PORT}), graph=apply_changes,
              body=apply_body)
"""

REQUESTS = [
    ("/api/ledger", {}),
    ("/api/ledger", {"owner": "an", "month": "2026-11"}),
    ("/api/ledger/proof", {"id": 7}),
    ("/api/ledger/proof", {}),  # a required field missing
    ("/api/ledger/remove", {"id": 3}),
    ("/api/ledger/setup", {"accounts": [{"id": "cash"}], "assets": []}),
    ("/api/ledger/setup", {}),
    ("/api/ledger/check", {"changes": [{"amount": 5}, {"note": "x"}]}),
    ("/api/ledger/apply", {"changes": [{"amount": 5}], "source": "bank"}),
    ("/api/ledger/apply", {"changes": []}),
    ("/api/ledger/nope", {}),
]


def _project(root, body, attr):
    name = f"ledger_{uuid.uuid4().hex[:8]}"
    root.mkdir()
    (root / f"{name}.py").write_text(textwrap.dedent(OPS) + textwrap.dedent(body), encoding="utf-8")
    (root / "operonx.toml").write_text(
        f'[project]\nname = "ledger"\napp = "{name}:{attr}"\n', encoding="utf-8"
    )
    return name


@pytest.fixture
def answers(tmp_path, monkeypatch):
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient

    made = []

    def _answers(body, attr):
        root = tmp_path / attr
        made.append(_project(root, body, attr))
        monkeypatch.chdir(root)
        app = Application.find(root)
        with TestClient(app.asgi(port=PORT)) as client:
            got = []
            for path, req in REQUESTS:
                r = client.post(path, json=req)
                got.append((path, r.status_code, r.json() if r.status_code == 200 else None))
        return app, got

    yield _answers
    for name in made:
        sys.modules.pop(name, None)
    sys.path[:] = [p for p in sys.path if not p.startswith(str(tmp_path))]


def test_each_route_runs_its_own_graph_and_answers_as_the_router_did(answers):
    _, router = answers(ROUTER, "APP")
    app, routes = answers(ROUTES, "ledger")
    assert routes == router
    ok = [a for a in routes if a[1] == 200]
    assert len(ok) == 9  # every route answered, the refused ones refused alike
    assert ok[2] == ("/api/ledger/proof", 200, {"id": 7, "proofs": ["receipt-7"]})
    assert [s.name for s in app.services] == [
        "ledger",
        "ledger_proof",
        "ledger_remove",
        "ledger_setup",
        "ledger_check",
        "ledger_apply",
    ]
    # one graph for each route, and no action input left
    graphs = {s.name: s.graph for s in app.services}
    assert len({id(g) for g in graphs.values()}) == 6
