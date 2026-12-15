"""The resource categories of operonx's providers: one registration per category.

:data:`CATEGORIES` names, for each category the providers serve, its config class and the
function that builds its backend; importing this package registers them all with the
ResourceHub's :data:`~operonx.core.registry.REGISTRY`. A category is the name of its kind
(``embed``, ``rerank``, ``decide``, ``vector``, ``doc``; the 1.57 names are still read,
``operonx.core.registry.config_registry.RENAMED_CATEGORIES``). ``onnx`` is a backend, not a
kind. ``auth`` has two backends by ``api_type`` (``keycloak``, ``oauth2``); their 1.57
categories ``keycloak`` and ``oauth2`` stay registered and are read with a deprecation warning.

The ``*_plugin`` modules of 1.x stay as import paths: each one's ``register()`` registers its
categories from this table.
"""

from importlib import import_module
from typing import Callable, Dict, Tuple

from operonx.core.registry import REGISTRY

#: category -> (its config class, the function that builds its backend), as "module:name".
CATEGORIES: Dict[str, Tuple[str, str]] = {
    "llm": ("operonx.providers.llms.config:LLMConfig", "operonx.providers.llms.factory:create_llm"),
    "embed": (
        "operonx.providers.embeddings.config:EmbeddingConfig",
        "operonx.providers.embeddings.factory:create_embedding",
    ),
    "rerank": (
        "operonx.providers.rerankers.config:RerankingConfig",
        "operonx.providers.rerankers.factory:create_reranking",
    ),
    "decide": (
        "operonx.providers.decisions.config:DecisionConfig",
        "operonx.providers.decisions.factory:create_decision",
    ),
    "onnx": (
        "operonx.providers.onnx.config:OnnxInferenceConfig",
        "operonx.providers.onnx.factory:create_onnx",
    ),
    "auth": (
        "operonx.providers.auth.config:AuthConfig",
        "operonx.providers.auth.factory:create_auth",
    ),
    "keycloak": (
        "operonx.providers.auth.config:KeycloakTokenConfig",
        "operonx.providers.auth.factory:create_auth",
    ),
    "oauth2": (
        "operonx.providers.auth.config:OAuth2TokenConfig",
        "operonx.providers.auth.factory:create_oauth2",
    ),
    "vector": (
        "operonx.providers.vector_stores.config:VectorStoreConfig",
        "operonx.providers.vector_stores.factory:create_vector_store",
    ),
    "doc": (
        "operonx.providers.doc_stores.config:DocStoreConfig",
        "operonx.providers.doc_stores.factory:create_doc_store",
    ),
    "store": (
        "operonx.providers.stores.config:StoreConfig",
        "operonx.providers.stores.factory:create_store",
    ),
    "http": ("operonx.providers.http:HttpConfig", "operonx.providers.http:create_http"),
    "cache": ("operonx.providers.cache:CacheConfig", "operonx.providers.cache:create_cache"),
    "blob": ("operonx.providers.blob:BlobConfig", "operonx.providers.blob:create_blob"),
    "queue": ("operonx.providers.queue:QueueConfig", "operonx.providers.queue:create_queue"),
    "speech": (
        "operonx.providers.speech.config:SpeechConfig",
        "operonx.providers.speech:create_speech",
    ),
    "ocr": ("operonx.providers.ocr:OcrConfig", "operonx.providers.ocr:create_ocr"),
    "notify": ("operonx.providers.notify:NotifyConfig", "operonx.providers.notify:create_notify"),
    "guard": ("operonx.providers.guard:GuardConfig", "operonx.providers.guard:create_guard"),
    # a job's record folder: registered for each job by the project, or declared
    "runs": ("operonx.providers.runs:RunsConfig", "operonx.providers.runs:create_runs"),
}


def _named(ref: str):
    module, _, name = ref.partition(":")
    return getattr(import_module(module), name)


def register_categories(*categories: str) -> None:
    """Register these categories (every one in :data:`CATEGORIES` when none is named).
    Registering one twice is a no-op."""
    for category in categories or tuple(CATEGORIES):
        config, factory = CATEGORIES[category]
        REGISTRY.register(_named(config), _named(factory))


def plugin(*categories: str) -> Tuple[Callable[[], None], Callable[[], bool]]:
    """``(register, is_registered)`` of a 1.x ``*_plugin`` module, for these categories."""
    done = []

    def register() -> None:
        if not done:
            register_categories(*categories)
            done.append(True)

    return register, lambda: bool(done)


register_categories()

from . import (  # noqa: E402,F401 — the 1.x import paths, after the table they read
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
    "CATEGORIES",
    "plugin",
    "register_categories",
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
