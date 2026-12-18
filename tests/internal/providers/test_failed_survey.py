"""The provider survey of step 2, fixed in step 5 (``V2_SYSTEM_PLAN.md`` §8.2): what a backend
raises keeps what the failure map reads.

* tei, vllm and pinecone no longer wrap a server's answer in a bare ``ConnectionError``: a 401
  is ``denied``, a 429 ``limit``, a 404 ``not_found``, a 5xx ``transport``, a timeout ``timeout``.
  Tested against a real HTTP server on localhost.
* A malformed reply (embeddings, rerankings, decisions) is ``invalid``: the ``ValueError`` or
  ``DecisionError`` is raised from a ``ParserError``.
* claude_code's timeouts keep their cause: ``timeout``, not ``internal``.
"""

from __future__ import annotations

import asyncio

import aiohttp
import pytest
from aiohttp import web

from operonx.core.exceptions import DecisionError
from operonx.core.policy import TRANSIENT, failure_type
from operonx.providers.embeddings.config import EmbeddingConfig
from operonx.providers.embeddings.tei import TEIEmbedding
from operonx.providers.embeddings.vllm import VLLMEmbedding
from operonx.providers.rerankers.config import RerankingConfig
from operonx.providers.rerankers.pinecone import PineconeReranker
from operonx.providers.rerankers.tei import TEIReranker
from operonx.providers.rerankers.vllm import VLLMReranker

pytestmark = pytest.mark.unit


async def _serve(handler):
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}/x"


def _backends(url):
    return [
        lambda: TEIEmbedding(EmbeddingConfig(api_type="tei", base_url=url, dimensions=2)).run(
            ["a"]
        ),
        lambda: VLLMEmbedding(
            EmbeddingConfig(api_type="vllm", base_url=url, model="m", dimensions=2)
        ).run(["a"]),
        lambda: TEIReranker(RerankingConfig(api_type="tei", base_url=url)).run("q", ["a"]),
        lambda: VLLMReranker(RerankingConfig(api_type="vllm", base_url=url, model="m")).run(
            "q", ["a"]
        ),
        lambda: PineconeReranker(
            RerankingConfig(api_type="pinecone", base_url=url, api_key="k", model="m")
        ).run("q", ["a"]),
    ]


NAMES = ["tei-embed", "vllm-embed", "tei-rerank", "vllm-rerank", "pinecone-rerank"]


async def _failures(handler, monkeypatch=None):
    runner, url = await _serve(handler)
    try:
        found = []
        for call in _backends(url):
            with pytest.raises(Exception) as caught:
                await call()
            found.append(caught.value)
        return found
    finally:
        await runner.cleanup()


@pytest.mark.parametrize(
    "status, expected",
    [(401, "denied"), (403, "denied"), (429, "limit"), (404, "not_found"), (400, "refused"),
     (503, "transport")],
)  # fmt: skip
def test_a_status_behind_tei_vllm_pinecone_is_typed_by_it(status, expected):
    async def handler(request):
        return web.Response(status=status, text="no")

    errors = asyncio.run(_failures(handler))
    assert [failure_type(e) for e in errors] == [expected] * len(NAMES)
    # the retry reads the same status: a 429 or a 5xx is tried again, a 4xx is not
    assert {TRANSIENT(e) for e in errors} == {status == 429 or status >= 500}


def test_a_timeout_behind_tei_vllm_pinecone_is_a_timeout(monkeypatch):
    real = aiohttp.ClientTimeout
    monkeypatch.setattr(aiohttp, "ClientTimeout", lambda total=None, **kw: real(total=0.2))

    async def handler(request):
        await asyncio.sleep(2)
        return web.Response(text="[]")

    errors = asyncio.run(_failures(handler))
    assert [failure_type(e) for e in errors] == ["timeout"] * len(NAMES)
    assert all(isinstance(e, TimeoutError) for e in errors)


