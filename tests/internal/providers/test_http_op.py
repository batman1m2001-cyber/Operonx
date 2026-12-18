"""The ``http`` block (``docs/V2_BLOCK_CONTRACTS.md``, ``http``): ``HttpOp`` against a local
server, its ports, each ``failed`` type it gives and its default retry."""

from __future__ import annotations

import json
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from operonx import END, PARENT, START, ExecOp, Outside, Retry, graph, op
from operonx.cli.blocks import blocks, ports_of
from operonx.core.registry import ResourceHub
from operonx.providers.ops.http import HttpOp

pytestmark = pytest.mark.unit

HITS: list = []


class _Handler(BaseHTTPRequestHandler):
    """``/status/<n>`` answers ``n``; ``/slow`` takes a second; ``/drop`` closes with no
    answer; ``/text`` is not JSON; anything else gives back what it got."""

    def _answer(self, status: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self) -> None:
        HITS.append((self.command, self.path))
        length = int(self.headers.get("Content-Length") or 0)
        sent = self.rfile.read(length) if length else b""
        if self.path.startswith("/status/"):
            status = int(self.path.split("/")[2].split("?")[0])
            self._answer(status, json.dumps({"code": -1, "msg": f"status {status}"}).encode())
        elif self.path == "/slow":
            time.sleep(1.0)
            self._answer(200, b"{}")
        elif self.path == "/drop":  # the connection closed with no answer
            self.close_connection = True
        elif self.path == "/text":
            self._answer(200, b"not json", "text/plain")
        else:
            self._answer(200, json.dumps({
                "method": self.command, "path": self.path, "body": sent.decode() or None,
                "key": self.headers.get("X-Key"), "extra": self.headers.get("X-Extra"),
            }).encode())  # fmt: skip

    do_GET = do_POST = do_PUT = do_DELETE = _handle

    def log_message(self, *args) -> None:  # quiet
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


