"""A job's record counts what the embedding service answered beside the models (round r5 of the
rebuild: the record had no embedding usage, and B patched the vllm reply class to count it).

An ``embed`` block's ``usage`` (the service's ``prompt_tokens``, ``total_tokens`` and
``requests``) goes to ``by_kind["embed"]`` and to the resource's name in ``by_model``; a block
that failed after some answers keeps them. A failed item's error is the error's own line with
its cause, never a context line (``text_count: 1``).
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import operonx
from operonx import END, START, graph
from operonx.app import JobOp
from operonx.providers.ops import EmbeddingOp

pytestmark = pytest.mark.unit


class _Service(BaseHTTPRequestHandler):
    """An OpenAI-style embeddings endpoint; a text holding ``refuse`` gets a 400."""

    def do_POST(self):  # noqa: N802 - the http.server name
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        texts = body["input"]
        if any("refuse" in t for t in texts):
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"refused")
            return
        tokens = sum(len(t) for t in texts)
        data = [{"index": i, "embedding": [float(len(t)), 1.0]} for i, t in enumerate(texts)]
        reply = {
            "model": "m",
            "data": data,
            "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
        }
        out = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


@pytest.fixture
def embed_service(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Service)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/v1/embeddings"
    before = operonx.ResourceHub._instance
    p = tmp_path / "resources.yaml"
    p.write_text(
        "embed:t9e_bge:\n  api_type: vllm\n"
        f"  base_url: {url}\n  model: m\n  dimensions: 2\n  embed_batch_size: 1\n"
        "  retry: {max_attempts: 1}\n"
    )
    operonx.ResourceHub.set_instance(operonx.ResourceHub.from_yaml(p))
    yield
    operonx.ResourceHub.set_instance(before)
    server.shutdown()


@graph
def vectors(id: str, texts: list):
    emb = EmbeddingOp.of(resource="embed:t9e_bge", texts=texts)
    START >> emb >> END


def test_the_run_record_counts_the_embedding_service(tmp_path, embed_service):
    items = [{"id": "a", "texts": ["ab", "c"]}, {"id": "b", "texts": ["xyz"]}]
    run = JobOp("t9e_embed", graph=vectors, items=items, key="id").run_sync(
        record_dir=tmp_path / "rec"
    )
    spent = run.by_kind["embed"]
    assert spent["usage"] == {"requests": 3, "prompt_tokens": 6, "total_tokens": 6}
    assert spent["cost_usd"] is None
    assert run.by_model["t9e_bge"]["usage"]["requests"] == 3
    assert {i.key: i.usage["requests"] for i in run.items} == {"a": 2, "b": 1}


def test_a_failed_block_keeps_what_was_answered_and_says_why(tmp_path, embed_service):
    items = [{"id": "a", "texts": ["ab", "refuse"]}]
    run = JobOp("t9e_embed_fail", graph=vectors, items=items, key="id").run_sync(
        record_dir=tmp_path / "rec"
    )
    assert run.by_kind["embed"]["usage"]["requests"] == 1  # the first batch answered
    error = run.errors["a"]
    assert error.startswith("emb: ") and "Embedding backend failed" in error
    assert "400" in error and "text_count" not in error
