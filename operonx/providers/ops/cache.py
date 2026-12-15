"""CacheOp — get, set or drop a value that may be lost and has a time to live (kind ``cache``).

``docs/V2_BLOCK_CONTRACTS.md``, ``cache``. The resource (``cache:<name>``) says where values
are kept and their default time to live; the block says which verb::

    hit = CacheOp.of(resource="cache:main", verb="get", key="msn:key")
    keep = CacheOp.of(resource="cache:main", verb="set", key="msn:key", value=fetched["key"],
                      ttl=86400)

Ports, by verb:

=========  ========================  ==============
verb       in                        out
=========  ========================  ==============
``get``    ``key``                   ``value``, ``hit``
``set``    ``key``, ``value``, ``ttl``  ``done``
``drop``   ``key``                   ``done``
=========  ========================  ==============

A miss is not a failure: ``get`` gives ``hit=False`` and ``value=None``. Fails with
``transport`` and ``timeout`` (what the backend raises). Every verb is idempotent, so any may
be retried (``retry=``); none is retried unless asked. A ``set`` or a ``drop`` is never
memoised (``cache=``); this is not the ``cache=`` policy, which memoises a block in the
process.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from operonx.core.configs import OpType
from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, split_shorthand_kwargs
from operonx.core.utils.common import Param
from operonx.providers.ops._runtime_resource import RESOURCE_PARAM, per_call, take_resource
from operonx.providers.ops._utils import resolve_hub

__all__ = ["CacheOp"]

#: The kind ``cache``'s verbs (``operonx.core.kinds``).
VERBS = ("get", "set", "drop")


class CacheOp(BaseOp):
    """One ``get``, ``set`` or ``drop`` on a ``cache:`` resource.

    Its ports are its verb's: ``static_ports(verb)``; ``operonx blocks --json`` lists them by
    verb.
    """

    __slots__ = ["resource", "backend", "verb", "_initialized", "_dynamic", "_bound"]

    type: OpType = "cache"
    kind_default = "cache"

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Optional[Dict[str, Dict[str, Param]]]:
        """The ports of *verb*, ``{"in": ..., "out": ...}``; None with no verb (they are
        the verb's)."""
        if verb is None:
            return None
        key = Param(type=str, required=True, description="The value's key")
        done = Param(type=bool, required=True, description="The verb was carried out")
        if verb == "get":
            return {
                "in": {"key": key},
                "out": {
                    "value": Param(description="The value kept under the key; None on a miss"),
                    "hit": Param(type=bool, required=True, description="A living value was there"),
                },
            }
        if verb == "set":
            return {
                "in": {
                    "key": key,
                    "value": Param(required=True, description="The value to keep"),
                    "ttl": Param(
                        type=float,
                        default=None,
                        description="Seconds it lives; the resource's ttl when absent",
                    ),
                },
                "out": {"done": done},
            }
        return {
            "in": {"key": key},
            "out": {
                "done": Param(
                    type=bool, required=True, description="A living value was there and is gone"
                )
            },
        }

    def __init__(
        self,
        resource: Optional[str] = None,
        verb: str = "get",
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        **kwargs: Any,
    ):
        """Initialize CacheOp.

        Args:
            resource: ``"cache:<name>"`` (a bare name is looked up as ``cache:<name>``), or a
                graph input that names one per run.
            verb: ``get``, ``set`` or ``drop``.
            inputs: Input variable mappings.
            outputs: Output variable mappings.
            **kwargs: Additional keyword arguments for BaseOp (``retry=``, ``timeout=``...).
        """
        if verb not in VERBS:
            raise ValueError(f"CacheOp: verb is one of {', '.join(VERBS)}, got {verb!r}")
        if verb != "get" and kwargs.get("cache"):
            raise ValueError(f"CacheOp {verb}: a write is never memoised; cache= is for a get")
        super().__init__(**kwargs)

        resource, inputs, self._dynamic = take_resource(resource, inputs)
        self._bound = {}
        self.resource = resource
        self.verb = verb

        ports = self.static_ports(verb)
        input_schema = ports["in"]
        if self._dynamic:
            input_schema = {**input_schema, "resource": RESOURCE_PARAM}
        self.inputs = self._merge_params(input_schema, inputs)
        self.outputs = self._merge_params(ports["out"], outputs)

        self.backend = None
        self._initialized = False
        method = f"_{verb}"
        self._set_core(per_call(self, method) if self._dynamic else getattr(self, method))

    def warmup(self) -> None:
        """Eagerly resolve the backend on engine startup."""
        if self._dynamic:
            return
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        key = self.resource if ":" in (self.resource or "") else f"cache:{self.resource}"
        self.backend = resolve_hub().get(key)
        self._initialized = True

    async def _get(self, key: str) -> Dict[str, Any]:
        self._ensure_initialized()
        value, hit = await self.backend.get(key)
        return {"value": value, "hit": hit}

    async def _set(
        self, key: str, value: Any = None, ttl: Optional[float] = None
    ) -> Dict[str, Any]:
        self._ensure_initialized()
        return {"done": bool(await self.backend.set(key, value, ttl))}

    async def _drop(self, key: str) -> Dict[str, Any]:
        self._ensure_initialized()
        return {"done": bool(await self.backend.drop(key))}

    @shorthand
    def of(cls, resource=None, verb: str = "get", **kwargs) -> "CacheOp":
        """Create a CacheOp with flat kwargs.

        Example::

            hit = CacheOp.of(resource="cache:main", verb="get", key=name)
        """
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(resource=resource, verb=verb, inputs=input_mappings or None, **init_kwargs)

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """The verb this block carries out, on which resource."""
        return {"resource": self.resource, "verb": self.verb}
