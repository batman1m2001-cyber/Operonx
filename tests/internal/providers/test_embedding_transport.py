"""Every embedder that calls a server honours the resource's ``timeout:``, ``retry:`` and
``embed_batch_size`` the same way (round r2 of the rebuild: vllm used a fixed 30 s and no
retry, openai the SDK's own two silent retries).

A real local aiohttp server answers like vLLM, TEI and OpenAI; the faults are scripted.
"""

import asyncio
import json

import pytest
from aiohttp import web

from operonx.providers.embeddings.config import EmbeddingConfig, EmbeddingType
from operonx.providers.embeddings.factory import create_embedding

pytestmark = pytest.mark.unit


@pytest.fixture
async def server():
    """A server whose next answers are scripted: ``faults`` is a list of statuses
    (or ``"slow"``) used one per request, then 200."""
    seen = {"requests": [], "faults": []}

    async def answer(request: web.Request) -> web.Response:
        body = json.loads(await request.text())
        texts = body.get("input") or body.get("inputs")
        seen["requests"].append(texts)
        fault = seen["faults"].pop(0) if seen["faults"] else None
        if fault == "slow":
            await asyncio.sleep(1.0)
        elif fault is not None:
            return web.Response(status=fault, text="busy")
        vectors = [[float(len(t)), 1.0] for t in texts]
        if request.path.endswith("/tei"):
            return web.json_response(vectors)
        data = [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vectors)]
        return web.json_response(
            {
                "object": "list",
                "model": "m",
                "data": data,
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            }
        )

    app = web.Application()
    app.router.add_post("/v1/embeddings", answer)
    app.router.add_post("/tei", answer)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    seen["root"] = f"http://127.0.0.1:{port}"
    yield seen
    await runner.cleanup()


def _embedder(kind, root, **over):
    url = {
        "vllm": f"{root}/v1/embeddings",
        "tei": f"{root}/tei",
        "openai": f"{root}/v1",
    }[kind]
    config = EmbeddingConfig(
        api_type=EmbeddingType(kind),
        base_url=url,
        api_key="k",
        model="m",
        dimensions=2,
        **over,
    )
    return create_embedding(config)


KINDS = ["vllm", "tei", "openai"]
FAST = {"max_attempts": 3, "initial": 0.001, "max_interval": 0.002}


@pytest.mark.parametrize("kind", KINDS)
async def test_a_503_is_retried_under_the_resources_retry(kind, server):
    server["faults"] = [503]
    out = await _embedder(kind, server["root"], retry=FAST).run(["ab", "c"])
    assert out["embeddings"] == [[2.0, 1.0], [1.0, 1.0]]
    assert len(server["requests"]) == 2


@pytest.mark.parametrize("kind", KINDS)
async def test_attempts_stop_at_max_attempts(kind, server):
    server["faults"] = [503, 503, 503]
    with pytest.raises(Exception):
        await _embedder(kind, server["root"], retry={**FAST, "max_attempts": 2}).run(["a"])
    assert len(server["requests"]) == 2  # no third try, none from the SDK


@pytest.mark.parametrize("kind", KINDS)
async def test_a_400_is_not_retried(kind, server):
    server["faults"] = [400]
    with pytest.raises(Exception):
        await _embedder(kind, server["root"], retry=FAST).run(["a"])
    assert len(server["requests"]) == 1


@pytest.mark.parametrize("kind", KINDS)
async def test_the_resources_timeout_bounds_a_request(kind, server):
    server["faults"] = ["slow"]
    retry = {**FAST, "max_attempts": 1}
    with pytest.raises(Exception) as caught:
        await _embedder(kind, server["root"], timeout=0.2, retry=retry).run(["a"])
    from operonx.core.policy import failure_type

    assert failure_type(caught.value) == "timeout"


@pytest.mark.parametrize("kind", KINDS)
async def test_embed_batch_size_splits_and_keeps_the_order(kind, server):
    out = await _embedder(kind, server["root"], embed_batch_size=2).run(["a", "bb", "ccc"])
    assert server["requests"] == [["a", "bb"], ["ccc"]]
    assert [v[0] for v in out["embeddings"]] == [1.0, 2.0, 3.0]


@pytest.mark.parametrize("kind", KINDS)
async def test_one_request_for_the_list_when_no_batch_size(kind, server):
    await _embedder(kind, server["root"]).run(["a", "bb", "ccc"])
    assert server["requests"] == [["a", "bb", "ccc"]]


def test_the_openai_client_retries_nothing_itself():
    config = EmbeddingConfig(
        api_type=EmbeddingType.OPENAI, base_url="http://h/v1", api_key="k", model="m", timeout=7
    )
    embedder = create_embedding(config)
    assert embedder.client.max_retries == 0
    assert embedder.client.timeout.read == 7
