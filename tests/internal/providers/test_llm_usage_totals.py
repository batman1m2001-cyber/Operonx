"""The llm block counts every answer it gets and prices cached tokens
(``V2_SYSTEM_PLAN.md`` §15.2, W1).

qc-snatcher counted tokens and cost by patching ``OpenAISDKModel.generate``
with a process-wide total and multipliers chosen by the model's name. These
tests hold the library to the same numbers: one reading of the gateways' two
usage shapes, qc's own formula as the oracle for the two resources it prices,
and every answer a run of the block got — a re-ask, a refused primary, a
retried empty answer, a block that failed after spending — in its ``usage``.
"""

from __future__ import annotations

import itertools
from types import SimpleNamespace

import pytest

import operonx
from operonx import END, START, ExecOp, graph
from operonx.providers.llms.anthropic import AnthropicModel
from operonx.providers.llms.base import BaseLLM
from operonx.providers.llms.config import FakeConfig
from operonx.providers.llms.databricks import DatabricksAnthropic, DatabricksGemini
from operonx.providers.ops import LLMOp
from operonx.providers.ops.llm import price
from operonx.testing import fake_model

pytestmark = pytest.mark.unit

# ── one reading of usage ─────────────────────────────────────────────────

#: Claude through the Databricks gateway: the cache counts flat, Anthropic's names.
FLAT_CLAUDE = {
    "prompt_tokens": 1200,
    "completion_tokens": 80,
    "total_tokens": 1280,
    "cache_read_input_tokens": 900,
    "cache_creation_input_tokens": 250,
}
#: Gemini: the cache hit nested (OpenAI's shape), the thinking flat.
NESTED_GEMINI = {
    "prompt_tokens": 3000,
    "completion_tokens": 40,
    "total_tokens": 3040,
    "prompt_tokens_details": {"cached_tokens": 2048},
    "reasoning_tokens": 300,
}
#: OpenAI's own: the thinking nested.
NESTED_REASONING = {
    "prompt_tokens": 10,
    "completion_tokens": 50,
    "total_tokens": 60,
    "completion_tokens_details": {"reasoning_tokens": 30},
}


def test_usage_is_read_in_both_shapes():
    claude = LLMOp._normalize_usage(FLAT_CLAUDE)
    assert (claude["cached_tokens"], claude["cache_write_tokens"]) == (900, 250)
    gemini = LLMOp._normalize_usage(NESTED_GEMINI)
    assert (gemini["cached_tokens"], gemini["reasoning_tokens"]) == (2048, 300)
    assert LLMOp._normalize_usage(NESTED_REASONING)["reasoning_tokens"] == 30
    # the library's Anthropic client says `cache_write_tokens` itself: that one wins
    own = LLMOp._normalize_usage({**FLAT_CLAUDE, "cache_write_tokens": 7})
    assert own["cache_write_tokens"] == 7
    assert LLMOp._normalize_usage({}) == dict.fromkeys(own, 0)
    assert (
        LLMOp._normalize_usage({"prompt_tokens": None, "reasoning_tokens": "x"})["prompt_tokens"]
        == 0
    )


def test_cache_metrics_is_gone():
    import operonx.providers.llms.base as base

    assert not hasattr(base, "cache_metrics")


# ── the price, against qc-snatcher's formula ─────────────────────────────


