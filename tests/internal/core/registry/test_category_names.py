"""A resource category is the name of its kind (``docs/V2_BLOCK_CONTRACTS.md`` §1.5;
``V2_SYSTEM_PLAN.md`` §6 row 8): ``embed``, ``rerank``, ``decide``, ``vector``, ``doc``. The 1.57
names are read through 2.x, in ``resources.yaml``, in ``Block.of(resource="old:name")`` and in
code, with one deprecation warning per name."""

from __future__ import annotations

import asyncio
import textwrap
import warnings

import pytest

from operonx import END, PARENT, START, ExecOp, graph
from operonx.core.registry import REGISTRY, ResourceHub
from operonx.core.registry import config_registry as cr

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def fresh_warnings(monkeypatch):
    monkeypatch.setattr(cr, "_WARNED", set())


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


def _renames(record):
    return [str(w.message) for w in record if issubclass(w.category, DeprecationWarning)]


def test_the_renamed_categories_are_the_kinds_names():
    assert cr.RENAMED_CATEGORIES == {
        "embedding": "embed", "reranking": "rerank", "decision": "decide",
        "keycloak": "auth", "oauth2": "auth", "vector_store": "vector", "doc_store": "doc",
    }  # fmt: skip
    from operonx.providers.decisions.config import DecisionConfig
    from operonx.providers.doc_stores.config import DocStoreConfig
    from operonx.providers.embeddings.config import EmbeddingConfig
    from operonx.providers.rerankers.config import RerankingConfig
    from operonx.providers.vector_stores.config import VectorStoreConfig

    classes = (EmbeddingConfig, RerankingConfig, DecisionConfig, VectorStoreConfig, DocStoreConfig)
    assert [c._category for c in classes] == ["embed", "rerank", "decide", "vector", "doc"]


def test_an_old_name_in_code_finds_the_class_and_is_warned_of_once():
    from operonx.providers.embeddings.config import EmbeddingConfig

    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        assert REGISTRY.get_class("embed") is EmbeddingConfig
        assert _renames(record) == []
        assert REGISTRY.get_class("embedding") is EmbeddingConfig
        assert REGISTRY.get_class("embedding") is EmbeddingConfig
    (message,) = _renames(record)
    assert "'embedding' is 'embed'" in message


def test_an_old_name_in_resources_yaml_is_found_under_either_name(tmp_path):
    hub = _hub(
        tmp_path,
        """
        doc_store:main:
          api_type: memory
          documents: [{id: "1", text: "a"}]
        """,
    )
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        new, old = hub.get("doc:main"), hub.get("doc_store:main")
        assert hub.declares("doc:main") and hub.has("doc_store:main")
    assert new is old  # one resource, one instance
    assert len(_renames(record)) == 1  # one warning for the name
    assert hub.keys() == ["doc_store:main"]  # declared as it is written


def test_a_new_name_in_resources_yaml_is_found_by_the_old_one(tmp_path):
    hub = _hub(
        tmp_path,
        """
        doc:main:
          api_type: memory
        """,
    )
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        assert hub.get("doc_store:main") is hub.get("doc:main")
    assert len(_renames(record)) == 1  # the code asked by the old name


def test_a_block_takes_its_resource_by_either_name_or_bare(tmp_path, installed):
    from operonx.providers.ops import DecisionOp

    installed(
        _hub(
            tmp_path,
            """
            decision:jev:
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

    for resource in ("decide:jev", "decision:jev", "jev"):
        out = asyncio.run(
            ExecOp(g, params={"resource": None, "state": None}).invoke(
                {"resource": resource, "state": "s"}
            )
        )
        assert out["answers"]["refund"]["noul"] == 0.9


def test_a_guard_holds_under_either_name(tmp_path):
    hub = _hub(
        tmp_path,
        """
        decision:jev:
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
    assert seen == ["decision:jev"]  # the key as declared


def test_a_name_that_was_not_renamed_is_left_alone(tmp_path):
    assert cr.other_name("llm:gpt") is None and cr.other_names("llm:gpt") == ()
    assert cr.other_name("embedding:bge") == "embed:bge"
    assert cr.other_name("embed:bge") == "embedding:bge"
