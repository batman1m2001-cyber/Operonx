"""MemoryOp — what an agent keeps between runs, as a node (kind ``memory``).

operonx's ``docs/V2_BLOCK_CONTRACTS.md``, ``memory``: a composite on a ``store``. The
resource (``memory:<name>``) says which store it stands on::

    memory:assistant:
      on: store:main

The items are this package's memory items, as the tools ``recall``, ``remember`` and
``forget`` keep them (:mod:`operonx_agents.memory.store`): a few typed sentences per owner,
each with its source, confidence and expiry, kept in the store's sqlite file
(:class:`~operonx_agents.memory.store.SQLiteMemoryStore`, table ``operonx_agents_memory``).

Ports, by verb:

==========  ======================================  =========
verb        in                                      out
==========  ======================================  =========
``recall``  ``owner``, ``query`` or ``key``, ``limit``  ``items``
``keep``    ``owner``, ``item``, ``key``            ``done``
``forget``  ``owner``, ``key``                      ``done``
==========  ======================================  =========

``owner`` is whom the items are about: a store answers for one owner at a time, as today.
``key`` is an item's id: ``recall`` gives that item, ``keep`` changes it (without one it adds
the item, or refreshes the same text already kept), ``forget`` deletes it. ``item`` is
``{"kind", "text"}`` and optionally ``source``, ``confidence``, ``expires``. ``recall`` with a
``query`` gives the items that share words with it, the most shared first (no recall by
meaning: ``embed:`` and ``vector:`` on the resource are refused).

It fails as the store it stands on (sqlite's errors as a ``store`` block's: ``conflict``,
``timeout``, ``denied``, ``transport``). A ``keep`` is not retried unless the block asks
(``retry=``); ``recall`` and ``forget`` may be. Only a ``recall`` may be memoised.
"""

from __future__ import annotations

from typing import Any, ClassVar, Dict, List, Optional

from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, split_shorthand_kwargs
from operonx.core.registry import REGISTRY, ResourceHub
from operonx.core.utils import YamlModel
from operonx.core.utils.common import Param
from pydantic import field_validator, model_validator

from operonx_agents.memory.store import MemoryStore, SQLiteMemoryStore, search

__all__ = ["MemoryConfig", "MemoryOp", "create_memory", "register"]

#: The kind ``memory``'s verbs (``operonx.core.kinds``).
VERBS = ("recall", "keep", "forget")


class MemoryConfig(YamlModel):
    """What an agent keeps between runs: ``memory:assistant``.

    Attributes:
        on: The store it stands on: ``store:<name>`` (a ``sqlite`` one).
        embed: For recall by meaning: an ``embed:`` resource. Not built.
        vector: For recall by meaning: a ``vector:`` resource. Not built.
    """

    _category: ClassVar[str] = "memory"

    on: str
    embed: Optional[str] = None
    vector: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def _on_is_a_key(cls, data: Any) -> Any:
        """YAML 1.1 reads a bare ``on:`` key as ``true``: it is ``on`` here."""
        if isinstance(data, dict) and True in data and "on" not in data:
            data = {("on" if k is True else k): v for k, v in data.items()}
        return data

    @field_validator("on")
    @classmethod
    def _on_a_store(cls, value: str) -> str:
        if value.partition(":")[0] != "store" or not value.partition(":")[2]:
            raise ValueError(f"a memory: resource stands on store:<name>, not {value!r}")
        return value


def create_memory(config: MemoryConfig) -> MemoryStore:
    """The items of a ``memory:`` resource, in the sqlite file of the store it stands on.

    Raises:
        NotImplementedError: For recall by meaning (``embed:``, ``vector:``), and for a store
            whose backend is not ``sqlite``.
    """
    if config.embed or config.vector:
        raise NotImplementedError(
            "a memory: resource recalls by words today; recall by meaning (embed:, vector:) "
            "is not built"
        )
    store = ResourceHub.instance().get_config(config.on)
    backend = getattr(getattr(store, "api_type", None), "value", None)
    if backend != "sqlite":
        raise NotImplementedError(
            f"a memory: resource stands on a sqlite store today; {config.on} is {backend!r}"
        )
    if not getattr(store, "path", None):
        raise ValueError(f"{config.on} has no path: the memory is kept in its file")
    return SQLiteMemoryStore(store.path)


def register() -> None:
    """Register the ``memory:`` category (the ``operonx.resources`` entry point). Registering
    it twice is a no-op."""
    REGISTRY.register(MemoryConfig, create_memory)


