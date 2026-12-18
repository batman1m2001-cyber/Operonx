"""QueueOp — hand a message to another graph, or take one inside a run (kind ``queue``).

``docs/V2_BLOCK_CONTRACTS.md``, ``queue``. A queue is declared once, with its resource::

    ORDERS = Queue("orders", "Orders paid and not yet packed.", resource="queue:main")

and its nodes are made from it in a ``@graph``::

    sent = ORDERS.publish(message=order, key=order_id)     # verb publish: gives id
    taken = ORDERS.consume(max=10, wait=1.0)               # verb consume: gives messages

The queue's name is its topic on the resource. Ports, by verb:

=============  ==========================  ============
verb           in                          out
=============  ==========================  ============
``publish``    ``message``, ``key``        ``id``
``consume``    ``max``, ``wait``           ``messages``
=============  ==========================  ============

A ``key`` makes a message the only one of its queue with that key: a second publish with it
fails with type ``conflict``. ``consume`` takes up to ``max`` waiting messages, oldest first,
waiting ``wait`` seconds at most for the first; none is ``[]``, not a failure. Fails with
``transport``, ``timeout`` and ``conflict``. A ``publish`` is not retried, not even by the
run's default retry, unless the block asks (``retry=``); it is never memoised, nor is a
``consume``. A job that drains a queue is ``JobOp("orders", graph=..., items=ORDERS)``: it is
not this block.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from operonx.core.configs import OpType
from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, split_shorthand_kwargs
from operonx.core.utils.common import Param
from operonx.providers.ops._utils import resolve_hub

__all__ = ["QueueOp"]

#: The kind ``queue``'s verbs (``operonx.core.kinds``).
VERBS = ("publish", "consume")


class QueueOp(BaseOp):
    """One ``publish`` or ``consume`` on a declared queue. Made by ``ORDERS.publish(...)`` /
    ``ORDERS.consume(...)``; its ports are its verb's: ``static_ports(verb)``."""

    __slots__ = ["queue", "resource", "backend", "verb", "_initialized"]

    type: OpType = "queue"
    kind_default = "queue"

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Optional[Dict[str, Dict[str, Param]]]:
        """The ports of *verb*, ``{"in": ..., "out": ...}``; None with no verb (they are
        the verb's)."""
        if verb is None:
            return None
        if verb == "publish":
            return {
                "in": {
                    "message": Param(required=True, description="What is handed over (JSON)"),
                    "key": Param(
                        type=str, default=None, description="Its identity: one message per key"
                    ),
                },
                "out": {"id": Param(type=int, required=True, description="The message's id")},
            }
        return {
            "in": {
                "max": Param(type=int, default=1, description="The most messages taken at once"),
                "wait": Param(
                    type=float, default=0.0, description="Seconds to wait for the first one"
                ),
            },
            "out": {
                "messages": Param(
                    type=list, required=True, description="The messages taken, oldest first"
                )
            },
        }

    def __init__(
        self,
        queue: Any,
        verb: str = "publish",
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        **kwargs: Any,
    ):
        """Initialize QueueOp.

        Args:
            queue: The ``Queue`` it publishes to or consumes from.
            verb: ``publish`` or ``consume``.
            inputs: Input variable mappings.
            outputs: Output variable mappings.
            **kwargs: Additional keyword arguments for BaseOp (``retry=``, ``timeout=``...).
        """
        if verb not in VERBS:
            raise ValueError(f"QueueOp: verb is one of {', '.join(VERBS)}, got {verb!r}")
        if kwargs.get("cache"):
            raise ValueError(f"QueueOp {verb}: a queue's block is never memoised")
        if verb == "publish" and kwargs.get("retry") is None:
            kwargs["retry"] = False  # a second try may publish twice
        super().__init__(**kwargs)
        self.queue = queue
        self.resource = queue.resource
        self.verb = verb

        ports = self.static_ports(verb)
        self.inputs = self._merge_params(ports["in"], inputs)
        self.outputs = self._merge_params(ports["out"], outputs)

        self.backend = None
        self._initialized = False
        self._set_core(getattr(self, f"_{verb}"))

    def warmup(self) -> None:
        """Eagerly resolve the backend on engine startup."""
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        self.backend = resolve_hub().get(self.resource)
        self._initialized = True

    async def _publish(self, message: Any = None, key: Optional[str] = None) -> Dict[str, Any]:
        self._ensure_initialized()
        return {"id": await self.backend.publish(self.queue.name, message, key)}

    async def _consume(self, max: int = 1, wait: float = 0.0) -> Dict[str, Any]:  # noqa: A002
        self._ensure_initialized()
        most = 1 if max is None else int(max)
        return {"messages": await self.backend.consume(self.queue.name, most, wait or 0.0)}

    @shorthand
    def of(cls, queue: Any, verb: str, **kwargs: Any) -> "QueueOp":
        """The node ``ORDERS.publish(...)`` / ``ORDERS.consume(...)`` make, with flat kwargs."""
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(queue=queue, verb=verb, inputs=input_mappings or None, **init_kwargs)

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """The queue, its resource and the verb."""
        return {"queue": self.queue.name, "resource": self.resource, "verb": self.verb}
