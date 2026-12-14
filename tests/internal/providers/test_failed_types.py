"""``failed`` on the provider blocks (operonx 2, step 2; ``V2_SYSTEM_PLAN.md`` §8.2).

On ``llm``, each type its Fails row lists (``invalid``, ``refused``,
``timeout``, ``transport``, ``limit``); on ``EmbeddingOp`` with a fake
backend, ``timeout``, ``transport`` and ``limit`` read through the
``EmbeddingError`` that wraps every error. With no handler an llm parse
failure behaves as in 1.57: the fields are ``None``, ``error`` is set.
"""

import asyncio
import logging
from unittest.mock import Mock, patch

import pytest

from operonx.core import END, PARENT, START, GraphOp, Operon, op
from operonx.core.exceptions import LLMRefusalError
from operonx.providers.ops import EmbeddingOp, LLMOp

pytestmark = pytest.mark.unit

SEEN = []


@op
def on_fail(failed: dict) -> dict:
    SEEN.append(failed)
    return {"handled": failed["type"]}


class _Status(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status_code = status


def _completion(content: str, finish_reason: str = "stop"):
    from openai.types.chat.chat_completion import ChatCompletion, Choice
    from openai.types.chat.chat_completion_message import ChatCompletionMessage
    from openai.types.completion_usage import CompletionUsage

    return ChatCompletion(
        id="mock",
        created=1000000,
        model="mock-model",
        object="chat.completion",
        choices=[
            Choice(
                index=0,
                message=ChatCompletionMessage(role="assistant", content=content),
                finish_reason=finish_reason,
            )
        ],
        usage=CompletionUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
    )


class _LLM:
    """Answers *content*, or raises *error*; no call retry (no ``retry:``)."""

    def __init__(self, content: str = "", *, error=None, finish_reason: str = "stop"):
        self.content, self.error, self.finish_reason = content, error, finish_reason
        self.config = None
        self.calls = 0

    async def generate(self, messages, **kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return _completion(self.content, self.finish_reason)


def _run(llms, *, handler=True, **op_kwargs):
    """Run one llm (resource ``primary``) with ``on_fail`` on its error edge."""
    hub = Mock()
    hub.get.side_effect = lambda key: llms[key.split(":", 1)[1]]
    with patch("operonx.providers.ops._utils.ResourceHub") as hub_cls:
        hub_cls.instance.return_value = hub
        with GraphOp(name="chain") as g:
            ex = LLMOp.of(
                name="ex",
                resource="primary",
                prompt={"user": "{text}"},
                text=PARENT["text"],
                **op_kwargs,
            )
            START >> ex >> END
            if handler:
                h = on_fail()
                ex.on_error(h)
                h >> END
        engine = Operon(g)
        out = asyncio.run(engine.run(inputs={"text": "ticket"}))
    return out, f"{engine.name}.ex"


@pytest.fixture(autouse=True)
def _clear():
    SEEN.clear()


# ── llm: each type of its Fails row ─────────────────────────────────────


def test_llm_parse_failure_with_a_handler_is_invalid():
    out, name = _run({"primary": _LLM("not json")}, fields=["urgency: int"], parser="json")
    assert out["handled"] == "invalid"
    (failed,) = SEEN
    assert failed["block"] == "ex" and failed["kind"] == "llm" and failed["attempts"] == 1
    assert "Parse error (json)" in failed["message"]
    entry = out["$errors"][name]
    assert entry == {**entry, "type": "ParserError", "failed": "invalid", "handled": True}


def test_llm_validator_failure_with_a_handler_is_invalid():
    out, name = _run(
        {"primary": _LLM('{"urgency": 5}')},
        fields=["urgency: int"],
        parser="json",
        validators={"urgency": [1, 2, 3]},
        max_retries=1,
    )
    assert out["handled"] == "invalid"
    assert "Validation failed" in SEEN[0]["message"]
    assert out["$errors"][name]["type"] == "ValidatorError"


def test_llm_refusal_is_refused():
    out, _ = _run({"primary": _LLM("", finish_reason="content_filter")})
    assert out["handled"] == "refused"


def test_llm_fallback_chain_all_refused_is_refused():
    llms = {
        "primary": _LLM("", finish_reason="content_filter"),
        "backup": _LLM("", finish_reason="content_filter"),
    }
    out, name = _run(llms, fallback=["backup"])
    assert out["handled"] == "refused"
    assert out["$errors"][name]["type"] == "LLMRefusalError"


def test_llm_fallback_chain_ends_in_its_last_error():
    llms = {"primary": _LLM(error=TimeoutError("slow")), "backup": _LLM(error=_Status(429))}
    out, name = _run(llms, fallback=["backup"])
    assert out["handled"] == "limit"  # the last model's error, through the cause
    assert out["$errors"][name]["type"] == "RuntimeError"  # the text as in 1.57


def test_llm_fallback_primary_error_then_refusal_is_the_error():
    llms = {
        "primary": _LLM(error=ConnectionError("down")),
        "backup": _LLM("", finish_reason="content_filter"),
    }
    out, _ = _run(llms, fallback=["backup"])
    assert out["handled"] == "transport"


def test_llm_fallback_chain_without_a_handler_raises_as_before():
    """The message is 1.57's; only the exception's class (all refused) or
    its cause (otherwise) is new."""
    llm = LLMOp(name="x", resource="primary", fallback=["backup"])
    llm._llms = [_LLM(error=TimeoutError("slow"))]
    llm._fallback_llms = [_LLM(error=ConnectionError("down"))]
    llm._initialized = True
    with pytest.raises(RuntimeError, match="All fallback models failed or refused") as caught:
        asyncio.run(llm._llm_call_with_fallback({"messages": [{"role": "user", "content": "h"}]}))
    assert isinstance(caught.value.__cause__, ConnectionError)

    llm._llms = [_LLM("", finish_reason="content_filter")]
    llm._fallback_llms = [_LLM("", finish_reason="content_filter")]
    with pytest.raises(LLMRefusalError, match="All fallback models failed or refused"):
        asyncio.run(llm._llm_call_with_fallback({"messages": [{"role": "user", "content": "h"}]}))


@pytest.mark.parametrize(
    "error, expected",
    [
        (TimeoutError("slow"), "timeout"),
        (ConnectionError("gateway down"), "transport"),
        (_Status(503), "transport"),
        (_Status(429), "limit"),
    ],
)
def test_llm_hard_failures(error, expected):
    out, name = _run({"primary": _LLM(error=error)})
    assert out["handled"] == expected
    assert out["$errors"][name]["failed"] == expected


def test_llm_on_failure_error_is_ignored_with_a_handler(caplog):
    with caplog.at_level(logging.WARNING, logger="operonx"):
        out, name = _run(
            {"primary": _LLM(error=_Status(429))},
            fields=["urgency: int"],
            parser="json",
            on_failure="error",
        )
    assert out["handled"] == "limit"
    assert "on_failure= is ignored" in caplog.text


# ── llm with no handler: as in 1.57 ─────────────────────────────────────


def test_llm_parse_failure_without_a_handler_does_not_raise():
    out, name = _run(
        {"primary": _LLM("not json")}, handler=False, fields=["urgency: int"], parser="json"
    )
    assert out["urgency"] is None
    assert out["error"].startswith("Parse error (json)")
    entry = out["$errors"][name]
    assert entry["type"] == "ParserError" and entry["failed"] == "invalid"
    assert "handled" not in entry


def test_llm_on_failure_error_without_a_handler_is_unchanged():
    out, name = _run(
        {"primary": _LLM(error=ConnectionError("gateway down"))},
        handler=False,
        fields=["urgency: int"],
        parser="json",
        on_failure="error",
    )
    assert out["urgency"] is None
    assert out["error"] == "ConnectionError: gateway down"
    entry = out["$errors"][name]
    assert entry["handled"] is True and entry["failed"] == "transport"


# ── one I/O block: EmbeddingOp, its errors wrapped in EmbeddingError ────


class _Backend:
    def __init__(self, error):
        self.error = error

    async def run(self, texts):
        raise self.error


@pytest.mark.parametrize(
    "error, expected",
    [
        (TimeoutError("embedding server too slow"), "timeout"),
        (ConnectionError("embedding server down"), "transport"),
        (_Status(429), "limit"),
    ],
)
def test_embedding_failure_through_the_wrapped_cause(error, expected):
    with GraphOp(name="emb") as g:
        e = EmbeddingOp.of(name="e", resource="bge", texts=PARENT["texts"])
        h = on_fail()
        START >> e >> END
        e.on_error(h)
        h >> END
    e.backend, e._initialized = _Backend(error), True
    engine = Operon(g)
    out = asyncio.run(engine.run(inputs={"texts": ["a", "b"]}))
    assert out["handled"] == expected
    (failed,) = SEEN
    assert failed["kind"] == "embed" and failed["block"] == "e"
    entry = out["$errors"][f"{engine.name}.e"]
    assert entry["type"] == "EmbeddingError" and entry["failed"] == expected
