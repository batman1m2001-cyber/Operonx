"""The backend of a ``guard:<name>`` resource: a safety rule on text, made usable as a node.

Its block is :class:`operonx.providers.ops.guardrail.GuardrailOp` (kind ``guardrail``,
``docs/V2_BLOCK_CONTRACTS.md``, ``guardrail``). The rules are the resource guards of today
(:mod:`operonx.core.registry.guards`), added on the resource's key::

    def no_account_number(key, method, args, kwargs):
        if re.search(r"(?:\\d[ .-]?){9,}", args[0]):
            raise PermissionError("no account or card number is kept")

    ResourceHub.guard("guard:memory", no_account_number)

The block hands the resource its text; each guard on the key runs before, in the order it was
added, and reads the text as ``args[0]``. A guard that raises ``PermissionError`` says no; any
other exception is a failure of what the guard stands on (a model it asks that times out is a
``timeout``). Nothing redacts the text: a guard of today can only refuse, so the text goes out
as it came in.
"""

from __future__ import annotations

from typing import Any, ClassVar, Dict, Optional

from pydantic import field_validator, model_validator

from operonx.core.utils import YamlModel

__all__ = ["GuardConfig", "GuardRules", "create_guard"]

#: The kinds a guard's rules may stand on and name a resource of: a model that writes, or a
#: trained one. A rule that is a plain check names none.
_ON = ("llm", "decide", "decision")


class GuardConfig(YamlModel):
    """A safety rule on text: ``guard:memory``.

    ::

        guard:memory: {}            # rules that ask nothing outside
        guard:outbound:
          on: llm:moderator         # rules that ask a model

    Attributes:
        on: The resource its rules ask, when they ask one: ``llm:<name>`` or
            ``decide:<name>``. Shown on the picture; the rules themselves are the guards added
            on the resource's key.
    """

    _category: ClassVar[str] = "guard"

    on: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def _on_is_a_key(cls, data: Any) -> Any:
        """YAML 1.1 reads a bare ``on:`` key as ``true``: it is ``on`` here."""
        if isinstance(data, dict) and True in data and "on" not in data:
            data = {("on" if k is True else k): v for k, v in data.items()}
        return data

    @field_validator("on")
    @classmethod
    def _on_a_model(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value.partition(":")[0] not in _ON:
            raise ValueError(
                f"a guard: resource stands on llm:<name> or decide:<name>, not {value!r}"
            )
        return value


class GuardRules:
    """What the block calls: ``check(text)`` answers yes. The resource guards on the key run
    before it (``ResourceHub`` wraps the instance), so a guard that raises is what the block
    gets."""

    def __init__(self, config: GuardConfig) -> None:
        self.config = config

    async def check(self, text: str) -> Dict[str, Any]:
        """``{"ok": True, "reason": None, "text": text}``: every guard let it pass."""
        return {"ok": True, "reason": None, "text": text}


def create_guard(config: GuardConfig) -> GuardRules:
    """The backend of a ``guard:`` resource."""
    return GuardRules(config)
