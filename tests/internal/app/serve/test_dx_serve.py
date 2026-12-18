"""DX_PLAN X5: a health route on every listener, --port for one listener,
and what --reload watches."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from operonx import END, START, graph, op
from operonx.app import ManifestError, ServiceOp, http, operon, webhook
from operonx.app.serve import egress, ingress
from operonx.app.serve.app import build_app, serve_manifest
from operonx.cli.serve import _snapshot

pytestmark = pytest.mark.unit


@op
def echo(item: dict = None) -> dict:
    return {"out": item}


@graph
def g():
    src = ingress()
    e = echo(item=src["item"])
    out = egress(item=e["out"])
    START >> src >> e >> out >> END


def test_every_listener_answers_healthz():
    services = [
        ServiceOp("a", http("POST", "/a", port=8841), graph=g),
        ServiceOp("b", webhook("/b", port=8841), graph=g),
    ]
    with TestClient(build_app(services)) as client:
        reply = client.get("/healthz")
    assert reply.status_code == 200
    assert reply.json() == {"ok": True, "services": ["a", "b"]}


def test_a_service_on_healthz_keeps_it():
    service = ServiceOp("health", http("GET", "/healthz", port=8842), graph=g)
    with TestClient(build_app((service,))) as client:
        reply = client.get("/healthz")
    assert reply.json() != {"ok": True, "services": ["health"]}


def test_port_binds_one_listener_only():
    @operon("t")
    def t():
        ServiceOp("a", http("POST", "/a", port=8843), graph=g)
        ServiceOp("b", http("POST", "/b", port=8844), graph=g)

    with pytest.raises(ManifestError, match="--port binds one listener"):
        serve_manifest(t._application().manifest, port=9000)


def test_reload_watches_project_files_not_environments(tmp_path):
    (tmp_path / "app.py").write_text("x = 1\n")
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "dep.py").write_text("y = 1\n")
    seen = _snapshot(tmp_path)
    assert [p.rsplit("/", 1)[1] for p in seen] == ["app.py"]
