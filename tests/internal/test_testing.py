"""COST_PLAN round 2, C40: `operonx.testing.fake_model` scripts one model
for the length of a `with` block, then puts back what was there; `fake_http` does
the same for one `http:` resource (V2_SYSTEM_PLAN.md 14.5, L4)."""

import asyncio

import pytest

import operonx
from operonx import END, PARENT, START, ExecOp, graph
from operonx.providers.ops import LLMOp
from operonx.providers.ops.http import HttpOp
from operonx.testing import fake_http, fake_model

pytestmark = pytest.mark.unit


@graph
def ask(q):
    s = LLMOp.of(resource="assistant", prompt="{q}", q=q)
    START >> s >> END


def _ask(q="hi"):
    return asyncio.run(ExecOp(ask, params={"q": None}).run(inputs={"q": q})).get("content")


@pytest.fixture
def hub(tmp_path):
    before = operonx.ResourceHub._instance
    p = tmp_path / "resources.yaml"
    p.write_text("llm:assistant:\n  api_type: fake\n  script:\n    - echo: 'Echo: '\n")
    operonx.ResourceHub.set_instance(operonx.ResourceHub.from_yaml(p))  # bootstrap keeps a hub
    yield operonx.ResourceHub._instance
    operonx.ResourceHub.set_instance(before)


def test_the_block_answers_from_its_script_then_the_old_model_is_back(hub):
    assert _ask() == "Echo: hi"
    with fake_model({"status": 503}, "scripted!", retry={"max_attempts": 3, "initial": 0.01}) as m:
        assert _ask() == "scripted!"
        assert len(m.calls) == 2  # the 503, then the retry
    assert _ask() == "Echo: hi"


def test_a_key_the_hub_did_not_have_is_removed_after(hub):
    with fake_model("other", key="judge"):
        assert "llm:judge" in hub.keys()
    assert "llm:judge" not in hub.keys()


def test_with_no_hub_one_is_installed_for_the_block():
    before = operonx.ResourceHub._instance
    operonx.ResourceHub.set_instance(None)
    try:
        with fake_model("no hub needed"):
            assert _ask() == "no hub needed"
        assert operonx.ResourceHub._instance is None
    finally:
        operonx.ResourceHub.set_instance(before)


def test_an_engine_that_already_ran_answers_from_the_block(hub):
    # The template's session fixture warms one engine before any test runs; T9 of round 2 (both
    # tracks) opened `fake_model` after that and the op kept the model it had taken first.
    engine = ExecOp(ask, params={"q": None})
    run = lambda: asyncio.run(engine.run(inputs={"q": "hi"})).get("content")  # noqa: E731
    assert run() == "Echo: hi"
    with fake_model("from the block"):
        assert run() == "from the block"
    assert run() == "Echo: hi"


@graph
def fetch():
    a = HttpOp.of(resource="http:api", method="GET", path="/items", query={"page": 2})
    b = HttpOp.of(resource="http:api", method="POST", path="/items", json={"x": 1})
    c = HttpOp.of(resource="http:api", method="GET", path="/text", parse="text")
    a["body"] >> PARENT["items"]
    b["body"] >> PARENT["made"]
    c["body"] >> PARENT["text"]
    START >> [a, b, c] >> END


@graph
def missing():
    a = HttpOp.of(resource="http:api", method="GET", path="/nowhere")
    START >> a >> END


def _fetch(g=fetch):
    return asyncio.run(ExecOp(g, errors="record").run(inputs={}))


def test_fake_http_answers_by_method_and_path_and_keeps_the_requests(hub):
    answers = {
        "GET /items": [{"id": 1}],
        "post /items": (201, {"id": 2}),
        "GET /text": lambda request: "plain " + request.url.path,
    }
    with fake_http("api", answers) as api:
        out = _fetch()
    assert (out["items"], out["made"], out["text"]) == ([{"id": 1}], {"id": 2}, "plain /text")
    sent = {(r.method, r.url.path): r for r in api.requests}
    assert sent["GET", "/items"].url.params["page"] == "2"
    assert sent["POST", "/items"].content == b'{"x":1}'
    assert str(sent["GET", "/items"].url).startswith("http://fake.test/")


def test_a_request_with_no_answer_is_a_404_that_names_it(hub):
    with fake_http("api", {}) as api:
        out = _fetch(missing)
    (err,) = out["$errors"].values()
    assert err["failed"] == "not_found" and "no answer recorded for GET /nowhere" in err["message"]
    assert len(api.requests) == 1


def test_fake_http_keeps_a_declared_resource_and_puts_it_back(tmp_path):
    before = operonx.ResourceHub._instance
    p = tmp_path / "resources.yaml"
    p.write_text("http:api:\n  base_url: https://api.example.com/v1\n  headers: {X-Key: k}\n")
    hub = operonx.ResourceHub.from_yaml(p)
    operonx.ResourceHub.set_instance(hub)
    try:
        with fake_http("http:api", {"GET /v1/items": []}) as api:
            _fetch(missing)
        assert str(api.requests[0].url).startswith("https://api.example.com/v1/")
        assert api.requests[0].headers["X-Key"] == "k"
        assert hub.get("http:api").transport is None  # the real one is back
    finally:
        operonx.ResourceHub.set_instance(before)


def test_fake_http_reaches_an_op_warmed_before_the_block(tmp_path):
    """An engine built before the block (``ExecOp`` warms every op) takes the fake inside it:
    no request reaches the real client; after the block, the real one is back."""
    import httpx

    before = operonx.ResourceHub._instance
    p = tmp_path / "resources.yaml"
    p.write_text("http:api:\n  base_url: https://api.example.com/v1\n")
    hub = operonx.ResourceHub.from_yaml(p)
    operonx.ResourceHub.set_instance(hub)
    real_sent = []

    def real(request):  # the real client's network: it must see nothing in the block
        real_sent.append(request)
        return httpx.Response(200, json={"real": True})

    try:
        hub.get("http:api").transport = httpx.MockTransport(real)
        engine = ExecOp(missing, errors="record")  # warmed: the op holds the real client
        with fake_http("http:api", {"GET /v1/nowhere": {"fake": True}}) as api:
            assert asyncio.run(engine.run(inputs={}))["body"] == {"fake": True}
        assert len(api.requests) == 1 and real_sent == []
        assert asyncio.run(engine.run(inputs={}))["body"] == {"real": True}
        assert len(real_sent) == 1 and len(api.requests) == 1
    finally:
        operonx.ResourceHub.set_instance(before)


def test_fake_http_with_no_hub_installs_one_for_the_block():
    before = operonx.ResourceHub._instance
    operonx.ResourceHub.set_instance(None)
    try:
        with fake_http("api", {"GET /nowhere": {"ok": True}}):
            assert _fetch(missing)["body"] == {"ok": True}
        assert operonx.ResourceHub._instance is None
    finally:
        operonx.ResourceHub.set_instance(before)
