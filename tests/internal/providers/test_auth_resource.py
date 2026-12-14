"""The ``auth`` kind (``docs/V2_BLOCK_CONTRACTS.md``, ``auth``): the ``auth:<name>`` resource,
the token to call out with, named by a model's ``api_key`` or an ``http:`` resource's ``auth``.

One category whose ``api_type`` is the backend (``keycloak``, ``oauth2``), as ``llm:`` has
several. The 1.57 categories ``keycloak:`` and ``oauth2:`` are read on, each with one
deprecation warning, and a key declared by one name is found by the other as one instance.

The contract gives ``auth`` no node ("it is rarely a node"): the kind stays ``planned`` in
``operonx blocks --json``. Who may call (a ``trigger`` naming an ``auth:``) is not built.

The use: qc-snatcher's ``oauth2:databricks`` (its ``resources.yaml``), named by its models'
``api_key``, written ``auth:databricks``; a local server stands in for the token endpoint and for
an API called with the token through ``http:``.
"""

from __future__ import annotations

import base64
import json
import textwrap
import threading
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from operonx import END, PARENT, START, ExecOp, graph, op
from operonx.cli.blocks import blocks
from operonx.core.registry import REGISTRY, ResourceHub
from operonx.core.registry import config_registry as cr
from operonx.providers.auth import (
    AuthConfig,
    AuthType,
    KeycloakTokenConfig,
    OAuth2TokenConfig,
    OAuth2TokenProvider,
    create_auth,
)
from operonx.providers.http import HttpConfig
from operonx.providers.ops.http import HttpOp

pytestmark = pytest.mark.unit

TOKENS: list = []


class _Handler(BaseHTTPRequestHandler):
    """``POST /oidc/v1/token`` gives a token to the client ``qc`` (HTTP basic auth), a 401 to
    anyone else; ``GET /api/jobs`` answers 200 to that token and 401 to any other."""

    def _answer(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        form = self.rfile.read(length).decode()
        basic = base64.b64decode(self.headers["Authorization"].split()[1]).decode()
        if basic.split(":")[0] != "qc" or "grant_type=client_credentials" not in form:
            self._answer(401, {"error": "invalid_client"})
            return
        token = f"tok-{len(TOKENS) + 1}"
        TOKENS.append(token)
        self._answer(200, {"access_token": token, "expires_in": 3600})

    def do_GET(self) -> None:
        if self.headers.get("Authorization") != f"Bearer {TOKENS[-1] if TOKENS else ''}":
            self._answer(401, {"error": "unauthorized"})
            return
        self._answer(200, {"jobs": [{"id": 7, "name": "qc_score"}]})

    def log_message(self, *args) -> None:
        pass


@pytest.fixture(scope="module")
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)
        OAuth2TokenProvider.shutdown_all()


@pytest.fixture(autouse=True)
def fresh_warnings(monkeypatch):
    monkeypatch.setattr(cr, "_WARNED", set())


@pytest.fixture
def installed():
    before = ResourceHub._instance

    def install(tmp_path, yaml: str) -> ResourceHub:
        (tmp_path / "resources.yaml").write_text(textwrap.dedent(yaml), encoding="utf-8")
        hub = ResourceHub.from_yaml(str(tmp_path / "resources.yaml"))
        ResourceHub.set_instance(hub)
        return hub

    try:
        TOKENS.clear()
        yield install
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


def _renames(record) -> list:
    return [str(w.message) for w in record if issubclass(w.category, DeprecationWarning)]


# ─── the contract ───────────────────────────────────────────────────────


def test_the_auth_kind_has_one_category_and_reads_its_two_old_names():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "auth"]
    assert (kind["tier"], kind["resource_category"], kind["built_on"]) == (
        "composite", "auth", ["http"],
    )  # fmt: skip
    assert kind["category_1x"] == ["keycloak", "oauth2"]
    assert (kind["status"], kind["classes"]) == ("planned", [])  # no node: rarely one
    assert REGISTRY.get_class("auth") is AuthConfig
    assert REGISTRY.get_class("keycloak") is KeycloakTokenConfig
    assert REGISTRY.get_class("oauth2") is OAuth2TokenConfig
    assert {k: v for k, v in cr.RENAMED_CATEGORIES.items() if v == "auth"} == {
        "keycloak": "auth",
        "oauth2": "auth",
    }
    assert cr.other_names("auth:x") == ("keycloak:x", "oauth2:x")
    assert cr.other_names("oauth2:x") == ("auth:x",)


