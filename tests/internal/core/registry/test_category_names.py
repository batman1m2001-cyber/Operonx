"""A resource category is the name of its kind (``docs/V2_BLOCK_CONTRACTS.md`` §1.5;
``V2_SYSTEM_PLAN.md`` §6 row 8): ``embed``, ``rerank``, ``decide``, ``vector``, ``doc``. The 1.57
names are not read: ``operonx migrate`` rewrites them."""

from __future__ import annotations

import asyncio
import textwrap

import pytest

from operonx import END, PARENT, START, ExecOp, graph
from operonx.core.registry import REGISTRY, ResourceHub

pytestmark = pytest.mark.unit


def _hub(tmp_path, yaml: str) -> ResourceHub:
    path = tmp_path / "resources.yaml"
    path.write_text(textwrap.dedent(yaml), encoding="utf-8")
    return ResourceHub.from_yaml(str(path))


@pytest.fixture
def installed():
    before = ResourceHub._instance

    def install(hub):
        ResourceHub.set_instance(hub)
        return hub

    try:
        yield install
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


def test_the_categories_are_the_kinds_names():
    from operonx.providers.decisions.config import DecisionConfig
    from operonx.providers.doc_stores.config import DocStoreConfig
    from operonx.providers.embeddings.config import EmbeddingConfig
    from operonx.providers.rerankers.config import RerankingConfig
    from operonx.providers.vector_stores.config import VectorStoreConfig

    classes = (EmbeddingConfig, RerankingConfig, DecisionConfig, VectorStoreConfig, DocStoreConfig)
    assert [c._category for c in classes] == ["embed", "rerank", "decide", "vector", "doc"]
    for old in ("embedding", "reranking", "decision", "vector_store", "doc_store", "keycloak"):
        assert REGISTRY.get_class(old) is None


def test_a_block_takes_its_resource_by_its_key_or_bare(tmp_path, installed):
    from operonx.providers.ops import DecisionOp

    installed(
        _hub(
            tmp_path,
            """
            decide:jev:
              api_type: fake
              script: [{refund: {type: noul, noul: 0.9}}]
            """,
        )
    )
    questions = {"refund": {"type": "noul", "instructions": "A refund is asked for."}}

    @graph
    def g(resource: str, state: str):
        d = DecisionOp.of(resource=resource, state=state, questions=questions)
        d["answers"] >> PARENT["answers"]
        START >> d >> END

    for resource in ("decide:jev", "jev"):
        out = asyncio.run(
            ExecOp(g, params={"resource": None, "state": None}).invoke(
                {"resource": resource, "state": "s"}
            )
        )
        assert out["answers"]["refund"]["noul"] == 0.9


def test_a_guard_holds_on_the_category(tmp_path):
    hub = _hub(
        tmp_path,
        """
        decide:jev:
          api_type: fake
          script: [{refund: {type: noul, noul: 0.9}}]
        """,
    )
    seen = []
    remove = ResourceHub.guard("decide:", lambda key, method, args, kwargs: seen.append(key))
    try:
        decider = hub.get("decide:jev")
        asyncio.run(decider.decide("s", {"refund": {"type": "noul"}}))
    finally:
        remove()
    assert seen == ["decide:jev"]
