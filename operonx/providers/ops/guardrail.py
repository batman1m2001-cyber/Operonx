"""GuardrailOp — a safety rule on text, in or out (kind ``guardrail``).

``docs/V2_BLOCK_CONTRACTS.md``, ``guardrail``: the resource guards of today
(:mod:`operonx.core.registry.guards`) made usable as a node. The resource (``guard:<name>``)
is the key its rules are added on (``ResourceHub.guard("guard:<name>", fn)``)::

    judged = GuardrailOp.of(resource="guard:memory", text=candidate["text"])
    routed = if_(judged["ok"] == True, keep).else_(refused)  # noqa: E712

In: ``text``. Out: ``ok``, ``reason`` (why not), ``text`` (as it came in: today's guards
refuse, none rewrites). A guard that raises ``PermissionError`` is a no, not a failure; any
other exception fails the block with the type of what the guard stands on (``timeout``,
``transport``... a model it asks). Composite: on ``check``, ``decide`` or ``llm``. No retry
unless asked (``retry=``).
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from operonx.core.configs import OpType
from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, split_shorthand_kwargs
from operonx.core.utils.common import Param
from operonx.providers.ops._runtime_resource import RESOURCE_PARAM, per_call, take_resource
from operonx.providers.ops._utils import resolve_hub, resource_key

__all__ = ["GuardrailOp"]


class GuardrailOp(BaseOp):
    """One text judged by the guards of a ``guard:`` resource."""

    show_keys_default = ("ok", "reason")

    __slots__ = ["resource", "backend", "_initialized", "_dynamic", "_bound"]

    type: OpType = "guardrail"
    kind_default = "guardrail"

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Dict[str, Dict[str, Param]]:
        """The ports every GuardrailOp has (``resource`` too when it is an input)."""
        return {
            "in": {"text": Param(type=str, required=True, description="The text judged")},
            "out": {
                "ok": Param(type=bool, required=True, description="Every rule let it pass"),
                "reason": Param(type=str, default=None, description="Why a rule refused it"),
                "text": Param(type=str, required=True, description="The text, as it came in"),
            },
        }

    def __init__(
        self,
        resource: Optional[str] = None,
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        **kwargs: Any,
    ):
        """Initialize GuardrailOp.

        Args:
            resource: ``"guard:<name>"`` (a bare name is looked up as ``guard:<name>``), or a
                graph input that names one per run.
            inputs: Input variable mappings.
            outputs: Output variable mappings.
            **kwargs: Additional keyword arguments for BaseOp (``retry=``, ``timeout=``...).
        """
        kwargs.setdefault("bound", "io")
        super().__init__(**kwargs)
        resource, inputs, self._dynamic = take_resource(resource, inputs)
        self._bound = {}
        self.resource = resource

        ports = self.static_ports()
        input_schema = ports["in"]
        if self._dynamic:
            input_schema = {**input_schema, "resource": RESOURCE_PARAM}
        self.inputs = self._merge_params(input_schema, inputs)
        self.outputs = self._merge_params(ports["out"], outputs)

        self.backend = None
        self._initialized = False
        self._set_core(per_call(self, "_judge") if self._dynamic else self._judge)

    def warmup(self) -> None:
        """Eagerly resolve the backend on engine startup."""
        if self._dynamic:
            return
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        from operonx.core.registry.guards import guard_instance

        key = resource_key(self.resource, "guard")
        # the guards are looked up at each call, also those added after it was made
        self.backend = guard_instance(resolve_hub().get(key), key=key)
        self._initialized = True

    async def _judge(self, text: str) -> Dict[str, Any]:
        self._ensure_initialized()
        try:
            return await self.backend.check(text)
        except PermissionError as refused:
            return {"ok": False, "reason": str(refused) or type(refused).__name__, "text": text}

    @shorthand
    def of(cls, resource=None, **kwargs) -> "GuardrailOp":
        """Create a GuardrailOp with flat kwargs.

        Example::

            judged = GuardrailOp.of(resource="guard:memory", text=candidate["text"])
        """
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(resource=resource, inputs=input_mappings or None, **init_kwargs)

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """The resource whose guards judge the text."""
        return {"resource": self.resource}
