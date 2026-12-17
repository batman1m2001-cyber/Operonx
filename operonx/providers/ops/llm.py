"""LLMOp — unified prompt-formatting + language-model op for operonx-providers.

Takes exactly one of ``prompt=`` (a template — str or dict — formatted with
template variables from ``**kwargs``) or ``messages=`` (a ready OpenAI
messages array, never formatted). Calls the LLM via ResourceHub. Supports
streaming, load balancing, fallback chains, and OpenAI Batch API mode.
"""

import asyncio
import random
import re
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Union

from operonx.core import LOGGER
from operonx.core.configs import OpType
from operonx.core.exceptions import LLMRefusalError, ParserError, PromptError, ValidatorError
from operonx.core.media import Media
from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, should_emit_for_channel, split_shorthand_kwargs
from operonx.core.policy import _http_status, resource_retry, retry_call
from operonx.core.registry.resource_hub import ResourceHub, invalidate_token, refresh_token
from operonx.core.utils.common import Param
from operonx.providers.llms.base import normalize_tool_call
from operonx.providers.ops._runtime_resource import RESOURCE_PARAM, per_call, take_resource
from operonx.providers.ops._utils import resolve_hub
from operonx.providers.parsing import (
    ExtractField,
    Validators,
    check_output_keys,
    parse_and_extract,
)

if TYPE_CHECKING:
    from operonx.providers.llms.base import BaseLLM


# LLM knobs — never treated as template variables.
_LLM_PARAM_KEYS = (
    "prompt",
    "messages",
    "temperature",
    "max_tokens",
    "tools",
    "tool_choice",
    "response_format",
    "top_p",
    "stop",
    "frequency_penalty",
    "presence_penalty",
    "seed",
    "logprobs",
    "top_logprobs",
    "n",
    "user",
)
RESERVED_KEYS = frozenset(_LLM_PARAM_KEYS)


_NO_ON_FAILURE = (
    "LLMOp(on_failure=...) and the llm's `error` output were removed in operonx 2: a hard, "
    "parse or validator failure is a failure of the op. Wire a handler with "
    "llm.on_error(handler) and read its `failed`, or let the run's errors= setting take it."
)


def _mime_from_data_url(url: str) -> Optional[str]:
    """Extract the mime type from a ``data:image/png;base64,...`` header."""
    if not url.startswith("data:"):
        return None
    head = url[5:].split(",", 1)[0]
    if not head:
        return None
    return head.split(";", 1)[0] or None


def _textlike(content: Any) -> bool:
    """Shapes `_content_to_text` can speak for. Anything else is unknown."""
    return isinstance(content, (str, list))


def _content_to_text(content: Any) -> str:
    """Collapse a completion's content slot into the string we promise.

    `content` is declared `Param(type=str, required=True)` and every
    consumer treats it as one — `parse_and_extract` calls `.strip()` on
    it first thing. Most providers oblige. Some do not: an endpoint
    speaking the Anthropic/Gemini content-parts dialect answers with a
    *list* of blocks, and the op handed that list straight on.

        [{"type": "text", "text": "{...}", "thoughtSignature": "..."}]

    The failure is worth describing because it looks like nothing. The
    model answers correctly, the call returns 200, and parsing dies on
    `'list' object has no attribute 'strip'`, so a correct answer fails
    the op as a reply that does not parse.

    Blocks without text — reasoning signatures, refusals, tool
    payloads — are dropped rather than stringified: they are not the
    generated text, and `reasoning_content` already carries thinking
    into `extras`. A list with no text at all collapses to `""`, which
    `_is_empty_completion` then treats as an empty completion, so the
    transport retry can do its job instead of a parser reporting a
    type error about it.

    hush carried this same collapse, in this same method, naming the same
    model in its comment. The port dropped it, so this is a regression
    being repaid rather than a new capability — which is also why the
    block reads `text` *then* `content`: a provider that labels the slot
    the second way was already known to exist.
    """
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
                continue
            if isinstance(block, dict):
                text = block.get("text") or block.get("content")
            else:
                text = getattr(block, "text", None)
            if isinstance(text, str):
                parts.append(text)
        return "".join(parts)
    return str(content)


def _is_empty_completion(result: Any) -> bool:
    """True when an LLM result's content slot is definitely empty.

    Handles both shapes reaching :meth:`LLMOp._call_with_retry`: a raw
    ChatCompletion (choices/message.content) and an already-extracted
    dict. Unknown shapes return False — an unfamiliar-but-valid response
    should not be retried into a rate limit.
    """
    if isinstance(result, dict):
        content = result.get("content")
        if content is None:
            return True
        return not _content_to_text(content).strip() if _textlike(content) else False

    try:
        choice = result.choices[0]
    except (AttributeError, IndexError, TypeError):
        return False
    message = getattr(choice, "message", None)
    if message is None:
        return False
    content = getattr(message, "content", None)
    if content is None:
        return True
    return not _content_to_text(content).strip() if _textlike(content) else False