def qc_cost(raw: dict, model: str, pi: float, po: float) -> float:
    """`_generate_with_usage_log` of qc-snatcher ``src/core/_bootstrap.py`` (8e70727)."""
    pt, ct = raw.get("prompt_tokens") or 0, raw.get("completion_tokens") or 0
    cr = raw.get("cache_read_input_tokens") or 0
    cw = raw.get("cache_creation_input_tokens") or 0
    cr = cr or (raw.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    rt = raw.get("reasoning_tokens") or 0
    rt = rt or (raw.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
    anthropic = "claude" in model.lower()
    cost = 0.0
    if pi and po:
        cost += max(0, pt - cr) * pi
        cost += cr * pi * (0.1 if anthropic else 0.25)
        if anthropic:
            cost += cw * pi * 1.25
            cost += ct * po
        else:
            cost += (ct + rt) * po
    return cost


def _priced(cls, **prices):
    """An llm of class *cls*'s accounting, with *prices* on its resource."""
    return SimpleNamespace(
        config=SimpleNamespace(**prices),
        prompt_has_cache_writes=cls.prompt_has_cache_writes,
        completion_has_reasoning=cls.completion_has_reasoning,
    )


#: qc-snatcher's resources after W1 (resources.yaml).
CLAUDE = dict(
    cost_per_input_token=0.000003,
    cost_per_output_token=0.000015,
    cost_per_cached_token=0.0000003,
    cost_per_cache_write_token=0.00000375,
)
GEMINI = dict(
    cost_per_input_token=0.000000075,
    cost_per_output_token=0.0000003,
    cost_per_cached_token=0.00000001875,
)

GRID = list(itertools.product((0, 1, 4096), (0, 1, 2048), (0, 3, 1000), (0, 7, 900), (0, 250)))


@pytest.mark.parametrize("pt,cr,cw,ct,rt", GRID)
def test_the_price_is_qc_snatchers_for_its_two_configurations(pt, cr, cw, ct, rt):
    claude_raw = {
        "prompt_tokens": pt,
        "completion_tokens": ct,
        "cache_read_input_tokens": cr,
        "cache_creation_input_tokens": cw,
    }
    claude = price(_priced(DatabricksAnthropic, **CLAUDE), LLMOp._normalize_usage(claude_raw))
    assert claude == pytest.approx(
        qc_cost(claude_raw, "system.ai.claude-sonnet-4-6", 0.000003, 0.000015), rel=1e-12, abs=1e-15
    )
    gemini_raw = {
        "prompt_tokens": pt,
        "completion_tokens": ct,
        "prompt_tokens_details": {"cached_tokens": cr},
        "reasoning_tokens": rt,
    }
    gemini = price(_priced(DatabricksGemini, **GEMINI), LLMOp._normalize_usage(gemini_raw))
    assert gemini == pytest.approx(
        qc_cost(gemini_raw, "system.ai.gemini-3-flash", 0.000000075, 0.0000003),
        rel=1e-12,
        abs=1e-15,
    )


def test_what_a_client_counts_is_its_class():
    assert (BaseLLM.prompt_has_cache_writes, BaseLLM.completion_has_reasoning) == (False, True)
    assert AnthropicModel.prompt_has_cache_writes is True  # it adds the writes into prompt
    assert DatabricksAnthropic.prompt_has_cache_writes is False
    assert DatabricksGemini.completion_has_reasoning is False
    usage = LLMOp._normalize_usage({**FLAT_CLAUDE, "cache_write_tokens": 250})
    rates = dict(cost_per_input_token=1.0, cost_per_output_token=0.0)
    # 1200 prompt, 900 read, 250 written: inside the prompt, 50 are left uncached
    assert price(_priced(AnthropicModel, **rates), usage) == 50 + 900 + 250
    assert price(_priced(DatabricksAnthropic, **rates), usage) == 300 + 900 + 250


def test_unset_cache_rates_are_the_input_rate_and_no_price_is_none():
    usage = LLMOp._normalize_usage(FLAT_CLAUDE)
    plain = price(_priced(BaseLLM, cost_per_input_token=0.000002), usage)
    assert plain == pytest.approx((1200 + 250) * 0.000002)  # the writes on top, at the input rate
    assert price(_priced(BaseLLM), usage) is None
    assert price(_priced(BaseLLM, cost_per_input_token="free"), usage) is None
    assert price(SimpleNamespace(), usage) is None


def test_a_negative_price_is_refused_naming_the_field():
    for field in ("cost_per_input_token", "cost_per_cached_token", "cost_per_cache_write_token"):
        with pytest.raises(ValueError, match=field):
            FakeConfig.model_validate({"api_type": "fake", field: -0.1})
    ok = FakeConfig.model_validate({"api_type": "fake", **CLAUDE})
    assert ok.cost_per_cache_write_token == 0.00000375


# ── every answer a run of the block got ──────────────────────────────────

PRIMARY = dict(cost_per_input_token=0.001, cost_per_output_token=0.01)
BACKUP = dict(cost_per_input_token=0.002, cost_per_output_token=0.02)


@pytest.fixture
def hub(tmp_path):
    before = operonx.ResourceHub._instance
    p = tmp_path / "resources.yaml"
    p.write_text("{}\n")
    operonx.ResourceHub.set_instance(operonx.ResourceHub.from_yaml(p))
    yield operonx.ResourceHub._instance
    operonx.ResourceHub.set_instance(before)


def _fixed(model, prompt=100, completion=10):
    """Every answer of *model* uses *prompt* / *completion* tokens; one that
    says ``REFUSE`` is the provider's refusal (``content_filter``)."""
    from openai.types import CompletionUsage

    model._usage = lambda messages, text: CompletionUsage(
        prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
    )
    answer = model.generate

    async def generate(messages, *args, **kwargs):
        got = await answer(messages, *args, **kwargs)
        if got.choices[0].message.content == "REFUSE":
            got.choices[0].finish_reason = "content_filter"
        return got

    model.generate = generate
    return model


async def _run(**llm):
    @graph
    def g(q):
        s = LLMOp.of(prompt="{q}", q=q, **llm)
        START >> s >> END

    handle = ExecOp(g, params={"q": None}, errors="record").start(inputs={"q": "hi"})
    out = await handle.result()
    (node,) = [n for n in handle.trace.nodes if n.op_type == "llm"]
    return out, node


ONE = 100 * 0.001 + 10 * 0.01  # one answer at the primary's price


async def test_one_answer_is_counted_once(hub):
    with fake_model("ok", key="llm:t9e_a", **PRIMARY) as m:
        _fixed(m)
        out, node = await _run(resource="t9e_a")
    assert out["usage"]["requests"] == 1 and out["usage"]["prompt_tokens"] == 100
    assert out["cost_usd"] == pytest.approx(ONE)
    assert node.outputs["usage"] == out["usage"]


async def test_a_semantic_re_ask_counts_both_answers(hub):
    with fake_model("not json", '{"a": 1}', key="llm:t9e_a", **PRIMARY) as m:
        _fixed(m)
        out, _ = await _run(resource="t9e_a", fields=["a: int"], parser="json", max_retries=1)
    assert out["a"] == 1
    assert (out["usage"]["requests"], out["usage"]["prompt_tokens"]) == (2, 200)
    assert out["cost_usd"] == pytest.approx(2 * ONE)


async def test_a_refused_primary_and_its_fallback_each_at_their_own_price(hub):
    with (
        fake_model("REFUSE", key="llm:t9e_a", **PRIMARY) as a,
        fake_model("ok", key="llm:t9e_b", **BACKUP) as b,
    ):
        _fixed(a), _fixed(b)
        out, _ = await _run(resource="t9e_a", fallback=["t9e_b"])
    assert (out["content"], out["model_used"]) == ("ok", "t9e_b")
    assert out["usage"]["requests"] == 2
    assert out["cost_usd"] == pytest.approx(ONE + (100 * 0.002 + 10 * 0.02))


async def test_an_empty_answer_retried_is_counted(hub):
    retry = {"max_attempts": 2, "initial": 0.01}
    with fake_model("", "ok", key="llm:t9e_a", retry=retry, **PRIMARY) as m:
        _fixed(m)
        out, _ = await _run(resource="t9e_a")
    assert out["content"] == "ok" and len(m.calls) == 2
    assert out["usage"]["requests"] == 2 and out["cost_usd"] == pytest.approx(2 * ONE)


async def test_a_block_failing_after_its_re_asks_keeps_what_it_spent_on_the_trace(hub):
    with fake_model("never json", key="llm:t9e_a", **PRIMARY) as m:
        _fixed(m)
        out, node = await _run(resource="t9e_a", fields=["a: int"], parser="json", max_retries=2)
    assert out["$errors"] and node.status == "error"
    assert node.outputs["usage"]["requests"] == 3
    assert node.outputs["cost_usd"] == pytest.approx(3 * ONE)
    from operonx.app.jobs.record import run_cost

    spent = run_cost(SimpleNamespace(nodes=[node]))
    assert (spent["usage"]["requests"], spent["cost_usd"]) == (3, pytest.approx(3 * ONE))


def test_a_stream_counts_its_last_frame():
    op = LLMOp(name="t9e_stream", resource="t9e_a")
    op._llms = [_priced(BaseLLM, **PRIMARY)]
    acc = op._new_stream_acc()
    acc["usage_raw"] = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
    last = op._stream_final(acc, "t9e_a")
    assert last["usage"]["requests"] == 1 and last["cost_usd"] == pytest.approx(ONE)