def test_an_auth_resource_names_its_backend_by_api_type():
    common = {"token_url": "https://t/oidc/v1/token", "client_id": "c", "client_secret": "s"}
    made = AuthConfig.create_config({"api_type": "oauth2", **common})
    assert type(made) is OAuth2TokenConfig and made.api_type is AuthType.OAUTH2
    made = AuthConfig.create_config(
        {"api_type": "keycloak", "url": "u", "name": "n", "secret": "s"}
    )
    assert type(made) is KeycloakTokenConfig and made.api_type is AuthType.KEYCLOAK
    with pytest.raises(ValueError, match="api_type: keycloak or oauth2"):
        AuthConfig.create_config(common)
    # under its 1.57 category a backend's config needs no api_type
    assert OAuth2TokenConfig.create_config(common).api_type is AuthType.OAUTH2
    # one factory for the category: the provider of the backend named
    assert type(create_auth(OAuth2TokenConfig(**common))) is OAuth2TokenProvider


def test_an_http_resource_names_an_auth_resource_only():
    assert HttpConfig(base_url="https://x", auth="auth:databricks").auth == "auth:databricks"
    assert HttpConfig(base_url="https://x", auth="oauth2:databricks").auth == "oauth2:databricks"
    with pytest.raises(ValueError, match="auth:<name>"):
        HttpConfig(base_url="https://x", auth="Bearer abc")


def test_each_old_name_warns_once_and_finds_the_same_instance(installed, tmp_path, server):
    hub = installed(
        tmp_path,
        f"""
        oauth2:databricks:
          token_url: {server}/oidc/v1/token
          client_id: qc
          client_secret: s
        keycloak:identity:
          url: {server}/connect
          name: app
          secret: s
        """,
    )
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        old = hub.get("oauth2:databricks")
        assert hub.get("auth:databricks") is old
        assert hub.get("oauth2:databricks") is old
        assert type(hub.get_config("auth:identity")) is KeycloakTokenConfig
    messages = _renames(record)
    assert len(messages) == 2
    assert "'oauth2' is 'auth'" in messages[0] and "'keycloak' is 'auth'" in messages[1]


# ─── the use: qc-snatcher's Databricks token, as auth:databricks ────────


def _qc_resources(server: str, client_id: str = "qc") -> str:
    return f"""
        auth:databricks:
          api_type: oauth2
          token_url: {server}/oidc/v1/token
          client_id: {client_id}
          client_secret: s
          scope: all-apis
          refresh_interval: 600
        llm:db-gemini-3-flash:
          api_type: db-gemini
          api_key: auth:databricks
          base_url: {server}/ai-gateway/mlflow/v1
          model: system.ai.gemini-3-flash
        http:workspace:
          base_url: {server}
          auth: auth:databricks
    """


@op
def told(failed: dict = None):
    return {"type": failed["type"]}


@graph
def list_jobs():
    jobs = HttpOp.of(resource="http:workspace", method="GET", path="/api/jobs")
    handler = told()
    jobs.on_error(handler)
    jobs["body"] >> PARENT["body"]
    handler["type"] >> PARENT["type"]
    START >> jobs >> END


async def test_qc_snatcher_s_models_and_an_api_take_the_token_of_auth_databricks(
    installed, tmp_path, server
):
    hub = installed(tmp_path, _qc_resources(server))
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        model = hub.get("llm:db-gemini-3-flash")
        out = await ExecOp(list_jobs, errors="raise").invoke({})
    assert _renames(record) == []  # nothing old is written
    assert model.config.api_key == "tok-1"
    assert out["body"] == {"jobs": [{"id": 7, "name": "qc_score"}]}
    assert TOKENS == ["tok-1"]  # one token, shared by the model and the API


async def test_a_token_the_endpoint_refuses_is_denied_on_the_error_edge(
    installed, tmp_path, server
):
    installed(tmp_path, _qc_resources(server, client_id="not-qc"))
    out = await ExecOp(list_jobs, errors="raise").invoke({})
    assert out["type"] == "denied"
