"""``operonx know <Name>`` and ``operonx know resource <category>``: a reference read from
the code when it is asked for (``operonx.know.reference``), so it cannot go stale.

Round r2 of the rebuild: the agent read the library's source 22 times for what a
signature, a docstring line and a resource's fields would have told it.
"""

from __future__ import annotations

import enum
import importlib

import pytest

from operonx import know
from operonx.know import reference as ref

pytestmark = pytest.mark.unit

NAMES = sorted(ref.public_names())


def _answer(name: str) -> str:
    found, text = know.lookup(name)
    assert found, name
    return text


def test_the_names_cover_the_exports_asked_for():
    import operonx
    import operonx.providers.ops as ops
    import operonx.stores as stores

    wanted = [n for n in operonx.__all__ + ops.__all__ + stores.__all__ if not n.startswith("_")]
    assert set(wanted) <= set(NAMES)


@pytest.mark.parametrize("name", NAMES)
def test_every_public_name_has_an_answer_under_the_limit(name):
    found = ref.find(name)
    assert found is not None
    generated = ref.reference(found[0], found[2], found[1])
    assert know.tokens(generated) <= ref.LIMIT, name
    assert generated.isascii(), name


def test_every_public_name_has_a_first_docstring_line():
    """The names whose own docstring (or ``#:`` comment) has no first line, listed."""
    assert ref.undocumented() == []


def test_a_class_answer_has_its_signature_and_a_line_per_parameter():
    text = _answer("Retry")
    assert "from operonx import Retry" in text
    assert "Retry(max_attempts=3" in text
    assert "- max_attempts: int = 3 -- attempts in all" in text
    assert "How it is used: `operonx know handle a failure`" in text


def test_a_member_is_answered_by_its_dotted_name():
    text = _answer("Store.writes")
    assert "idempotent" in text and "writes(" in text


def test_a_value_is_answered_from_its_comment_not_its_type():
    assert "Where a graph begins" in _answer("START")
    assert "DummyOp" in _answer("START")  # its type is named, its type's doc is not used


def test_a_card_of_the_same_name_wins():
    text = _answer("EmbeddingOp")
    assert text.startswith(know.card("embed"))
    assert _answer("check").startswith(know.card("check"))


def test_the_card_gets_only_the_parameters_it_does_not_name():
    card = know.card("embed")
    text = _answer("EmbeddingOp")
    extra = text[len(card) :]
    for line in extra.splitlines()[2:]:
        name = line[2:].split(":")[0].split(" ")[0]
        assert name not in card


def test_a_lower_case_word_still_finds_its_page():
    assert know.lookup("retry") == (True, know.recipe("handle a failure"))


def test_the_map_says_to_ask_rather_than_read_the_source():
    assert ref.ASK in know.render_map().splitlines()[2]


# -- resources --------------------------------------------------------------------------


def _specs():
    from operonx.core.registry import REGISTRY
    from operonx.core.registry.resource_hub import _load_builtin_categories

    _load_builtin_categories()
    out = []
    for category in sorted(REGISTRY.categories()):
        out.append(category)
        field = REGISTRY.get_class(category).model_fields.get("api_type")
        kinds = getattr(field, "annotation", None)
        if isinstance(kinds, type) and issubclass(kinds, enum.Enum):
            out += [f"{category}:{m.value}" for m in kinds]
    return out


@pytest.mark.parametrize("spec", _specs())
def test_every_resource_answer_is_under_the_limit(spec):
    text = _answer(f"resource {spec}")
    assert know.tokens(text) <= ref.LIMIT, spec
    assert text.isascii(), spec


def test_a_resource_lists_every_field_with_type_default_and_line():
    text = _answer("resource embed:vllm")
    for field in ("base_url", "timeout", "retry", "embed_batch_size", "dimensions"):
        assert f"- {field}:" in text, field
    assert "- timeout: float = 30.0 -- Seconds one request" in text
    assert "input_name" not in text  # Triton only


def test_an_llm_api_type_reads_its_own_config_class():
    assert "(OpenAIConfig)" in _answer("resource llm:openai")
    assert "(AnthropicConfig)" in _answer("resource llm:anthropic")


@pytest.mark.parametrize("spec", ["embed", "embed:vllm", "llm:openai", "store", "rerank"])
def test_the_resources_projects_use_have_a_line_for_every_field(spec):
    category, _, api_type = spec.partition(":")
    missing = [f for f, _, _, line in ref.resource_fields(category, api_type or None) if not line]
    assert missing == [], f"{spec}: {missing}"


def test_an_unknown_category_or_api_type_names_what_there_is():
    found, text = know.lookup("resource nope")
    assert not found and "embed" in text
    found, text = know.lookup("resource embed:nope")
    assert not found and "vllm" in text


def test_an_answer_is_made_from_the_code_at_call_time(monkeypatch):
    """Nothing is stored: a docstring changed is the answer changed."""
    module = importlib.import_module("operonx.core.policy")
    monkeypatch.setattr(module.Timeout, "__doc__", "A new first line.\n\nArgs:\n    run: new.")
    assert "A new first line." in _answer("Timeout")