@pytest.fixture
def hub(server, tmp_path):
    yaml = textwrap.dedent(f"""
        http:t5a:
          base_url: {server}
          headers: {{X-Key: from-the-resource}}
          timeout: 0.3
    """)
    (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    HITS.clear()
    try:
        yield
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


async def _run(g, **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors="raise").invoke(inputs)


# ─── the contract: ports and policies ───────────────────────────────────


def test_its_ports_and_kind():
    node = HttpOp(resource="http:t5a")
    assert (node.kind, node.type, node.method, node.parse) == ("http", "http", "GET", "json")
    assert list(node.inputs) == ["params", "query", "json", "body", "headers"]
    assert not any(p.required for p in node.inputs.values())
    assert list(node.outputs) == ["status", "body", "headers"]
    assert all(p.description for p in [*node.inputs.values(), *node.outputs.values()])


def test_a_get_is_retried_by_default_and_another_method_only_if_idempotent():
    get = HttpOp(resource="r")
    assert get._policy.retry == Retry() and not get._retry_off
    post = HttpOp(resource="r", method="POST")
    assert post._retry_off and post._policy is None  # never, not even by the run's default
    put = HttpOp(resource="r", method="PUT", idempotent=True)
    assert put._policy.retry == Retry()
    assert HttpOp(resource="r", retry=Retry(max_attempts=5))._policy.retry.max_attempts == 5
    assert HttpOp(resource="r", retry=False)._retry_off
    with pytest.raises(ValueError, match="never retried"):
        HttpOp(resource="r", method="POST", retry=Retry())
    with pytest.raises(ValueError, match="parse"):
        HttpOp(resource="r", parse="xml")
    with pytest.raises(ValueError, match="method"):
        HttpOp(resource="r", method="FETCH")


# ─── calls against the local server ─────────────────────────────────────


async def test_a_call_sends_the_path_query_headers_and_body(hub):
    @graph
    def g(ids: dict, note: dict):  # a Ref is never inside a dict: the dict is one input
        c = HttpOp.of(resource="http:t5a", method="POST", path="/echo/{id}", params=ids,
                      query={"a": 1}, json=note, headers={"X-Extra": "x"})  # fmt: skip
        START >> c >> END

    out = await _run(g, ids={"id": "a b"}, note={"n": 1})
    assert out["status"] == 200
    assert out["body"] == {
        "method": "POST",
        "path": "/echo/a%20b?a=1",
        "body": '{"n":1}',
        "key": "from-the-resource",
        "extra": "x",
    }
    assert out["headers"]["content-type"] == "application/json"


async def test_parse_text_and_ok_statuses(hub):
    @graph
    def g():
        t = HttpOp.of(resource="http:t5a", path="/text", parse="text")
        n = HttpOp.of(resource="http:t5a", path="/status/404", ok=[200, 404])
        t["body"] >> PARENT["text"]
        n["status"] >> PARENT["status"]
        START >> t >> n >> END

    out = await _run(g)
    assert (out["text"], out["status"]) == ("not json", 404)


CASES = [
    ("/status/401", "denied"),
    ("/status/403", "denied"),
    ("/status/404", "not_found"),
    ("/status/429", "limit"),
    ("/status/400", "refused"),
    ("/status/422", "refused"),
    ("/status/503", "transport"),
    ("/text", "invalid"),
    ("/slow", "timeout"),
    ("/drop", "transport"),
]


@pytest.mark.parametrize("path,expected", CASES, ids=[c[1] + c[0] for c in CASES])
async def test_each_failure_type_on_the_error_edge(hub, path, expected):
    seen = []

    @op
    def handler(failed: dict = None):
        seen.append(failed)
        return {"ok": True}

    @graph
    def g():
        c = HttpOp.of(resource="http:t5a", path=path, retry=False)
        c.on_error(handler())
        START >> c >> END

    await _run(g)
    assert [(f["type"], f["kind"], f["block"]) for f in seen] == [(expected, "http", "c")]


async def test_a_get_is_tried_again_and_a_post_is_not(hub):
    @graph
    def g():
        a = HttpOp.of(resource="http:t5a", path="/status/503", retry=Retry(initial=0, jitter=False))
        b = HttpOp.of(resource="http:t5a", method="POST", path="/status/503")
        START >> a
        START >> b

    out = await ExecOp(g).invoke({})
    assert sorted(HITS) == [("GET", "/status/503")] * 3 + [("POST", "/status/503")]
    assert {e["failed"] for e in out["$errors"].values()} == {"transport"}


async def test_the_resource_may_be_a_graph_input(hub):
    @graph
    def g(api: str):
        c = HttpOp.of(resource=api, path="/echo/1")
        START >> c >> END

    out = await _run(g, api="http:t5a")
    assert out["body"]["path"] == "/echo/1"


# ─── declared outside, and operonx blocks --json ────────────────────────


async def test_an_outside_with_its_resource_makes_the_node(hub):
    api = Outside("t5a_api", "The local server.", resource="http:t5a")

    @graph
    def g():
        echo = api.call(path="/echo/2")
        START >> echo >> END

    built = g()
    assert isinstance(built._ops["echo"], HttpOp)
    assert built._ops["echo"].resource == "http:t5a"
    assert (await _run(g))["body"]["path"] == "/echo/2"
    with pytest.raises(TypeError, match="resource="):
        Outside("t5a_bare").call(path="/")
    with pytest.raises(TypeError, match="http:<name>"):
        Outside("t5a_bad", resource="store:x")


def test_the_http_kind_is_built_and_lists_its_ports():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "http"]
    assert kind["status"] == "built"
    (cls,) = kind["classes"]
    assert cls["name"] == "operonx.providers.ops.http.HttpOp"
    assert cls["ports"] == ports_of(HttpOp)
    assert [p["name"] for p in cls["ports"]["out"]] == ["status", "body", "headers"]


IR_FLOW = """
from operonx import END, START, Outside, graph

API = Outside("t5a_ir_api", "An API outside.", resource="http:t5a")

@graph
def ask_api():
    got = API.call(path="/echo/1")
    START >> got >> END
"""


