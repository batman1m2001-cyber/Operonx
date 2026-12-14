"""Resource registry plugins for operonx-providers.

This module provides plugins that extend operonx's ResourceHub
to support LLM, embedding, reranking, decision, vector store, doc store,
store, http, cache, blob, queue and auth resources.

All plugins auto-register on import via module-level register() calls.
"""

from . import (  # noqa: F401
    auth_plugin,
    blob_plugin,
    cache_plugin,
    decision_plugin,
    doc_store_plugin,
    embedding_plugin,
    http_plugin,
    llm_plugin,
    onnx_plugin,
    queue_plugin,
    rerank_plugin,
    store_plugin,
    vector_store_plugin,
)

__all__ = [
    "llm_plugin",
    "embedding_plugin",
    "rerank_plugin",
    "decision_plugin",
    "onnx_plugin",
    "auth_plugin",
    "vector_store_plugin",
    "doc_store_plugin",
    "store_plugin",
    "http_plugin",
    "cache_plugin",
    "blob_plugin",
    "queue_plugin",
]