class MemoryOp(BaseOp):
    """One ``recall``, ``keep`` or ``forget`` on a ``memory:`` resource.

    Its ports are its verb's: ``static_ports(verb)``; ``operonx blocks --json`` lists them by
    verb.
    """

    __slots__ = ["resource", "backend", "verb", "_initialized"]

    type = "memory"
    kind_default = "memory"

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Optional[Dict[str, Dict[str, Param]]]:
        """The ports of *verb*, ``{"in": ..., "out": ...}``; None with no verb (they are
        the verb's)."""
        if verb is None:
            return None
        owner = Param(type=str, required=True, description="Whom the items are about")
        done = Param(type=bool, required=True, description="The verb was carried out")
        if verb == "recall":
            return {
                "in": {
                    "owner": owner,
                    "query": Param(
                        type=str, default=None, description="Words the items should share"
                    ),
                    "key": Param(type=str, default=None, description="One item's id"),
                    "limit": Param(type=int, default=10, description="The most items given"),
                },
                "out": {
                    "items": Param(
                        type=list, required=True, description="The items, each as a dict"
                    ),
                },
            }
        if verb == "keep":
            return {
                "in": {
                    "owner": owner,
                    "item": Param(
                        type=dict,
                        required=True,
                        description="kind and text; source, confidence and expires if known",
                    ),
                    "key": Param(type=str, default=None, description="The id of an item to change"),
                },
                "out": {"done": done},
            }
        return {
            "in": {
                "owner": owner,
                "key": Param(type=str, required=True, description="The item's id"),
            },
            "out": {
                "done": Param(
                    type=bool, required=True, description="The item was there and is gone"
                )
            },
        }

    def __init__(
        self,
        resource: Optional[str] = None,
        verb: str = "recall",
        inputs: Optional[Dict[str, Any]] = None,
        outputs: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> None:
        """Initialize MemoryOp.

        Args:
            resource: ``"memory:<name>"`` (a bare name is looked up as ``memory:<name>``).
            verb: ``recall``, ``keep`` or ``forget``.
            inputs: Input variable mappings.
            outputs: Output variable mappings.
            **kwargs: Additional keyword arguments for BaseOp (``retry=``, ``timeout=``...).
        """
        if verb not in VERBS:
            raise ValueError(f"MemoryOp: verb is one of {', '.join(VERBS)}, got {verb!r}")
        if verb != "recall" and kwargs.get("cache"):
            raise ValueError(f"MemoryOp {verb}: a write is never memoised; cache= is for a recall")
        if verb == "keep" and kwargs.get("retry") is None:
            kwargs["retry"] = False  # a second try may keep what the first changed
        kwargs.setdefault("bound", "io")
        super().__init__(**kwargs)
        self.resource = resource
        self.verb = verb
        ports = self.static_ports(verb)
        self.inputs = self._merge_params(ports["in"], self._normalize_params(inputs))
        self.outputs = self._merge_params(ports["out"], self._normalize_params(outputs))
        self.backend: Optional[MemoryStore] = None
        self._initialized = False
        self._set_core(getattr(self, f"_{verb}"))

    def warmup(self) -> None:
        """Resolve the backend at engine start, so a missing store fails the build."""
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        key = self.resource if ":" in (self.resource or "") else f"memory:{self.resource}"
        self.backend = ResourceHub.instance().get(key)
        self._initialized = True

    async def _recall(
        self, owner: str, query: Optional[str] = None, key: Optional[str] = None, limit: int = 10
    ) -> Dict[str, List[Dict[str, Any]]]:
        self._ensure_initialized()
        if key is not None:
            found = await self.backend.get(owner, key)
            got = [found] if found is not None and found.active() else []
        else:
            got = await search(self.backend, owner, query or "", limit=limit)
        return {"items": [i.to_dict() for i in got]}

    async def _keep(self, owner: str, item: Dict[str, Any], key: Optional[str] = None) -> dict:
        self._ensure_initialized()
        if key is None:
            await self.backend.add(
                owner,
                item.get("kind"),
                item.get("text"),
                source=item.get("source"),
                confidence=item.get("confidence", 1.0),
                expires=item.get("expires"),
            )
            return {"done": True}
        changes = {k: item[k] for k in ("text", "kind", "confidence", "expires") if k in item}
        return {"done": await self.backend.update(owner, key, **changes) is not None}

    async def _forget(self, owner: str, key: str) -> dict:
        self._ensure_initialized()
        return {"done": bool(await self.backend.delete(owner, key))}

    @shorthand
    def of(cls, resource=None, verb: str = "recall", **kwargs) -> "MemoryOp":
        """Create a MemoryOp with flat kwargs.

        Example::

            kept = MemoryOp.of(resource="memory:assistant", verb="recall", owner=who)
        """
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(resource=resource, verb=verb, inputs=input_mappings or None, **init_kwargs)

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """The verb this block carries out, on which resource."""
        return {"resource": self.resource, "verb": self.verb}


register()
