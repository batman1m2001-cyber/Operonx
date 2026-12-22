"""COST_PLAN round 2, C40: `operonx.testing.fake_model` scripts one model
for the length of a `with` block, then puts back what was there; `fake_http` does
the same for one `http:` resource (V2_SYSTEM_PLAN.md 14.5, L4)."""

import asyncio

import pytest

import operonx
from operonx import END, PARENT, START, ExecOp, graph
from operonx.providers.ops import DecisionOp, EmbeddingOp, LLMOp
from operonx.providers.ops.http import HttpOp
from operonx.testing import fake_decide, fake_embed, fake_http, fake_model, fresh_app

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


# -- fake_embed, fake_decide ----------------------------------------------------


@graph
def embed_two(texts):
    e = EmbeddingOp.of(resource="embed:bge", texts=texts)
    START >> e >> END


@graph
def judge_one(state):
    d = DecisionOp.of(resource="decide:jev", state=state, questions={"refund": {"type": "noul"}})
    START >> d >> END


def test_fake_embed_gives_the_same_unit_vector_for_the_same_text(hub):
    with fake_embed(key="bge", dimensions=4) as fake:
        run = ExecOp(embed_two, params={"texts": None}).run(inputs={"texts": ["a", "b", "a"]})
        vectors = asyncio.run(run)["embeddings"]
    assert len(vectors) == 3 and all(len(v) == 4 for v in vectors)
    assert vectors[0] == vectors[2] != vectors[1]
    assert abs(sum(x * x for x in vectors[0]) - 1.0) < 1e-9
    assert fake.calls and "embed:bge" not in hub.keys()


def test_fake_decide_answers_from_its_script(hub):
    with fake_decide({"refund": {"noul": 0.9}}, key="jev"):
        run = ExecOp(judge_one, params={"state": None}).run(inputs={"state": "money back"})
        out = asyncio.run(run)
    assert out["answers"]["refund"]["noul"] == 0.9
    assert "decide:jev" not in hub.keys()


# -- fresh_app (V2_SYSTEM_PLAN.md 15.5, W4) ------------------------------

_PROJECT = """
from operonx import END, START, graph
from operonx.app import ServiceOp, http, operon
from operonx.app.serve import egress, ingress
from operonx.core.registry.resource_hub import ResourceHub

@graph
def door(label):
    src = ingress()
    out = egress(item=src["item"])
    START >> src >> out >> END

@operon("fresh")
def fresh():
    key = ResourceHub._instance._load_config("auth:binance").key
    ServiceOp("sync", http("POST", "/sync", port=8131), graph=door, variants={key or "none": dict(label="x")})
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    import sys
    import uuid

    from operonx.app import Application

    name = f"fresh_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{name}.py").write_text(_PROJECT, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        f'[project]\nname = "fresh"\napp = "{name}:fresh"\n', encoding="utf-8"
    )
    (tmp_path / "resources.yaml").write_text(
        "auth:binance:\n  api_type: hmac\n  key: old\n  secret: s\n"
    )
    before = operonx.ResourceHub._instance
    operonx.ResourceHub.set_instance(operonx.ResourceHub.from_yaml(tmp_path / "resources.yaml"))
    monkeypatch.chdir(tmp_path)
    yield Application, tmp_path
    operonx.ResourceHub.set_instance(before)
    sys.modules.pop(name, None)
    sys.path[:] = [p for p in sys.path if not p.startswith(str(tmp_path))]


def _variants(app):
    return list(app.service("sync").variants)


def test_fresh_app_builds_with_the_blocks_resources_and_find_keeps_its_object(project):
    Application, root = project
    first = Application.find(root)
    assert _variants(first) == ["old"]
    with fresh_app(root, resources={"auth:binance": {"key": "new"}}) as app:
        assert app is not first and _variants(app) == ["new"]
        assert app.service("sync").graph.__name__ == "door"
    assert Application.find(root) is first and _variants(first) == ["old"]
    assert operonx.ResourceHub._instance._load_config("auth:binance").key == "old"


def test_fresh_app_puts_env_and_resources_back_when_the_block_raises(project, monkeypatch):
    import os

    _, root = project
    monkeypatch.setenv("FRESH_A", "1")
    monkeypatch.delenv("FRESH_B", raising=False)
    rev = operonx.ResourceHub.revision
    with pytest.raises(RuntimeError):
        with fresh_app(
            root, env={"FRESH_A": None, "FRESH_B": "2"}, resources={"auth:binance": {"key": "k"}}
        ):
            assert "FRESH_A" not in os.environ and os.environ["FRESH_B"] == "2"
            raise RuntimeError("boom")
    assert os.environ["FRESH_A"] == "1" and "FRESH_B" not in os.environ
    assert operonx.ResourceHub._instance._load_config("auth:binance").key == "old"
    assert operonx.ResourceHub.revision > rev


def test_fresh_app_refusals(project, tmp_path):
    _, root = project
    with pytest.raises(KeyError, match="auth:nope"):
        with fresh_app(root, resources={"auth:nope": {"key": "k"}}):
            pass
    with pytest.raises(ValueError, match="no field.*colour"):
        with fresh_app(root, resources={"auth:binance": {"colour": "k"}}):
            pass
    bare = tmp_path / "bare"
    bare.mkdir()
    (bare / "operonx.toml").write_text('[project]\nname = "bare"\n', encoding="utf-8")
    from operonx.app import ManifestError

    with pytest.raises(ManifestError, match="no \\[project\\] app"):
        with fresh_app(bare):
            pass


def test_fresh_app_inside_an_operon_build_is_a_type_error(project):
    from operonx.core.utils.context import _current_operon

    _, root = project
    token = _current_operon.set(object())
    try:
        with pytest.raises(TypeError, match="inside an @operon build"):
            with fresh_app(root):
                pass
    finally:
        _current_operon.reset(token)
