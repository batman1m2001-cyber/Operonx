"""NotifyOp — tell a person or a system outside, one way (kind ``notify``, verb ``send``).

``docs/V2_BLOCK_CONTRACTS.md``, ``notify``. A composite: the resource (``notify:<name>``)
stands on an ``http:`` or a ``queue:`` resource and holds the message's ``template``; the
block gives what fills it::

    told = NotifyOp.of(resource="notify:ops", data={"order_id": order["id"], "status": "paid"})

In: ``to`` (optional), ``data``. Out: ``sent``, ``id`` (when the other side gives one). The
graph does not use the answer: a message for whoever started the run is a ``reply``.

Fails as the kind it stands on (``timeout``, ``transport``, ``denied``, ``limit``...). Its
default policy is ``Retry(max_attempts=3)`` when the resource sets a ``key`` (the same message
twice is one), and no retry when it sets none: the resource is read for it when the block is
built and a hub is installed; otherwise the block is not retried unless it says
``retry=``.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from operonx.core.configs import OpType
from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, split_shorthand_kwargs
from operonx.core.policy import Retry
from operonx.core.utils.common import Param
from operonx.providers.ops._runtime_resource import RESOURCE_PARAM, per_call, take_resource
from operonx.providers.ops._utils import resolve_hub, resource_key

__all__ = ["NotifyOp"]


def _has_key(resource: Any) -> bool:
    """Whether the ``notify:`` resource sets a ``key``, when a hub is installed to say."""
    from operonx.core.registry import ResourceHub

    hub = ResourceHub._instance
    if hub is None or not isinstance(resource, str):
        return False
    try:
        return bool(getattr(hub.get_config(resource_key(resource, "notify")), "key", None))
    except Exception:  # noqa: BLE001 — not declared yet: the safe default, no retry
        return False


class NotifyOp(BaseOp):
    """One message sent through a ``notify:`` resource."""

    show_keys_default = ("sent",)

    __slots__ = ["resource", "backend", "verb", "idempotent", "_initialized", "_dynamic", "_bound"]

    type: OpType = "notify"
    kind_default = "notify"

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Dict[str, Dict[str, Param]]:
        """The ports every NotifyOp has (``resource`` too when it is an input)."""
        return {
            "in": {
                "to": Param(default=None, description="Who is told, when the template names it"),
                "data": Param(type=dict, default=None, description="What fills the template"),
            },
            "out": {
                "sent": Param(type=bool, required=True, description="The message went out"),
                "id": Param(default=None, description="Its id on the other side, if it gives one"),
            },
        }

    def __init__(
        self,
        resource: Optional[str] = None,
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        **kwargs: Any,
    ):
        """Initialize NotifyOp.

        Args:
            resource: ``"notify:<name>"`` (a bare name is looked up as ``notify:<name>``), or a
                graph input that names one per run.
            inputs: Input variable mappings.
            outputs: Output variable mappings.
            **kwargs: Additional keyword arguments for BaseOp (``retry=``, ``timeout=``...).
        """
        if kwargs.get("cache"):
            raise ValueError("NotifyOp: a message sent is never memoised")
        keyed = _has_key(resource)
        if kwargs.get("retry") is None:
            kwargs["retry"] = Retry(max_attempts=3) if keyed else False
        kwargs.setdefault("bound", "io")
        super().__init__(**kwargs)
        resource, inputs, self._dynamic = take_resource(resource, inputs)
        self._bound = {}
        self.resource = resource
        self.verb = "send"
        self.idempotent = keyed  # the same message twice is one

        ports = self.static_ports()
        input_schema = ports["in"]
        if self._dynamic:
            input_schema = {**input_schema, "resource": RESOURCE_PARAM}
        self.inputs = self._merge_params(input_schema, inputs)
        self.outputs = self._merge_params(ports["out"], outputs)

        self.backend = None
        self._initialized = False
        self._set_core(per_call(self, "_send") if self._dynamic else self._send)

    def warmup(self) -> None:
        """Eagerly resolve the backend on engine startup."""
        if self._dynamic:
            return
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        self.backend = resolve_hub().get(resource_key(self.resource, "notify"))
        self._initialized = True

    async def _send(self, to: Any = None, data: Optional[dict] = None) -> Dict[str, Any]:
        self._ensure_initialized()
        return await self.backend.send(to, data or {})

    @shorthand
    def of(cls, resource=None, **kwargs) -> "NotifyOp":
        """Create a NotifyOp with flat kwargs.

        Example::

            told = NotifyOp.of(resource="notify:ops", data={"order_id": order["id"]})
        """
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(resource=resource, inputs=input_mappings or None, **init_kwargs)

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """The resource this block sends through."""
        return {"resource": self.resource, "verb": self.verb, "idempotent": self.idempotent}
