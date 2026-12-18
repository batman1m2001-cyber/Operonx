"""The ``auth`` kind (``docs/V2_BLOCK_CONTRACTS.md``, ``auth``): the ``auth:<name>`` resource,
the token to call out with, named by a model's ``api_key`` or an ``http:`` resource's ``auth``.

One category whose ``api_type`` is the backend (``keycloak``, ``oauth2``), as ``llm:`` has
several. The 1.57 categories ``keycloak:`` and ``oauth2:`` are not read (``operonx migrate``
rewrites them).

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
from operonx.providers.auth import (
    AuthConfig,
    AuthType,
    HmacConfig,
    HmacSigner,
    KeycloakTokenConfig,
    OAuth2TokenConfig,
    OAuth2TokenProvider,
    create_auth,
)
from operonx.providers.http import HttpConfig
from operonx.providers.ops.http import HttpOp
from operonx.testing import fake_http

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


def test_the_auth_kind_has_one_category():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "auth"]
    assert (kind["tier"], kind["resource_category"], kind["built_on"]) == (
        "composite", "auth", ["http"],
    )  # fmt: skip
    assert kind["category_1x"] == ["keycloak", "oauth2"]
    assert (kind["status"], kind["classes"]) == ("planned", [])  # no node: rarely one
    assert REGISTRY.get_class("auth") is AuthConfig
    assert REGISTRY.get_class("keycloak") is None and REGISTRY.get_class("oauth2") is None


def test_an_auth_resource_names_its_backend_by_api_type():
    common = {"token_url": "https://t/oidc/v1/token", "client_id": "c", "client_secret": "s"}
    made = AuthConfig.create_config({"api_type": "oauth2", **common})
    assert type(made) is OAuth2TokenConfig and made.api_type is AuthType.OAUTH2
    made = AuthConfig.create_config(
        {"api_type": "keycloak", "url": "u", "name": "n", "secret": "s"}
    )
    assert type(made) is KeycloakTokenConfig and made.api_type is AuthType.KEYCLOAK
    with pytest.raises(ValueError, match="api_type: keycloak, oauth2 or hmac"):
        AuthConfig.create_config(common)
    # under its 1.57 category a backend's config needs no api_type
    assert OAuth2TokenConfig.create_config(common).api_type is AuthType.OAUTH2
    # one factory for the category: the provider of the backend named
    assert type(create_auth(OAuth2TokenConfig(**common))) is OAuth2TokenProvider


def test_an_http_resource_names_an_auth_resource_only():
    assert HttpConfig(base_url="https://x", auth="auth:databricks").auth == "auth:databricks"
    with pytest.raises(ValueError, match="auth:<name>"):
        HttpConfig(base_url="https://x", auth="oauth2:databricks")
    with pytest.raises(ValueError, match="auth:<name>"):
        HttpConfig(base_url="https://x", auth="Bearer abc")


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


# ─── api_type: hmac (mr-finance's Binance calls, V2_SYSTEM_PLAN.md 14.3 M2) ─


BINANCE = """
    auth:binance:
      api_type: hmac
      key: k-123
      secret: s-456
      key_header: X-MBX-APIKEY
      timestamp_param: timestamp
      params: {recvWindow: 10000}
      signature_param: signature
    http:binance:
      base_url: https://api.binance.com
      auth: auth:binance
    auth:nokey:
      api_type: hmac
      key: ""
      secret: s-456
    http:nokey:
      base_url: https://api.binance.com
      auth: auth:nokey
"""


def _signed_as_binance_does(params: dict, now_ms: int, secret: str) -> str:
    """mr-finance's ``binance._signed``: the query, then timestamp and recvWindow, then the
    signature over it."""
    import hashlib
    import hmac
    import urllib.parse

    q = urllib.parse.urlencode({**params, "timestamp": now_ms, "recvWindow": 10000})
    return f"{q}&signature={hmac.new(secret.encode(), q.encode(), hashlib.sha256).hexdigest()}"


def _trades(method: str):
    @graph
    def trades():
        got = HttpOp.of(
            resource="http:binance",
            method=method,
            path="/api/v3/myTrades",
            query={"symbol": "BTCUSDT"},
        )
        got["body"] >> PARENT["body"]
        START >> got >> END

    return trades


def test_an_hmac_resource_is_a_signer():
    made = AuthConfig.create_config({"api_type": "hmac", "key": "k", "secret": "s"})
    assert type(made) is HmacConfig and made.api_type is AuthType.HMAC
    assert (made.signature_param, made.params, made.key_header) == ("signature", {}, None)
    assert type(create_auth(made)) is HmacSigner


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_hmac_signs_the_query_as_binance_does(installed, tmp_path, monkeypatch, method):
    from operonx.providers.auth import hmac as signer

    monkeypatch.setattr(signer, "_now_ms", lambda: 1_700_000_000_000)
    installed(tmp_path, BINANCE)
    answers = {f"{method} /api/v3/myTrades": [{"id": 1}]}
    with fake_http("binance", answers) as api:
        out = await ExecOp(_trades(method), errors="raise").invoke({})
    assert out["body"] == [{"id": 1}]
    (sent,) = api.requests
    assert sent.method == method and sent.headers["X-MBX-APIKEY"] == "k-123"
    assert sent.url.query.decode() == _signed_as_binance_does(
        {"symbol": "BTCUSDT"}, 1_700_000_000_000, "s-456"
    )
    assert "s-456" not in str(sent.url) and "Authorization" not in sent.headers


@graph
def unkeyed():
    got = HttpOp.of(resource="http:nokey", method="GET", path="/api/v3/account")
    handler = told()
    got.on_error(handler)
    handler["type"] >> PARENT["type"]
    START >> got >> END


async def test_an_empty_key_or_secret_fails_denied_before_anything_is_sent(installed, tmp_path):
    installed(tmp_path, BINANCE)
    with fake_http("nokey", {"GET /api/v3/account": {}}) as api:
        out = await ExecOp(unkeyed, errors="raise").invoke({})
    assert out["type"] == "denied"
    assert api.requests == []  # nothing was sent


def test_a_token_backend_applies_its_bearer_unless_the_request_has_one():
    import httpx

    class Provider(OAuth2TokenProvider):
        def __init__(self):  # no token server: get_token is all apply needs
            pass

        def get_token(self):
            return "tok-9"

    req = Provider().apply(httpx.Request("GET", "https://x/a"))
    assert req.headers["Authorization"] == "Bearer tok-9"
    own = httpx.Request("GET", "https://x/a", headers={"Authorization": "Basic abc"})
    assert Provider().apply(own).headers["Authorization"] == "Basic abc"