#: The keys of an llm block's ``usage``, besides ``requests`` (the answers counted).
USAGE_KEYS = (
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cached_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _tokens(value: Any) -> int:
    return int(value) if _number(value) else 0


def _usage_dump(completion: Any) -> Dict[str, Any]:
    """An answer's raw usage as a dict (the SDK's model, extras included)."""
    usage = getattr(completion, "usage", None)
    if not usage:
        return {}
    if isinstance(usage, dict):
        return usage
    dump = getattr(usage, "model_dump", None)
    out = dump() if callable(dump) else None
    return out if isinstance(out, dict) else {}


def price(llm: Any, usage: Optional[Dict[str, Any]]) -> Optional[float]:
    """USD for one answer of *llm* with this normalized *usage*; ``None``
    when its resource sets neither an input nor an output price.

    ::

        uncached = max(0, prompt - cached - (written if prompt_has_cache_writes else 0))
        cost = uncached * in + cached * cached_rate + written * write_rate
             + (completion + (0 if completion_has_reasoning else reasoning)) * out

    ``cost_per_cached_token`` and ``cost_per_cache_write_token`` unset are the
    input rate. What the numbers count is the client class's
    (``BaseLLM.prompt_has_cache_writes``, ``completion_has_reasoning``), not
    the resource's. Never raises: a price that is not a number is ``None``.
    """
    try:
        config = getattr(llm, "config", None)
        if config is None:
            return None
        cost_in = getattr(config, "cost_per_input_token", None)
        cost_out = getattr(config, "cost_per_output_token", None)
        if cost_in is None and cost_out is None:
            return None
        rate_in = 0.0 if cost_in is None else cost_in
        rate_out = 0.0 if cost_out is None else cost_out
        cached_rate = getattr(config, "cost_per_cached_token", None)
        write_rate = getattr(config, "cost_per_cache_write_token", None)
        cached_rate = rate_in if cached_rate is None else cached_rate
        write_rate = rate_in if write_rate is None else write_rate
        if not all(_number(r) for r in (rate_in, rate_out, cached_rate, write_rate)):
            return None
        u = usage if isinstance(usage, dict) else {}
        prompt, completion = _tokens(u.get("prompt_tokens")), _tokens(u.get("completion_tokens"))
        cached, written = _tokens(u.get("cached_tokens")), _tokens(u.get("cache_write_tokens"))
        reasoning = _tokens(u.get("reasoning_tokens"))
        writes_inside = getattr(llm, "prompt_has_cache_writes", False) is True
        reasoning_inside = getattr(llm, "completion_has_reasoning", True) is not False
        uncached = max(0, prompt - cached - (written if writes_inside else 0))
        out = completion + (0 if reasoning_inside else reasoning)
        return float(
            uncached * rate_in + cached * cached_rate + written * write_rate + out * rate_out
        )
    except Exception:  # pragma: no cover - annotation must never fail a call
        LOGGER.debug("cost computation failed for %s", type(llm).__name__, exc_info=True)
        return None


class _Spend:
    """What one run of an llm block spent: every answer it got back, summed, and the
    same per model (``by_model``: the resource that answered, ``flash`` for
    ``llm:flash``; a fallback's answers under the fallback's name)."""

    __slots__ = ("usage", "cost", "requests", "models", "name_of")

    def __init__(self, name_of: Optional[Callable[[Any], str]] = None) -> None:
        self.usage: Dict[str, int] = {k: 0 for k in USAGE_KEYS}
        self.cost: Optional[float] = None
        self.requests = 0
        self.models: Dict[str, "_Spend"] = {}
        self.name_of = name_of

    def add(
        self, usage: Dict[str, Any], cost: Optional[float], model: Optional[str] = None
    ) -> None:
        self.requests += 1
        for key, value in usage.items():
            if _number(value):
                self.usage[key] = self.usage.get(key, 0) + value
        if cost is not None:
            self.cost = (self.cost or 0.0) + cost
        if model is not None:
            self.models.setdefault(model, _Spend()).add(usage, cost)

    def outputs(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "usage": {**self.usage, "requests": self.requests},
            "cost_usd": self.cost,
        }
        if self.models:
            out["by_model"] = {
                name: {"usage": {**m.usage, "requests": m.requests}, "cost_usd": m.cost}
                for name, m in self.models.items()
            }
        return out


def model_name(resource: Any) -> str:
    """The name a model's spending is kept under (``by_model``): an llm resource's
    name, ``flash`` for ``llm:flash`` and for ``flash``."""
    key = str(resource)
    return key.split(":", 1)[1] if key.startswith("llm:") else key


#: The tally of the block run in progress (``LLMOp._generate_core``); None outside one.
_SPEND: "ContextVar[Optional[_Spend]]" = ContextVar("operonx_llm_spend", default=None)


def _count(completion: Any, llm: Any) -> None:
    """Add one answer to the block run's tally, at *llm*'s own price."""
    spend = _SPEND.get()
    if spend is None:
        return
    try:
        usage = LLMOp._normalize_usage(_usage_dump(completion))
        name = spend.name_of(llm) if spend.name_of is not None else None
        spend.add(usage, price(llm, usage), name)
    except Exception:  # pragma: no cover - counting must never fail a call
        LOGGER.debug("usage count failed for %s", type(llm).__name__, exc_info=True)


def _note_rendered_prompts(inputs: Dict[str, Any]) -> None:
    """An input that was rendered from a named prompt (``prompt(...).render``
    in an upstream op) says so on this execution's run row — the prompt a
    call used is then known even when it was chosen at run time."""
    from operonx.core.runtime import _current_frame
    from operonx.prompts import RenderedPrompt

    refs = []
    for key, value in inputs.items():
        if isinstance(value, RenderedPrompt):
            refs += [{"input": key, **ref} for ref in value.refs]
    if not refs:
        return
    frame = _current_frame.get()
    if frame is not None:
        frame.attrs = {**(frame.attrs or {}), "prompts": refs}


def _note_composite(rendered: Any, role: Optional[str] = None) -> None:
    """A composite prompt rendered in this call: the run row gets every object
    it linked (``prompts``) and the tree of what each pick chose (``prompt_tree``)."""
    from operonx.core.runtime import _current_frame

    frame = _current_frame.get()
    if frame is None:
        return
    attrs = dict(frame.attrs or {})
    refs = [({"part": role, **r} if role and "part" not in r else r) for r in rendered.refs]
    had = attrs.get("prompts") or []
    attrs["prompts"] = had + [r for r in refs if r not in had]
    tree = {"role": role, **rendered.tree} if role else rendered.tree
    if "prompt_tree" in attrs:
        trees = (
            attrs["prompt_tree"]
            if isinstance(attrs["prompt_tree"], list)
            else [attrs["prompt_tree"]]
        )
        if tree not in trees:  # the messages are built more than once per call
            attrs["prompt_tree"] = trees + [tree]
    else:
        attrs["prompt_tree"] = tree
    frame.attrs = attrs


def _render_composite(prompt: Any, vars: Dict[str, Any], role: Optional[str] = None) -> Any:
    try:
        rendered = prompt.render(**vars)
    except KeyError as e:
        missing = [v for v in prompt.variables if v not in vars]
        raise PromptError(
            message=f"Missing value(s) for prompt {prompt.name!r}: {e.args[0] if e.args else e}",
            prompt=prompt.ref,
            missing_vars=missing,
            original_error=e,
        ) from e
    _note_composite(rendered, role)
    return rendered


class LLMOp(BaseOp):
    """Op that formats a prompt and calls a language model via ResourceHub.

    Give it exactly one of ``prompt=`` or ``messages=``.

    ``prompt=`` is a **template**, and every string in it is
    ``str.format_map``-substituted with the non-reserved kwargs:

    * **str** — one user message: ``"Hello {name}"``.
    * **dict** with ``system`` / ``user`` keys — the standard two-message call.

    ``messages=`` is a **conversation**: a full OpenAI messages array, passed
    through untouched. Use it whenever the content is data rather than a
    template — an agent's history, a multimodal block assembled upstream,
    anything past two messages.

    The split exists because formatting a conversation is destructive. Any
    brace in any message — a tool returning ``{"city": "Hanoi"}``, a user
    pasting CSS, the model's own tool-call arguments — becomes a template
    variable that does not exist, and the run dies on the *next* model call.
    ``prompt=`` used to accept a list, which made that the default outcome
    for every agent.

    Inputs:
        prompt (str | dict): Message template. Mutually exclusive with ``messages``.
        messages (list): Ready OpenAI messages array, never formatted.
        temperature (float): Sampling temperature. Default: 0.0.
        max_tokens (int): Max output tokens. Default: None.
        tools (list): Tool/function definitions. Default: None.
        tool_choice (str | dict): Tool selection strategy. Default: None.
        response_format (dict): Structured output format. Default: None.
        <var> (any): Template variables (``{var}`` placeholders).

    Outputs:
        content (str): Generated text.
        role (str): Message role (usually ``"assistant"``).
        finish_reason (str): Stop reason (``"stop"``, ``"tool_calls"``, ...).
        model_used (str): Actual model that served the request.
        tool_calls (list): One ``{"id", "name", "args"}`` dict per call (empty list when
            absent), whichever provider answered. ``args`` is a dict, or the model's text when
            it is not a JSON object. Sent back in an assistant message, the backends turn it
            into their own wire form.
        usage (dict): Tokens of every answer this run got (re-asks, a refused
            primary, retried empty answers included), summed: ``prompt_tokens``,
            ``completion_tokens``, ``total_tokens``, ``cached_tokens``,
            ``cache_write_tokens``, ``reasoning_tokens``, and ``requests``, how many.
        cost_usd (float): Their price (:func:`price`), each answer at its own
            resource's rates; None when no resource is priced.
        by_model (dict): The same two per model that answered, by resource name
            (``{"flash": {"usage": {...}, "cost_usd": ...}}``): a fallback's answers under
            its own name. A job's record sums it (``JobRun.by_model``).
        extras (dict): Bag of uncommon fields (``thinking_content``, ``refusal``, ``logprobs``,
            ``citations`` — a provider's native citations as spans of ``content``;
            Anthropic only for now, None elsewhere).

    Example::

        llm = LLMOp.of(
            resource="gpt-4o",
            prompt={"system": "You are {role}.", "user": "{query}"},
            role="helpful", query=PARENT["query"],
        )

        chat = LLMOp.of(resource="gpt-4o", messages=history["messages"])
    """

    show_keys_default = ("content",)

    __slots__ = [
        "resource",
        "batch_mode",
        "ratios",
        "_llms",
        "_batch_coordinator",
        "fallback",
        "_fallback_llms",
        "_rng",
        "_initialized",
        "_hub_revision",
        # Structured-output layer (merged from the deleted ParserOp in 1.0.0)
        "fields",
        "parser",
        "validators",
        "max_retries",
        "retry_hint",
        "_extract_fields",
        "_dynamic",
        "_bound",
    ]

    type: OpType = "llm"
    kind_default = "llm"

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Dict[str, Dict[str, Param]]:
        """The ports every LLMOp has: the sampling knobs in, the answer out.
        An instance adds its template variables, one output per ``fields=``
        entry, and ``resource`` when it is an input."""
        return {
            "in": {
                "prompt": Param(type=(str, dict), default=None),
                "messages": Param(type=list, default=None),
                "temperature": Param(type=float, default=0.0),
                "max_tokens": Param(type=int, default=None),
                "tools": Param(type=list, default=None),
                "tool_choice": Param(type=(str, dict), default=None),
                "response_format": Param(type=dict, default=None),
                "top_p": Param(type=float, default=None),
                "stop": Param(type=(str, list), default=None),
                "frequency_penalty": Param(type=float, default=None),
                "presence_penalty": Param(type=float, default=None),
                "seed": Param(type=int, default=None),
                "logprobs": Param(type=bool, default=None),
                "top_logprobs": Param(type=int, default=None),
                "n": Param(type=int, default=None),
                "user": Param(type=str, default=None),
            },
            "out": {
                "role": Param(type=str, default="assistant"),
                # What this frame adds: a token delta while streaming, ""
                # on the closing frame, the whole answer for a batch call.
                "content": Param(type=str, required=True),
                # The whole answer. Set on the closing frame of a stream and on
                # a batch call; None on a delta. See ``_stream_final``.
                "full_content": Param(type=str, default=None),
                # Streaming only: False on a token delta, True on the closing
                # frame. Batch calls are always final.
                "final": Param(type=bool, default=True),
                "finish_reason": Param(type=str, default=None),
                "model_used": Param(type=str, required=True),
                "tool_calls": Param(type=list, default=[]),
                "usage": Param(type=dict, default={}),
                "cost_usd": Param(type=float, default=None),
                # the same two per model that answered (`_Spend`): a re-ask, a fallback
                "by_model": Param(type=dict, default={}),
                "extras": Param(type=dict, default={}),
            },
        }

    def __init__(
        self,
        resource: Optional[Union[str, List[str]]] = None,
        ratios: Optional[List[float]] = None,
        fallback: Optional[List[str]] = None,
        batch_mode: bool = False,
        seed: Optional[int] = None,
        # ── Structured-output layer (merged from ask()/ParserOp in 1.0.0) ───
        fields: Optional[List[str]] = None,
        parser: Optional[str] = None,
        validators: Optional["Validators"] = None,
        max_retries: int = 0,
        retry_hint: bool = True,
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        **kwargs: Any,
    ):
        """Initialize LLMOp.

        Args:
            resource: Resource key(s) for LLM in ResourceHub.
                - Single string: "gpt-4"
                - List for load balancing: ["gpt-4", "claude-3"]
            ratios: Weight ratios for load balancing. Must sum to 1.0.
            fallback: Fallback resource keys tried in order on **hard** failures
                — refusals from the model, provider-side content filtering, or
                exhausted transport retries (the underlying SDK gave up). NOT
                triggered by parse/validator failures — those use ``max_retries``.
                With ``stream=True`` only until the first delta is yielded:
                after that a failure propagates, because a fallback restarts
                the answer and would contradict the deltas already sent.
            batch_mode: Use OpenAI Batch API (50% cheaper). ``fields`` /
                ``validators`` / ``max_retries`` apply to the batch answer as
                to a live one (a semantic retry is another batch submission).
                Takes one resource and no ``fallback``: a list of several
                resources (load balancing) or a fallback list raises
                ``ValueError``.
            seed: Optional seed for load balancing RNG.
            fields: Optional list of ``"path.to.value: type"`` extraction schemas
                (see ``operonx.providers.parsing.ExtractField``). When set, the
                LLM response is parsed inline; each field becomes a top-level
                output of this op, named after the path's last segment or an
                ``as`` alias (``"user.id as user_id: str"``). Two fields with
                one output name, or one named like an output of this op
                (``content``, ``error``, ...), raise ``ValueError``.
            parser: Parser format when ``fields`` is set: ``"xml"``, ``"json"``,
                or ``"yaml"``. Defaults to ``"xml"`` when ``fields`` is provided.
            validators: Optional validation applied after extraction.
                Either a per-field allow-list — ``{"field": [allowed, ...]}``,
                where an ``"@default"`` entry stands in for an unrecognised
                value (``"@@x"`` is the literal ``"@x"``; an absent ``?``
                field is not checked) — or a ``Callable[[dict], bool]`` over
                the whole parsed dict, for structural checks an allow-list
                cannot state. A callable that raises counts as a rejection,
                not a crash.
            max_retries: Max **semantic** retries when the parser or validators
                report an error. Default 0 (no retry — the first parse failure
                fails the op). Transport failures are
                handled separately by ``_call_with_retry``, driven by the
                resource's own ``max_retries``, and are NOT counted here.
            retry_hint: When True (default) and retrying, append the previous
                LLM response and a "that failed — <error>, try again" user turn
                so the model sees what went wrong.
            inputs: Input variable mappings.
            outputs: Output variable mappings.
            **kwargs: Additional keyword arguments for BaseOp.
        """
        if "on_failure" in kwargs:
            raise TypeError(_NO_ON_FAILURE)
        kwargs.setdefault("bound", "io")
        super().__init__(**kwargs)

        # ``resource=`` given as a graph input: chosen per call (_runtime_resource).
        resource, inputs, self._dynamic = take_resource(resource, inputs)
        self._bound = {}
        if self._dynamic and (ratios is not None or batch_mode):
            raise ValueError(
                "LLMOp: resource= as a graph input takes one key per call; ratios= and "
                "batch_mode= need their resources fixed when the graph is built"
            )
        self.batch_mode = batch_mode
        self.contain_generation = True
        self.fallback = fallback
        self._rng = random.Random(seed)

        # Structured-output config (merged from ParserOp).
        _check_validators(validators)
        if fields and not parser:
            parser = "xml"
        if parser and not fields:
            raise TypeError(
                "LLMOp(parser=...) requires fields=[...] — parser has no work "
                "to do without extraction schemas."
            )
        if validators and not fields:
            raise TypeError(
                "LLMOp(validators=...) requires fields=[...] — nothing to "
                "validate without extracted values."
            )
        if max_retries < 0:
            raise ValueError(f"max_retries must be >= 0, got {max_retries}")
        if batch_mode and fallback:
            # The batch coordinator is bound to the primary resource. A
            # fallback would have to be a live call at full price, or another
            # batch round on a resource nobody configured for batching —
            # neither is what the caller chose, and ignoring the list is how
            # this used to go wrong.
            raise ValueError(
                "LLMOp(batch_mode=True) does not take fallback=[...]: a batch "
                "request is answered by the primary resource's batch job, and "
                "falling back would turn it into a live, full-price call. Drop "
                "fallback=, or run the op live (batch_mode=False)."
            )
        if batch_mode and isinstance(resource, list) and len(resource) > 1:
            # A list is load balancing, but the batch path builds one
            # coordinator for resource[0] and sends every request there:
            # the rest of the list and ``ratios`` did nothing. Balancing
            # batch traffic would take a coordinator and batch job per
            # resource, and only some backends can batch at all (the
            # OpenAI one implements generate_batch; a mixed list would fail
            # one flush interval later). Refusing costs nothing that worked.
            raise ValueError(
                f"LLMOp(batch_mode=True) takes one resource, got {resource!r}: "
                f"a batch job belongs to one resource, so every request would go "
                f"to {resource[0]!r} and the rest of the list and ratios= would be "
                f"ignored. Pass resource={resource[0]!r}, or one batch op per resource."
            )
        self.fields = fields
        self.parser = parser
        self.validators = validators
        self.max_retries = max_retries
        self.retry_hint = retry_hint
        self._extract_fields = [ExtractField.from_string(s) for s in fields] if fields else None
        # Show keys: with extraction the parsed fields are the answer, not
        # the raw content — unless the caller declared their own.
        if kwargs.get("show_keys") is None and self._extract_fields:
            self.show_keys = tuple(f.output_key for f in self._extract_fields)

        # Validate resource + ratios
        if isinstance(resource, list):
            self.resource = resource
            self.ratios = ratios or [1.0 / len(resource)] * len(resource)
            if len(self.ratios) != len(self.resource):
                raise ValueError(
                    f"ratios length ({len(self.ratios)}) must match "
                    f"resource length ({len(self.resource)})"
                )
            if abs(sum(self.ratios) - 1.0) > 0.01:
                raise ValueError(f"ratios must sum to 1.0, got {sum(self.ratios)}")
        else:
            self.resource = resource
            self.ratios = [1.0] if resource else None

        # Fixed LLM knobs and outputs
        ports = self.static_ports()
        input_schema = ports["in"]
        if self._dynamic:
            input_schema["resource"] = RESOURCE_PARAM

        output_schema = ports["out"]
        # When fields=[...] is set, extend the output schema with one Param
        # per extracted field. Callers wire the individual fields through
        # refs the same way they used to wire ParserOp outputs. A reply that
        # does not parse fails the op (``ParserError`` / ``ValidatorError``).
        if self._extract_fields:
            # Each field is one output key. Two sharing a key, or one
            # shadowing the op's own outputs, would lose a value at merge
            # time with nothing reported — so it is refused here.
            # ``error`` is every op's own cell (OP_META_VARS): a field may not take it.
            collision = check_output_keys(self._extract_fields, reserved=(*output_schema, "error"))
            if collision is not None:
                raise ValueError(collision)
            for f in self._extract_fields:
                output_schema[f.output_key] = Param(default=None)

        # Checked on the *raw* mapping: _normalize_params wraps each value
        # in a Param, so a literal list is no longer a list by then.
        _check_prompt_inputs(inputs or {})
        # A prompt asked for by name (operonx.prompts): the run row says which,
        # and which version — the template itself is in the inputs either way.
        from operonx.prompts import prompt_refs

        refs = prompt_refs((inputs or {}).get("prompt"))
        if refs:
            self._record_attrs = {"prompts": refs}

        normalized_inputs = self._normalize_params(inputs)
        normalized_outputs = self._normalize_params(outputs)

        # Wildcard PARENT inference: pull template var names from a static prompt
        if "__FORWARD_WILDCARD__" in normalized_inputs:
            for var in self._infer_wildcard_vars(normalized_inputs["__FORWARD_WILDCARD__"]):
                if var not in input_schema:
                    input_schema[var] = Param(type=Any, required=False, default=None)

        # Non-reserved user inputs are template variables
        for key in normalized_inputs:
            if key not in RESERVED_KEYS and key != "__FORWARD_WILDCARD__":
                if key not in input_schema:
                    input_schema[key] = Param(type=Any, required=False, default=None)

        self.inputs = self._merge_params(input_schema, normalized_inputs)
        self.outputs = self._merge_params(output_schema, normalized_outputs)

        # Lazy-initialized from ResourceHub on first use
        self._llms: List["BaseLLM"] = []
        self._fallback_llms: List["BaseLLM"] = []
        self._batch_coordinator = None
        self._initialized = False
        self._hub_revision = (
            None  # the hub's revision when the models were taken from it; None: set by hand
        )

        # Core: stream → _stream_core, else → _generate_core
        core = "_stream_core" if self.stream else "_generate_core"
        self._set_core(per_call(self, core) if self._dynamic else getattr(self, core))

    # =========================================================================
    # Prompt formatting (absorbed from PromptOp)
    # =========================================================================

    def _resolve_wildcard_source(self, wildcard_source):
        """Resolve PARENT sentinel to actual parent op."""
        if hasattr(wildcard_source, "name") and wildcard_source.name == "__PARENT__":
            return self.parent
        return wildcard_source

    def _infer_wildcard_vars(self, wildcard_source) -> set:
        """Infer template variable names from a wildcard source op.

        Strategy:
          1. If source has a static prompt → parse ``{var}`` placeholders.
          2. Otherwise (Ref or missing) → use source's non-reserved input keys.
        """
        from operonx.core.states.ref import Ref

        source = self._resolve_wildcard_source(wildcard_source)
        if source is None or not hasattr(source, "inputs"):
            return set()

        if "prompt" in source.inputs:
            param = source.inputs["prompt"]
            value = param.value if hasattr(param, "value") else param
            if value is not None and not isinstance(value, Ref):
                return _extract_template_variables(value) - RESERVED_KEYS

        return set(source.inputs) - RESERVED_KEYS

    def _build_messages(self, prompt: Any, vars: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Turn a **template** (str / dict) into an OpenAI messages array.

        Every string leaf is ``str.format_map``-substituted with ``vars``.
        Raises ``PromptError`` on a missing variable.
        """
        if isinstance(prompt, list):
            raise PromptError(
                message=(
                    "prompt= no longer accepts a list. A list of messages is a "
                    "conversation, and formatting one is destructive: any brace "
                    "in any message becomes a template variable that does not "
                    "exist. Pass it as messages= instead, which is never "
                    "formatted. If you meant a multi-message *template*, build "
                    "the list in an upstream @op and pass the result as "
                    "messages=; prompt={'system': ..., 'user': ...} covers the "
                    "two-message case."
                ),
                prompt=prompt,
                original_error=TypeError("prompt=list is not supported; use messages="),
            )

        from operonx.prompts import CompositePrompt, PromptText

        if isinstance(prompt, CompositePrompt):
            # a prompt object made of links: rendered here, from the op's values
            if prompt.kind == "chat":
                return _render_composite(prompt, vars).messages
            return [{"role": "user", "content": str(_render_composite(prompt, vars))}]

        if isinstance(prompt, PromptText):
            # a text object: its {{x}} filled, every other brace as written
            return [{"role": "user", "content": _fill_text(prompt, vars)}]

        if isinstance(prompt, str):
            content = _format_value(prompt, vars, prompt)
            return [{"role": "user", "content": content}]

        if isinstance(prompt, dict):
            messages = []
            if "system" in prompt:
                messages.append(
                    {
                        "role": "system",
                        "content": _format_part(prompt["system"], vars, prompt, "system"),
                    }
                )
            if "user" in prompt:
                messages.append(
                    {"role": "user", "content": _format_part(prompt["user"], vars, prompt, "user")}
                )
            if messages:
                return messages
            raise PromptError(
                message="Prompt dict must contain 'system' and/or 'user' keys",
                prompt=prompt,
                original_error=ValueError(f"Got keys: {list(prompt)}"),
            )

        if isinstance(prompt, list):
            return [_format_value(msg, vars, prompt) for msg in prompt]

        raise PromptError(
            message="Invalid prompt type",
            prompt=prompt,
            original_error=TypeError(
                f"Expected str, dict or a prompt object, got {type(prompt).__name__}"
            ),
        )

    def _extract_prompt_and_vars(self, kwargs: Dict[str, Any]) -> tuple:
        """Split kwargs into (prompt, messages, template_vars, llm_knobs)."""
        prompt = kwargs.pop("prompt", None)
        messages = kwargs.pop("messages", None)
        llm_knobs = {}
        for key in _LLM_PARAM_KEYS:
            if key in ("prompt", "messages"):
                continue
            if key in kwargs:
                val = kwargs.pop(key)
                if val is not None:
                    llm_knobs[key] = val
        # Anything left over is a template variable
        return prompt, messages, kwargs, llm_knobs

    # =========================================================================
    # Lazy init
    # =========================================================================

    def warmup(self) -> None:
        """Eagerly initialize LLM backends on engine startup."""
        if self._dynamic:  # the key arrives with each call
            return
        self._ensure_initialized()

    def _ensure_initialized(self):
        """Lazy-init LLM backends from ResourceHub on first use, and again after the hub changed."""
        if self._initialized and self._hub_revision in (None, ResourceHub.revision):
            return
        revision = ResourceHub.revision
        hub = resolve_hub()

        if isinstance(self.resource, list):
            self._llms = [hub.get(f"llm:{key}") for key in self.resource]
        else:
            llm = hub.get(f"llm:{self.resource}")
            self._llms = [llm] if llm else []

        if self.fallback:
            self._fallback_llms = [hub.get(f"llm:{key}") for key in self.fallback]

        if self.batch_mode and self._llms:
            from operonx.providers.llms.batch_coordinator import BatchCoordinator

            config = self._llms[0].config
            batch_kwargs = {}
            if hasattr(config, "batch_size"):
                batch_kwargs["max_batch_size"] = config.batch_size
            if hasattr(config, "batch_flush_interval"):
                batch_kwargs["flush_interval"] = config.batch_flush_interval
            if hasattr(config, "batch_poll_interval"):
                batch_kwargs["poll_interval"] = config.batch_poll_interval
            if hasattr(config, "batch_timeout"):
                batch_kwargs["timeout"] = config.batch_timeout

            self._batch_coordinator = BatchCoordinator.get_coordinator(
                resource=self.resource if isinstance(self.resource, str) else self.resource[0],
                llm=self._llms[0],
                **batch_kwargs,
            )

        self._initialized = True
        self._hub_revision = revision

    # =========================================================================
    # LLM selection
    # =========================================================================

    def _select_llm(self) -> "BaseLLM":
        """Select an LLM: single model returns it, multi uses weighted random."""
        self._ensure_initialized()
        if len(self._llms) == 1:
            return self._llms[0]
        return self._rng.choices(self._llms, weights=self.ratios, k=1)[0]

    def _get_resource_key(self, llm: "BaseLLM") -> str:
        """Get the resource key string for a selected LLM."""
        if isinstance(self.resource, list):
            return self.resource[self._llms.index(llm)]
        return self.resource

    def _model_of(self, llm: "BaseLLM") -> str:
        """The name *llm*'s answers are counted under (:func:`model_name`): the key it was
        declared by, among the resources and the fallbacks."""
        declared = getattr(self, "resource", None)
        keys = declared if isinstance(declared, list) else [declared]
        pairs = list(zip(keys, getattr(self, "_llms", None) or []))
        pairs += list(
            zip(getattr(self, "fallback", None) or [], getattr(self, "_fallback_llms", None) or [])
        )
        for key, one in pairs:
            if one is llm:
                return model_name(key)
        return type(llm).__name__

    def _llm_for_resource(self, resource: str) -> Optional["BaseLLM"]:
        """Inverse of `_get_resource_key` — the LLM a key resolved to.

        Searches fallbacks too, because a call that fell back reports the
        fallback's key and must be priced at the fallback's rates.

        `getattr` throughout rather than plain attribute access: these are
        `__slots__`, and an unset slot raises. A half-built op is a normal
        thing to meet in a unit test, and it must not be able to reach out
        of a cost lookup and fail the call it was only annotating.
        """
        declared = getattr(self, "resource", None)
        keys = declared if isinstance(declared, list) else [declared]
        for key, llm in zip(keys, getattr(self, "_llms", None) or []):
            if key == resource:
                return llm
        fallback_keys = getattr(self, "fallback", None) or []
        for key, llm in zip(fallback_keys, getattr(self, "_fallback_llms", None) or []):
            if key == resource:
                return llm
        return None

    def _cost_usd(self, resource: str, usage: Dict[str, int]) -> Optional[float]:
        """USD for one call, or None when the resource carries no prices.

        `None`, never `0.0`. An unpriced resource has an *unknown* cost, and
        a zero would sum into a batch total as though the call were free —
        the difference between "we did not measure" and "it cost nothing".

        The formula, cached and cache-write tokens included, is :func:`price`.
        """
        try:
            return price(self._llm_for_resource(resource), usage)
        except Exception:  # pragma: no cover - annotation must never fail a call
            LOGGER.debug("cost computation failed for %s", resource, exc_info=True)
            return None

    # =========================================================================
    # Core: generate (non-streaming)
    # =========================================================================

    async def _generate_core(self, **kwargs):
        """Format prompt → LLM → optional parse+semantic-retry → optional fallback.

        Two shapes:
          * ``fields=None`` (default): raw content mode — call once, on refusal
            or SDK-side hard error try the ``fallback`` list, else propagate.
          * ``fields=[...]`` set: structured mode — call LLM, parse+validate
            inline via ``operonx.providers.parsing.parse_and_extract``. On
            parse/validator failure, retry ``max_retries`` more times on the
            SAME resource with the previous response + error injected into
            the messages (Instructor-style error-guided retry). Semantic
            failures NEVER trigger fallback — a different resource is
            unlikely to fix a parser-shape bug.

        Transport errors (429 / 5xx / timeout) are the SDK's responsibility;
        anything that surfaces here has already exhausted the SDK's own
        retries, so it counts as a hard failure and routes to ``fallback``.

        ``batch_mode`` changes only how one call is made (see
        :meth:`_call_once`); the structured layer sits on top either way.

        Every answer this run gets back is counted (:func:`_count`): a
        re-ask, a refused primary, an empty answer retried, each at the price
        of the resource that gave it. ``usage`` is their sum with
        ``requests`` (how many), ``cost_usd`` its price. A run that fails
        after spending carries ``{usage, cost_usd}`` on its error
        (``op_outputs``), which the trace keeps as the failed row's outputs.
        """
        llm_params = self._build_llm_params(kwargs)

        spend = _Spend(self._model_of)
        token = _SPEND.set(spend)
        try:
            if self._extract_fields is None:
                result = await self._call_once(llm_params)
            else:
                result = await self._structured_generate(llm_params)
        except Exception as exc:
            if spend.requests:
                try:
                    exc.op_outputs = spend.outputs()
                except Exception:  # pragma: no cover - an error that takes no attribute
                    pass
            raise
        finally:
            _SPEND.reset(token)
        if spend.requests:
            result = {**result, **spend.outputs()}
        return result

    async def _call_once(self, llm_params: Dict[str, Any]):
        """One model answer: a batch submission, or a live call with fallback.

        The batch path used to return from ``_generate_core`` before the
        ``fields=`` check, so parsing, validators and semantic retries were
        skipped and every declared field resolved to ``None`` next to an
        ``error`` of ``None`` — a clean parse of an answer nobody parsed.
        Routing both paths through here keeps the structured layer out of
        the transport question. A semantic retry in batch mode is one more
        batch submission.
        """
        if self.batch_mode:
            self._ensure_initialized()
            if not self._batch_coordinator:
                raise RuntimeError("Batch coordinator not initialized")
            completion = await self._batch_coordinator.submit(**llm_params)
            _count(completion, self._llms[0])
            # The key, not ``self.resource``: a one-element list reported the
            # list itself as ``model_used`` and could not be priced.
            return self._extract_completion(completion, self._get_resource_key(self._llms[0]))
        return await self._llm_call_with_fallback(llm_params)

    async def _llm_call_with_fallback(self, llm_params: Dict[str, Any]):
        """One LLM call. Refusal or hard exception → try fallback resources."""
        selected = self._select_llm()
        resource = self._get_resource_key(selected)

        try:
            completion = await self._call_with_retry(
                selected.generate,
                llm=selected,
                **self._merge_generation_extras(selected, llm_params),
            )
            result = self._extract_completion(completion, resource)
        except Exception as e:
            if not self._fallback_llms:
                raise
            LOGGER.error(f"Primary {resource} failed: {e}")
            return await self._fallback_generate(llm_params, last_error=e)

        if self._is_refusal(result):
            reason = result.get("finish_reason")
            refusal_text = (result.get("extras") or {}).get("refusal")
            if not self._fallback_llms:
                raise LLMRefusalError(
                    message=f"{resource} refused the request",
                    reason=reason,
                    refusal_text=refusal_text,
                    resource=resource,
                )
            LOGGER.warning(
                f"Primary {resource} refused (finish_reason={reason!r}); trying fallback"
            )
            return await self._fallback_generate(llm_params, last_refusal_reason=reason)

        return result

    async def _fallback_generate(
        self,
        llm_params,
        *,
        last_error: Optional[BaseException] = None,
        last_refusal_reason: Optional[str] = None,
    ):
        """Try fallback LLMs in order. Skips refusers + hard-failers; raises
        when the list is exhausted.

        *last_error* is the primary's error when it raised, else it refused.
        Exhausted: ``LLMRefusalError`` when every model refused, else an
        error raised ``from`` the last model's error, so its type (a
        timeout, a 429) is what the op's ``failed`` reads.
        """
        for idx, fallback_llm in enumerate(self._fallback_llms):
            fallback_key = self.fallback[idx]
            try:
                LOGGER.info(f"Trying fallback {fallback_key}...")
                completion = await self._call_with_retry(
                    fallback_llm.generate,
                    llm=fallback_llm,
                    **self._merge_generation_extras(fallback_llm, llm_params),
                )
                result = self._extract_completion(completion, fallback_key)
                if self._is_refusal(result):
                    last_refusal_reason = result.get("finish_reason")
                    LOGGER.warning(
                        f"Fallback {fallback_key} refused "
                        f"(finish_reason={last_refusal_reason!r}); trying next"
                    )
                    continue
                LOGGER.info(f"Fallback to {fallback_key} succeeded")
                return result
            except Exception as fallback_error:
                LOGGER.error(f"Fallback {fallback_key} failed: {fallback_error}")
                last_error = fallback_error
        message = (
            f"All fallback models failed or refused (last_refusal_reason={last_refusal_reason!r})"
        )
        if last_error is None:
            raise LLMRefusalError(message=message, reason=last_refusal_reason)
        raise RuntimeError(message) from last_error

    # =========================================================================
    # Transport retry + per-resource generation knobs
    # =========================================================================

    @staticmethod
    def _merge_generation_extras(llm, llm_params: Dict[str, Any]) -> Dict[str, Any]:
        """Fold a resource's ``generation_extras`` into one call's params.

        Per-attempt rather than global: each fallback resource may need
        different vendor knobs (one Gemini variant wants
        ``reasoning_effort``, an Anthropic one wants ``thinking``), and
        the primary's must not leak onto the fallback.

        ``setdefault`` gives the call site precedence — an argument passed
        to ``LLMOp.of(...)`` beats the resource default. A ``None`` value
        survives into the params dict and is then dropped by
        ``_prepare_params``, which is how a resource strips a key it must
        not send at all (Claude 4.6 rejects temperature+top_p together).
        """
        extras = getattr(getattr(llm, "config", None), "generation_extras", None)
        # isinstance rather than truthiness: the object behind `config` is
        # whatever the resource handed over (a typed model, a plain mapping,
        # a test double), and an attribute that answers anything at all
        # would otherwise reach `.items()` and fail there instead of here.
        if not isinstance(extras, dict) or not extras:
            return llm_params
        per_call = dict(llm_params)
        for key, value in extras.items():
            per_call.setdefault(key, value)
        return per_call

    async def _call_with_retry(self, coro_fn, *, llm=None, **kwargs):
        """Call ``coro_fn(**kwargs)`` under the resource's call retry.

        This is the **call** retry, the resource's ``retry:`` (or its old
        ``max_retries`` / ``retry_*`` keys), run by ``operonx.retry_call``
        like every other resource's. It is a different thing from
        :attr:`max_retries` on the op, which re-asks the model when a parser
        or validator rejects a well-formed answer. Off unless the resource
        sets it.

        Retried: an error ``operonx.TRANSIENT`` calls worth another try (a
        rate limit, with its ``Retry-After``; a timeout or lost connection;
        a 5xx; the project's own ``[retry] transient``), and, when
        ``retry_on_empty`` is set, an HTTP 200 whose content is empty, which
        Anthropic answers under transient overload. A 4xx propagates at once.

        Args:
            coro_fn: async callable to invoke.
            llm: the LLM whose ``config`` supplies the retry. Pass the
                specific client when walking a fallback chain so each
                resource retries on its own terms.

        Returns:
            The last result. Exhausting the retries on *empty content*
            returns that empty result rather than raising - the caller
            (fallback chain, validator) decides what it means.
        """
        import openai  # noqa: F401 — imported, so TRANSIENT knows its connection errors

        cfg = getattr(llm, "config", None)
        retry = resource_retry(cfg, attempts=1, initial=5.0, max_interval=60.0)
        retry_on_empty = getattr(cfg, "retry_on_empty", True)
        if not isinstance(retry_on_empty, bool):
            retry_on_empty = True
        return await retry_call(
            lambda: self._send(coro_fn, llm, kwargs),
            retry,
            again=_is_empty_completion if retry_on_empty else None,
            label=self.name,
        )

    @staticmethod
    async def _send(coro_fn, llm, kwargs: Dict[str, Any]):
        """One request with the token provider's current token.

        The op keeps its LLM instances for its whole life, and a renewed
        ``auth:`` token reached a kept instance only through
        a later ``hub.get()`` that never came — an hour in, every request went
        out with an expired token. A 401 gets one more try with a token
        fetched now (operonx retries 429 / 5xx only); a literal key, or a
        second 401, propagates.

        Every answer that comes back is counted into the block run's tally
        (:func:`_count`), at *llm*'s price, whatever the caller does with it.
        """
        if llm is not None:
            refresh_token(llm)
        try:
            answer = await coro_fn(**kwargs)
        except Exception as e:
            if _http_status(e) != 401 or llm is None or not invalidate_token(llm):
                raise
            LOGGER.warning(
                "401 from %s; retrying once with a token fetched now", type(llm).__name__
            )
            answer = await coro_fn(**kwargs)
        _count(answer, llm)
        return answer

    def _is_refusal(self, result: Dict[str, Any]) -> bool:
        """Return True when the response looks like a provider-signalled refusal.

        Detected via ``finish_reason in {"content_filter", "safety"}`` or a
        non-empty ``extras.refusal`` field. Does NOT heuristically scan
        ``content`` for phrases like "I can't help with that" — those
        false-positive too often.
        """
        if result.get("finish_reason") in ("content_filter", "safety"):
            return True
        extras = result.get("extras") or {}
        if extras.get("refusal"):
            return True
        return False

    async def _structured_generate(self, llm_params: Dict[str, Any]):
        """LLM call → parse+validate → error-guided semantic retry on failure.

        Retries do NOT trigger fallback — parse/validator errors are semantic.
        Uses the SAME LLM selection each attempt. When the last attempt still
        does not parse, the op fails like any other: ``ValidatorError`` when
        the validators rejected it, else ``ParserError`` (both ``invalid``).
        A handler wired with ``op.on_error(handler)`` takes it; with none,
        the run's ``errors=`` setting does.
        """
        messages_base = list(llm_params.get("messages", []))
        last_error: Optional[str] = None
        last_content: Optional[str] = None
        last_result: Dict[str, Any] = {}

        for attempt in range(self.max_retries + 1):
            if attempt > 0 and self.retry_hint and last_content is not None:
                messages = messages_base + [
                    {"role": "assistant", "content": last_content},
                    {
                        "role": "user",
                        "content": (
                            f"Your previous response failed: {last_error}. "
                            f"Please try again, following the required format exactly."
                        ),
                    },
                ]
            else:
                messages = messages_base

            attempt_params = dict(llm_params, messages=messages)
            last_result = await self._call_once(attempt_params)

            parsed = parse_and_extract(
                text=last_result.get("content", ""),
                parser=self.parser,
                fields=self._extract_fields,
                validators=self.validators,
            )

            last_error = parsed.pop("error", None)
            if last_error is None:
                return {**last_result, **parsed}

            last_content = last_result.get("content")
            LOGGER.warning(
                "LLMOp semantic failure on attempt %d/%d: %s",
                attempt + 1,
                self.max_retries + 1,
                last_error,
            )

        if last_error.startswith("Validation failed"):  # apply_validators' text
            raise ValidatorError(message=last_error, field="", value=None, allowed=[])
        raise ParserError(
            message=last_error, input_text=last_content or "", format_type=self.parser
        )

    # =========================================================================
    # Core: stream
    # =========================================================================

    async def _stream_core(self, **kwargs):
        """Format prompt → select LLM → stream → fallback on error.

        The fallback is taken only while nothing has been yielded. Once a
        delta is out, the consumer has acted on it — rendered it, or (a
        voice app) spoken it — and a fallback starts its answer from the
        beginning, so the joined deltas would read
        ``primary_partial + fallback_full`` while the final frame read
        ``fallback_full``. After the first delta a failure propagates
        instead, which keeps "join the deltas" and "read the final frame"
        the same answer. Tool-call and reasoning chunks are accumulated,
        not yielded, so they do not count.
        """
        llm_params = self._build_llm_params(kwargs)
        selected = self._select_llm()
        resource = self._get_resource_key(selected)
        acc = self._new_stream_acc()
        emitted = False

        try:
            refresh_token(selected)
            async for chunk in selected.stream(**llm_params):
                yield_dict = self._process_chunk(chunk, acc)
                if yield_dict:
                    emitted = True
                    yield yield_dict
        except Exception as e:
            if not self._fallback_llms:
                raise
            if emitted:
                LOGGER.error(
                    "Streaming from %s failed after deltas were emitted (%d chars); "
                    "not falling back — a replay would contradict them: %s",
                    resource,
                    len(acc["response"]),
                    e,
                )
                raise
            LOGGER.error(f"Streaming from {resource} failed: {e}")
            async for result in self._fallback_stream(llm_params, e):
                yield result
            return

        yield self._stream_final(acc, resource)

    async def _fallback_stream(self, llm_params, last_error: Optional[BaseException] = None):
        """Try fallback LLMs for streaming. Yields chunks, final yield has metadata.

        Same rule as the primary (see :meth:`_stream_core`): a fallback that
        fails after yielding a delta ends the stream with its error rather
        than handing over to the next one.
        """
        for idx, fallback_llm in enumerate(self._fallback_llms):
            fallback_key = self.fallback[idx]
            LOGGER.info(f"Trying streaming fallback {fallback_key}...")
            emitted = False
            try:
                acc = self._new_stream_acc()
                refresh_token(fallback_llm)
                async for chunk in fallback_llm.stream(**llm_params):
                    yield_dict = self._process_chunk(chunk, acc)
                    if yield_dict:
                        emitted = True
                        yield yield_dict
                LOGGER.info(f"Streaming fallback to {fallback_key} succeeded")
                yield self._stream_final(acc, fallback_key)
                return
            except Exception as fallback_error:
                if emitted:
                    raise
                LOGGER.error(f"Streaming fallback {fallback_key} failed: {fallback_error}")
                last_error = fallback_error
        raise RuntimeError("All streaming fallback models failed") from last_error

    def _stream_final(self, acc, resource):
        """Build the final metadata yield for a stream.

        ``content`` is every frame's delta, and this frame adds none: it is
        ``""``. The whole accumulated answer is ``full_content``. Up to
        1.14 this frame repeated the answer under ``content``, so a
        consumer that forwarded each frame's ``content`` sent it twice
        unless it filtered on ``final``. Joining every frame's ``content``
        now gives the answer once, and ``full_content`` reads it whole.
        """
        usage = self._normalize_usage(acc["usage_raw"])
        spend = _Spend()  # the stream's one answer, counted as a batch call's
        spend.add(usage, self._cost_usd(resource, usage), model_name(resource))
        return {
            "role": "assistant",
            "final": True,
            "content": "",
            "full_content": acc["response"],
            "finish_reason": acc["finish_reason"],
            "model_used": resource,
            "tool_calls": [normalize_tool_call(tc) for tc in acc["tool_calls"]],
            **spend.outputs(),
            "extras": self._build_extras(
                thinking_content=acc["thinking_content"] or None,
                refusal=acc["refusal"],
                logprobs={"content": acc["logprobs"]} if acc["logprobs"] else None,
                citations=acc["citations"],
            ),
        }

    # =========================================================================
    # Helpers
    # =========================================================================

    def _build_llm_params(self, _inputs: Dict[str, Any]) -> Dict[str, Any]:
        """Format prompt into messages and return LLM-ready params dict."""
        inputs_copy = dict(_inputs)
        _note_rendered_prompts(inputs_copy)
        prompt, messages, template_vars, llm_knobs = self._extract_prompt_and_vars(inputs_copy)
        built = self._resolve_messages(prompt, messages, template_vars)
        return {"messages": built, **llm_knobs}

    def _resolve_messages(
        self,
        prompt: Any,
        messages: Any,
        template_vars: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """Pick the one input that was given and turn it into messages.

        Exactly one of ``prompt`` / ``messages`` — neither is a missing
        argument, both is a contradiction, and either way answering with
        one of them silently would be a guess.
        """
        if prompt is not None and messages is not None:
            raise PromptError(
                message=(
                    "prompt= and messages= are mutually exclusive. prompt= is a "
                    "template and is formatted; messages= is a conversation and "
                    "is not. Pass one."
                ),
                prompt=prompt,
                original_error=ValueError("both prompt= and messages= were given"),
            )
        if messages is not None:
            if not isinstance(messages, list):
                raise PromptError(
                    message=f"messages= must be a list, got {type(messages).__name__}",
                    prompt=messages,
                    original_error=TypeError(type(messages).__name__),
                )
            if template_vars:
                # Ignoring them would be the silent-plausible-answer shape:
                # the caller expected substitution and gets none, with the
                # wrong text reaching the model.
                raise PromptError(
                    message=(
                        f"messages= is never formatted, so the template "
                        f"variable(s) {sorted(template_vars)} could only be "
                        f"ignored. Format them upstream, or use prompt=."
                    ),
                    prompt=messages,
                    missing_vars=sorted(template_vars),
                    original_error=ValueError(f"unused: {sorted(template_vars)}"),
                )
            return list(messages)
        if prompt is None:
            raise PromptError(
                message="one of prompt= or messages= is required",
                prompt=None,
                original_error=ValueError("LLMOp received neither prompt= nor messages="),
            )
        return self._build_messages(prompt, template_vars)

    def _extract_completion(self, completion: Any, resource: str) -> Dict[str, Any]:
        """Extract structured output dict from a ChatCompletion response."""
        message = completion.choices[0].message
        choice = completion.choices[0]

        thinking_content = ""
        if hasattr(message, "reasoning_content"):
            thinking_content = message.reasoning_content or ""

        usage_raw = _usage_dump(completion)

        tool_calls = [normalize_tool_call(tc) for tc in message.tool_calls or ()]

        refusal = getattr(message, "refusal", None)

        logprobs_data = None
        if hasattr(choice, "logprobs") and choice.logprobs:
            logprobs_data = (
                choice.logprobs.model_dump()
                if hasattr(choice.logprobs, "model_dump")
                else choice.logprobs
            )

        usage = self._normalize_usage(usage_raw)
        content = _content_to_text(message.content)
        return {
            "role": "assistant",
            # One frame is the whole answer: its delta and its full text.
            "content": content,
            "full_content": content,
            "finish_reason": choice.finish_reason,
            "model_used": resource or completion.model,
            "tool_calls": tool_calls,
            "usage": usage,
            "cost_usd": self._cost_usd(resource, usage),
            "extras": self._build_extras(
                thinking_content=thinking_content or None,
                refusal=refusal,
                logprobs=logprobs_data,
                citations=getattr(message, "citations", None),
            ),
        }

    # =========================================================================
    # Trace-time media normalization (BaseOp hook)
    # =========================================================================

    def normalize_trace_io(self, inputs: Dict[str, Any], outputs: Dict[str, Any]) -> tuple:
        """Record the request this call sent, as ``messages``, beside its variables.

        A template (``prompt=``) is rendered with the recorded variables by
        the op's own rule, so the trace shows the conversation the model
        received rather than a template a reader has to fill in. A
        conversation passed as ``messages=`` is already that, and is kept
        as is. Multimodal blocks (``image_url``, ``input_audio``) are
        wrapped as ``Media`` for the consumers to offload. Real op state is
        untouched.

        *inputs* is the trace's filtered copy, so ``exclude=``/``include=``
        hold: ``messages`` itself can be hidden, and a template whose
        variable is hidden is not rendered — the rendering would put the
        hidden value back. A template that does not render failed the op
        with the same ``PromptError``; that failure is the record.
        """
        if not should_emit_for_channel(self, "messages", "trace"):
            return inputs, outputs
        prompt = inputs.get("prompt")
        raw_messages = inputs.get("messages")
        if raw_messages is not None:
            messages = list(raw_messages)
        elif prompt is not None:
            vars = {k: v for k, v in inputs.items() if k not in RESERVED_KEYS}
            try:
                messages = self._build_messages(prompt, vars)
            except PromptError:
                return inputs, outputs
        else:
            return inputs, outputs
        return {**inputs, "messages": self._wrap_openai_media_blocks(messages)}, outputs

    @staticmethod
    def _wrap_openai_media_blocks(messages: Any) -> Any:
        """Walk messages and convert multimodal blocks to ``Media`` wrappers."""
        if not isinstance(messages, list):
            return messages

        changed = False
        new_msgs = []
        for msg in messages:
            if not isinstance(msg, dict):
                new_msgs.append(msg)
                continue
            content = msg.get("content")
            if not isinstance(content, list):
                new_msgs.append(msg)
                continue

            new_content = []
            msg_changed = False
            for block in content:
                wrapped = LLMOp._wrap_media_block(block)
                if wrapped is not block:
                    msg_changed = True
                new_content.append(wrapped)
            if msg_changed:
                new_msgs.append({**msg, "content": new_content})
                changed = True
            else:
                new_msgs.append(msg)
        return new_msgs if changed else messages

    @staticmethod
    def _wrap_media_block(block: Any) -> Any:
        """Return a Media-wrapped copy of a multimodal block, or the original."""
        if not isinstance(block, dict):
            return block
        btype = block.get("type")

        if btype == "image_url":
            url = (block.get("image_url") or {}).get("url")
            if isinstance(url, str) and url.startswith("data:"):
                mime = _mime_from_data_url(url) or "image/*"
                return {
                    **block,
                    "image_url": {
                        **block["image_url"],
                        "url": Media(data=url, mime_type=mime),
                    },
                }

        if btype == "file":  # a PDF, OpenAI's file_data
            file = block.get("file") or {}
            data = file.get("file_data")
            if isinstance(data, str) and data.startswith("data:"):
                mime = _mime_from_data_url(data) or "application/octet-stream"
                return {**block, "file": {**file, "file_data": Media(data=data, mime_type=mime)}}

        if btype == "input_audio":
            audio = block.get("input_audio") or {}
            data = audio.get("data")
            fmt = audio.get("format") or "wav"
            if isinstance(data, str):
                return {
                    **block,
                    "input_audio": {
                        **audio,
                        "data": Media(data=data, mime_type=f"audio/{fmt}"),
                    },
                }
        return block

    @staticmethod
    def _normalize_usage(raw: Dict[str, Any]) -> Dict[str, int]:
        """Flatten a Pydantic CompletionUsage dump into named cost metrics.

        Reads both shapes the gateways give. ``cached_tokens`` from
        ``prompt_tokens_details.cached_tokens``, else the flat
        ``cache_read_input_tokens``; ``cache_write_tokens`` from the flat
        ``cache_write_tokens`` (the library's Anthropic client), else
        ``cache_creation_input_tokens``; ``reasoning_tokens`` from
        ``completion_tokens_details``, else flat.
        """
        if not isinstance(raw, dict) or not raw:
            return {k: 0 for k in USAGE_KEYS}
        prompt_details = raw.get("prompt_tokens_details")
        prompt_details = prompt_details if isinstance(prompt_details, dict) else {}
        completion_details = raw.get("completion_tokens_details")
        completion_details = completion_details if isinstance(completion_details, dict) else {}

        def first(*values: Any) -> int:
            for value in values:
                if _tokens(value):
                    return _tokens(value)
            return 0

        return {
            "prompt_tokens": _tokens(raw.get("prompt_tokens")),
            "completion_tokens": _tokens(raw.get("completion_tokens")),
            "total_tokens": _tokens(raw.get("total_tokens")),
            "cached_tokens": first(
                prompt_details.get("cached_tokens"), raw.get("cache_read_input_tokens")
            ),
            "cache_write_tokens": first(
                raw.get("cache_write_tokens"), raw.get("cache_creation_input_tokens")
            ),
            "reasoning_tokens": first(
                completion_details.get("reasoning_tokens"), raw.get("reasoning_tokens")
            ),
        }

    @staticmethod
    def _build_extras(
        *,
        thinking_content: Optional[str],
        refusal: Optional[str],
        logprobs: Any,
        citations: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Build the extras bag — always four keys, null when absent."""
        return {
            "thinking_content": thinking_content,
            "refusal": refusal,
            "logprobs": logprobs,
            "citations": citations,
        }

    @staticmethod
    def _process_chunk(chunk, acc: dict) -> Optional[dict]:
        """Process a single stream chunk, updating accumulator state."""
        if chunk.usage:
            acc["usage_raw"] = chunk.usage.model_dump()

        if not chunk.choices:
            return None

        choice = chunk.choices[0]

        if hasattr(choice.delta, "reasoning_content") and choice.delta.reasoning_content:
            acc["thinking_content"] += choice.delta.reasoning_content

        if choice.delta.content:
            acc["response"] += choice.delta.content
            # ``final=False`` marks this as a delta. The closing frame adds
            # no text of its own (``content == ""``) and carries the whole
            # answer as ``full_content``; see ``_stream_final``.
            yield_dict = {"content": choice.delta.content, "role": "assistant", "final": False}
        else:
            yield_dict = None

        if choice.finish_reason:
            acc["finish_reason"] = choice.finish_reason

        if choice.delta.tool_calls:
            LLMOp._merge_tool_call_deltas(choice.delta.tool_calls, acc)

        if hasattr(choice.delta, "refusal") and choice.delta.refusal:
            acc["refusal"] = (acc["refusal"] or "") + choice.delta.refusal

        # Each chunk carries the logprobs of its own tokens; the answer's
        # are all of them, in order — the shape a non-streamed answer has.
        tokens = getattr(getattr(choice, "logprobs", None), "content", None)
        if tokens:
            acc["logprobs"].extend(
                t.model_dump() if hasattr(t, "model_dump") else t for t in tokens
            )

        # Anthropic sends the whole list once, on the last chunk.
        if getattr(choice.delta, "citations", None):
            acc["citations"] = choice.delta.citations

        return yield_dict

    @staticmethod
    def _merge_tool_call_deltas(deltas, acc: dict) -> None:
        """Assemble streamed tool-call deltas into whole tool calls.

        A provider streams one tool call across many chunks, each carrying
        the ``index`` it belongs to and a fragment of ``arguments``::

            {index: 0, id: "call_abc", function: {name: "get_weather"}}
            {index: 0, function: {arguments: '{"city": '}}
            {index: 0, function: {arguments: '"Hanoi"}'}}

        Appending these verbatim yields one broken call per chunk — each
        with a fragment of JSON that parses as nothing. Merging on
        ``index`` is what turns them back into a call. ``id`` and ``name``
        arrive once, usually on the first fragment, so the first non-empty
        value wins rather than the last.

        Non-streaming responses were always correct, which is why this
        survived: streaming and tool calling each worked alone, and only
        the combination — the one an agent needs — was broken.
        """
        by_index = acc.setdefault("_tool_call_index", {})
        for delta in deltas:
            data = delta.model_dump()
            index = data.get("index")
            if index is None:
                # No index to merge on: keep it whole rather than guess.
                acc["tool_calls"].append(data)
                continue

            if index not in by_index:
                entry = {
                    "id": data.get("id"),
                    "type": data.get("type") or "function",
                    "function": {"name": None, "arguments": ""},
                }
                by_index[index] = entry
                acc["tool_calls"].append(entry)

            entry = by_index[index]
            if data.get("id") and not entry.get("id"):
                entry["id"] = data["id"]
            if data.get("type"):
                entry["type"] = data["type"]

            fn = data.get("function") or {}
            if fn.get("name") and not entry["function"]["name"]:
                entry["function"]["name"] = fn["name"]
            if fn.get("arguments"):
                entry["function"]["arguments"] += fn["arguments"]

    @staticmethod
    def _new_stream_acc() -> dict:
        """Create a fresh accumulator for streaming state."""
        return {
            "response": "",
            "thinking_content": "",
            "finish_reason": "stop",
            "usage_raw": {},
            "tool_calls": [],
            # index → the entry in `tool_calls` being assembled for it.
            # Declared here so the accumulator's shape is visible; only
            # `tool_calls` is read into the op's outputs (see line ~640),
            # so this scratch key never reaches a caller.
            "_tool_call_index": {},
            "refusal": None,
            "citations": None,
            # Token logprobs, when the request asked for them.
            "logprobs": [],
        }

    # =========================================================================
    # Shorthand factory
    # =========================================================================

    @shorthand
    def of(
        cls,
        resource=None,
        *,
        ratios=None,
        fallback=None,
        batch_mode=False,
        seed=None,
        prompt=None,
        messages=None,
        # Structured-output layer (merged from ask()/ParserOp in 1.0.0).
        fields=None,
        parser=None,
        validators: Optional["Validators"] = None,
        max_retries=0,
        retry_hint=True,
        **kwargs,
    ) -> "LLMOp":
        """Create an LLMOp with flat kwargs.

        Simple mode::

            llm = LLMOp.of(resource="gpt-4", prompt="Hello {name}", name="Alice")

        Conversation — a message list that is data, never formatted::

            chat = LLMOp.of(resource="gpt-4", messages=history["messages"])

        Structured mode (replaces the removed ask() helper)::

            llm = LLMOp.of(
                resource="claude-haiku",
                prompt="Classify: {speech}",
                fields=["result: str"],
                parser="xml",
                validators={"result": ["CONFIRM", "DENY", "@FALLBACK"]},
                max_retries=2,
                speech=PARENT["speech"],
            )
        """
        if "on_failure" in kwargs:
            raise TypeError(_NO_ON_FAILURE)
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        if prompt is not None:
            input_mappings["prompt"] = prompt
        if messages is not None:
            input_mappings["messages"] = messages
        return cls(
            resource=resource,
            ratios=ratios,
            fallback=fallback,
            batch_mode=batch_mode,
            seed=seed,
            fields=fields,
            parser=parser,
            validators=validators,
            max_retries=max_retries,
            retry_hint=retry_hint,
            inputs=input_mappings or None,
            **init_kwargs,
        )

    # =========================================================================
    # Serialization
    # =========================================================================

    def serialize(self) -> dict:
        """Serialize LLMOp, including the resolved backend configs."""
        if not self._dynamic:  # a runtime resource has no backend to describe
            self._ensure_initialized()
        base = super().serialize()

        base["resource"] = self.resource
        base["ratios"] = self.ratios
        base["fallback"] = self.fallback
        base["batch_mode"] = self.batch_mode

        configs = []
        for llm in self._llms:
            if llm and hasattr(llm, "config"):
                configs.append(llm.config.model_dump(mode="json"))
        if configs:
            base["resource_configs"] = configs

        fallback_configs = []
        for llm in self._fallback_llms:
            if llm and hasattr(llm, "config"):
                fallback_configs.append(llm.config.model_dump(mode="json"))
        if fallback_configs:
            base["fallback_configs"] = fallback_configs

        return base

    def _cache_identity(self) -> Any:
        """Model and prompt (``specific_metadata``) plus the structured layer.

        ``fields``, ``parser`` and ``validators`` change the outputs of a
        call with the same inputs, so an op cached with ``cache=`` keys on
        them too. A validator function counts by its code, any other
        callable by its class.
        """
        from operonx.core.ops._cache import code_digest

        validators = self.validators
        if callable(validators):
            if hasattr(validators, "__code__"):
                validators = {"$code": code_digest(validators).hex()}
            else:
                cls = type(validators)
                validators = {"$callable": f"{cls.__module__}.{cls.__qualname__}"}
        return [*super()._cache_identity(), self.fields, self.parser, validators]

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """Return LLM + prompt metadata dictionary."""
        metadata = {
            "model": self.resource,
            "batch_mode": self.batch_mode,
        }
        if isinstance(self.resource, list):
            metadata["load_balancing"] = True
            metadata["ratios"] = self.ratios
        if self.fallback:
            metadata["fallback"] = self.fallback

        if "prompt" in self.inputs:
            val = self.inputs["prompt"].value
            if val is not None:
                # Ref → repr for pickle safety (background trace process)
                from operonx.core.states.ref import Ref

                metadata["prompt"] = repr(val) if isinstance(val, Ref) else val

        return metadata


# =============================================================================
# Module-level template helpers (kept out of the class to make them cheap to
# reuse from _infer_wildcard_vars without carrying self).
# =============================================================================


def _fill_text(prompt: Any, vars: Dict[str, Any]) -> str:
    """A text object's ``{{x}}`` filled from the op's values (its run-row ref
    was recorded when the op was built)."""
    try:
        return prompt.fill(vars)
    except KeyError as e:
        raise PromptError(
            message=f"Missing value(s) for prompt {prompt.name!r}: {e.args[0] if e.args else e}",
            prompt=prompt.ref,
            missing_vars=[v for v in prompt.variables if v not in vars],
            original_error=e,
        ) from e
    except TypeError as e:  # a prompt given as a variable's value
        raise PromptError(message=str(e), prompt=prompt.ref, original_error=e) from e


def _format_part(value: Any, vars: Dict[str, Any], template: Any, role: str) -> Any:
    from operonx.prompts import CompositePrompt, PromptText

    if isinstance(value, PromptText):
        return _fill_text(value, vars)

    if isinstance(value, CompositePrompt):
        if value.kind == "chat":
            raise PromptError(
                message=f"prompt {value.name!r} is a chat prompt (system and user); pass it as prompt=, "
                f"or one part of it as prompt[{role!r}]",
                prompt=value.ref,
                original_error=TypeError("chat composite inside a dict"),
            )
        return str(_render_composite(value, vars, role))
    return _format_value(value, vars, template)


def _extract_template_variables(template: Any) -> set:
    """Find all ``{variable}`` names in a template (str, dict, or list);
    of a prompt object, the variables it needs."""
    from operonx.prompts import CompositePrompt, PromptText

    if isinstance(template, (CompositePrompt, PromptText)):
        return set(template.variables)
    if isinstance(template, str):
        return set(re.findall(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", template))
    if isinstance(template, dict):
        result = set()
        for v in template.values():
            result |= _extract_template_variables(v)
        return result
    if isinstance(template, list):
        result = set()
        for item in template:
            result |= _extract_template_variables(item)
        return result
    return set()


def _check_validators(validators: Any) -> None:
    """Refuse ``validators=`` values that can never work, at construction.

    Validators are build-time values: nothing resolves a Ref inside them.
    A Ref there never errored, it misbehaved by position — a Ref is
    callable, so ``validators=ref`` became a predicate returning a truthy
    Ref and passed every answer; as an allow-list, iterating it walked
    ``ref[0], ref[1], …`` forever and hung the event loop; as one entry,
    ``value == ref`` is a truthy Ref, so every value counted as allowed.
    """
    if validators is None:
        return
    from operonx.core.states.ref import Ref

    def has_ref(value: Any) -> bool:
        if isinstance(value, Ref):
            return True
        if isinstance(value, (list, tuple, set, frozenset)):
            return any(isinstance(v, Ref) for v in value)
        return False

    if has_ref(validators) or (
        isinstance(validators, dict) and any(has_ref(v) for v in validators.values())
    ):
        raise TypeError(
            "LLMOp(validators=...) holds a Ref (PARENT[...], a graph parameter, "
            "op[...]). Validators are read when the graph is built, so a Ref "
            "there is never resolved. Pass literal values, or check the parsed "
            "field in an @op after the LLM when the allowed values arrive at "
            "run time."
        )
    if not (isinstance(validators, dict) or callable(validators)):
        raise TypeError(
            f"LLMOp(validators=...) must be a dict or a callable, got "
            f"{type(validators).__name__}: {validators!r}"
        )


def _shadowed_message(names: List[str]) -> str:
    """Explain placeholders that a reserved keyword can never fill.

    ``user``, ``temperature`` and the rest are split off as model settings
    before the template is formatted, and each has a default — so
    ``{user}`` is missing whether or not ``user=`` was passed, and
    ``user=q`` goes to the provider as OpenAI's end-user id. The bare
    "Missing template variable(s)" this used to produce, one model call
    late, pointed at the template rather than at the name.
    """
    placeholders = ", ".join(f"{{{n}}}" for n in names)
    settings = [n for n in names if n not in ("prompt", "messages")]
    why = []
    if settings:
        why.append(
            f"{', '.join(f'{n}=' for n in settings)} "
            f"{'is a model setting' if len(settings) == 1 else 'are model settings'}"
            f" — sent to the provider, never substituted"
        )
    if len(settings) < len(names):
        why.append("prompt= / messages= are the template itself")
    return (
        f"Template placeholder(s) {placeholders} name keys LLMOp reserves: "
        f"{'; '.join(why)}. The placeholder can never be filled. Rename it after "
        f"what it holds, e.g. {{{names[0]}_prompt}} with {names[0]}_prompt=..."
    )


def _check_prompt_inputs(inputs: Dict[str, Any]) -> None:
    """Reject prompt/messages mistakes that are knowable at construction.

    A ``Ref`` resolves at run time and can only be checked there — banning
    it here would outlaw the legitimate ``prompt=PARENT["template"]``
    wiring. A **literal** list, both inputs at once, or a placeholder named
    like a model setting (``{user}``) is knowable now, and one model call
    later is a much worse place to find out.
    """
    from operonx.prompts import PromptText

    prompt = inputs.get("prompt")
    messages = inputs.get("messages")
    if isinstance(prompt, (str, dict, PromptText)):
        shadowed = sorted(_extract_template_variables(prompt) & RESERVED_KEYS)
        if shadowed:
            raise PromptError(
                message=_shadowed_message(shadowed),
                prompt=prompt,
                missing_vars=shadowed,
                original_error=ValueError(f"placeholders name reserved keys: {shadowed}"),
            )
    if prompt is not None and messages is not None:
        raise PromptError(
            message=(
                "prompt= and messages= are mutually exclusive. prompt= is a "
                "template and is formatted; messages= is a conversation and is "
                "not. Pass one."
            ),
            prompt=prompt,
            original_error=ValueError("both prompt= and messages= were given"),
        )
    if isinstance(prompt, list):
        raise PromptError(
            message=(
                "prompt= no longer accepts a list — pass it as messages=, which "
                "is never formatted. Formatting a conversation turns every brace "
                "in it (a JSON tool result, pasted code, the model's own "
                "tool-call arguments) into a template variable that does not "
                "exist. For a multi-message *template*, build the list in an "
                "upstream @op; prompt={'system': …, 'user': …} covers the "
                "two-message case."
            ),
            prompt=prompt,
            original_error=TypeError("prompt=list is not supported; use messages="),
        )


def _format_value(value: Any, vars: Dict[str, Any], template: Any = None) -> Any:
    """Recursively format template variables in a value.

    Raises ``PromptError`` on missing var, with the full list of missing names.
    """
    if isinstance(value, str):
        try:
            return value.format_map(vars) if "{" in value else value
        except KeyError as e:
            required = set(re.findall(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", value))
            missing = [v for v in required if v not in vars]
            # A template that arrived through a Ref skipped the construction
            # check; say why a reserved name is missing rather than just that.
            shadowed = sorted(set(missing) & RESERVED_KEYS)
            raise PromptError(
                message=_shadowed_message(shadowed) if shadowed else "Missing template variable(s)",
                prompt=template if template is not None else value,
                missing_vars=missing,
                original_error=e,
            ) from e
        except ValueError as e:
            # An unmatched brace — "cost is {" — is a format-string error,
            # not a missing variable, so it skipped the KeyError branch and
            # surfaced as a bare ValueError about format strings with no
            # mention of the prompt. Someone typing "{" in a chat message
            # got a stack trace from the formatter.
            raise PromptError(
                message=(
                    f"Malformed template: {e}. Double a literal brace ({{{{ }}}}) "
                    f"if you meant one, or pass the text as messages= if it is "
                    f"data rather than a template."
                ),
                prompt=template if template is not None else value,
                original_error=e,
            ) from e
    elif isinstance(value, dict):
        return {k: _format_value(v, vars, template) for k, v in value.items()}
    elif isinstance(value, list):
        return [_format_value(item, vars, template) for item in value]
    return value