def test_the_ir_draws_the_node_as_a_call_of_the_outside(tmp_path):
    from operonx.ir.extract import extract_project
    from operonx.ir.manifest import Manifest

    (tmp_path / "t5a_ir_api_flow.py").write_text(IR_FLOW, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        '[project]\nname="d"\n[[graph]]\nname="ask_api"\nentry="t5a_ir_api_flow:ask_api"\n',
        encoding="utf-8",
    )
    ir = extract_project(Manifest.load(tmp_path))
    (node,) = [n for g in ir["graphs"] for n in g["nodes"] if n["name"] == "got"]
    assert (node["block_kind"], node["op_type"], node["resource"]) == ("http", "http", "http:t5a")
    assert node["calls"] == ["t5a_ir_api"]
    (api,) = [o for o in ir["outside"] if o["name"] == "t5a_ir_api"]
    assert api["resource"] == "http:t5a"
    assert [c["op"] for c in api["callers"]] == ["ask_api.got"]


@pytest.mark.parametrize("given, verify", [({}, True), ({"verify_ssl": False}, False)])
async def test_verify_ssl_reaches_the_client_and_checks_by_default(monkeypatch, given, verify):
    """``verify_ssl`` (the name ``auth:`` already has): ``false`` for a host whose
    certificate the image cannot check; unset, the certificate is checked, as before."""
    from operonx.providers.http.client import HttpClient
    from operonx.providers.http.config import HttpConfig

    made = []

    class Client:
        def __init__(self, **kwargs):
            made.append(kwargs)

    monkeypatch.setattr("httpx.AsyncClient", Client)
    HttpClient(HttpConfig(base_url="https://tts.internal", **given))._client()
    assert made == [
        {
            "base_url": "https://tts.internal",
            "timeout": 30.0,
            "verify": verify,
            "follow_redirects": True,
        }
    ]


async def test_an_empty_path_is_the_base_url_as_written(server, tmp_path):
    """An API whose one endpoint is its URL (the call bot's TTS, ``.../tts``): httpx would
    call ``.../tts/``, which such a server answers with a redirect or a 404."""
    (tmp_path / "resources.yaml").write_text(
        f"http:t5a_one:\n  base_url: {server}/echo/one\n", encoding="utf-8"
    )
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:

        @graph
        def g(note: dict):
            c = HttpOp.of(resource="http:t5a_one", method="POST", json=note)
            START >> c >> END

        out = await _run(g, note={"text": "xin chào"})
        assert out["body"]["path"] == "/echo/one"
        assert json.loads(out["body"]["body"]) == {"text": "xin chào"}
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


@pytest.mark.parametrize("given, limits", [({}, None), ({"keepalive": 50}, (100, 50))])
async def test_keepalive_reaches_the_client(monkeypatch, given, limits):
    """``keepalive``: the connections kept open between calls; unset, httpx's own."""
    from operonx.providers.http.client import HttpClient
    from operonx.providers.http.config import HttpConfig

    made = []

    class Client:
        def __init__(self, **kwargs):
            made.append(kwargs)

    monkeypatch.setattr("httpx.AsyncClient", Client)
    HttpClient(HttpConfig(base_url="https://tts.internal", **given))._client()
    got = made[0].get("limits")
    assert (None if got is None else (got.max_connections, got.max_keepalive_connections)) == limits


# ─── Outside.call in plain code raises its failure ──────────────────────


def test_an_outside_call_in_plain_code_raises_the_failure_it_returns_on_success(hub):
    import httpx

    from operonx.core.policy import failure_type

    api = Outside("t5a_plain", "The local server.", resource="http:t5a")
    assert api.call(path="/echo/3")()["body"]["path"] == "/echo/3"

    with pytest.raises(httpx.HTTPStatusError) as caught:
        api.call(path="/status/404")()
    assert failure_type(caught.value) == "not_found"
    assert caught.value.response.status_code == 404 and "status 404" in str(caught.value)
    assert len([h for h in HITS if h[1] == "/status/404"]) == 1  # not retried

    with pytest.raises(httpx.HTTPStatusError) as caught:
        api.call(path="/status/503")()
    assert failure_type(caught.value) == "transport"
    assert caught.value.response.status_code == 503
    assert len([h for h in HITS if h[1] == "/status/503"]) > 1  # the default retry ran first