def test_no_server_is_still_transport():
    async def run():
        found = []
        for call in _backends("http://127.0.0.1:9/x"):  # discard: nothing listens
            with pytest.raises(Exception) as caught:
                await call()
            found.append(caught.value)
        return found

    errors = asyncio.run(run())
    assert [failure_type(e) for e in errors] == ["transport"] * len(NAMES)
    assert all(isinstance(e, ConnectionError) for e in errors)  # as in 1.57


def test_a_malformed_reply_is_invalid_and_still_a_value_error():
    async def handler(request):  # each backend's own wrong shape: tei's rerank reply is read
        # as a list, the others' as a mapping
        if request.path.endswith("/list"):
            return web.json_response([{"not": "a ranking"}])
        return web.json_response({"data": [{"not": "what was asked"}]})

    async def run():
        runner, url = await _serve(handler)
        try:
            found = []
            calls = _backends(url)
            calls[2] = _backends(url + "/list")[2]  # tei-rerank
            for call in calls:
                with pytest.raises(Exception) as caught:
                    await call()
                found.append(caught.value)
            return found
        finally:
            await runner.cleanup()

    errors = asyncio.run(run())
    assert [failure_type(e) for e in errors] == ["invalid"] * len(NAMES)
    assert all(isinstance(e, ValueError) for e in errors)


def test_openai_embeddings_of_the_wrong_count_are_invalid():
    from operonx.providers.embeddings.openai import _check

    with pytest.raises(ValueError, match="asked for 2") as caught:
        _check([[0.1]], 2, None, "m")
    assert failure_type(caught.value) == "invalid"
    with pytest.raises(ValueError, match="width") as caught:
        _check([[0.1]], 1, 3, "m")
    assert failure_type(caught.value) == "invalid"


def test_a_decision_reply_of_the_wrong_shape_is_invalid():
    from operonx.providers.decisions.base import normalize_answers

    questions = {"refund": {"type": "noul"}}
    for answers in ({"other": {}}, {"refund": "yes"}):
        with pytest.raises(DecisionError) as caught:
            normalize_answers(answers, questions, "jev")
        assert failure_type(caught.value) == "invalid"


def test_a_decision_server_that_answers_no_json_is_invalid():
    from operonx.providers.decisions.config import DecisionConfig
    from operonx.providers.decisions.system_one import SystemOneDecider

    async def handler(request):
        return web.Response(text="<html>a login page</html>")

    async def run():
        runner, url = await _serve(handler)
        try:
            decider = SystemOneDecider(
                DecisionConfig(api_type="typesafe", base_url=url, path="", model="m", api_key="k")
            )
            with pytest.raises(DecisionError) as caught:
                await decider.decide("s", {"refund": {"type": "noul"}})
            await decider.aclose()
            return caught.value
        finally:
            await runner.cleanup()

    assert failure_type(asyncio.run(run())) == "invalid"


def test_claude_code_timeouts_keep_their_cause(tmp_path):
    from types import SimpleNamespace

    from operonx.providers.llms.claude_code import ClaudeCodeError, ClaudeCodeLLM

    class Silent:  # a `claude -p` that never answers
        returncode = None

        async def communicate(self, _prompt):
            await asyncio.sleep(10)

        def kill(self):
            self.returncode = -9

    async def run():
        llm = ClaudeCodeLLM.__new__(ClaudeCodeLLM)
        llm.config = SimpleNamespace(timeout=0.05)

        async def start(*_a, **_k):
            gate = asyncio.Semaphore(1)
            await gate.acquire()
            return Silent(), gate, str(tmp_path / "cwd"), "test", "hi"

        llm._start = start
        with pytest.raises(ClaudeCodeError, match="did not answer") as caught:
            await llm.generate([{"role": "user", "content": "hi"}])
        return caught.value

    error = asyncio.run(run())
    assert isinstance(error.__cause__, asyncio.TimeoutError)
    assert failure_type(error) == "timeout"
