"""BlobOp — keep, read, list or drop bytes by key: a file, a recording, an export (kind ``blob``).

``docs/V2_BLOCK_CONTRACTS.md``, ``blob``. The resource (``blob:<name>``) says where the bytes
are kept; the block says which verb::

    kept = BlobOp.of(resource="blob:proofs", verb="put", key=name["key"], data=photo["raw"])
    raw = BlobOp.of(resource="blob:proofs", verb="get", key=name)

Ports, by verb:

=========  ===========================================  =========
verb       in                                           out
=========  ===========================================  =========
``put``    ``key``, ``data`` or ``path``, ``content_type``  ``ref``
``get``    ``key``                                      ``data``
``list``   ``prefix``, ``delimiter``                    ``refs``, ``prefixes``
``drop``   ``key``                                      ``done``
=========  ===========================================  =========

A ref is ``{"key", "size", "type"}``; a list opens no file, so its refs' ``type`` is the key's
extension's (``None`` without one). With ``delimiter="/"`` a list reads one folder: the keys
below a deeper ``/`` are not listed, each folder is one of ``prefixes`` (``"2026/11/"``). Fails with ``not_found`` (``get`` of a key that is not
there), ``denied`` (a key outside the resource, a file the process may not touch),
``transport`` and ``timeout``. No default retry; a ``put`` or a ``drop`` is never memoised.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from operonx.core.configs import OpType
from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, split_shorthand_kwargs
from operonx.core.registry.resource_hub import ResourceHub
from operonx.core.utils.common import Param
from operonx.providers.ops._runtime_resource import RESOURCE_PARAM, per_call, take_resource
from operonx.providers.ops._utils import resolve_hub

__all__ = ["BlobOp"]

#: The kind ``blob``'s verbs (``operonx.core.kinds``).
VERBS = ("put", "get", "list", "drop")


class BlobOp(BaseOp):
    """One ``put``, ``get``, ``list`` or ``drop`` on a ``blob:`` resource.

    Its ports are its verb's: ``static_ports(verb)``; ``operonx blocks --json`` lists them by
    verb.
    """

    __slots__ = [
        "resource",
        "backend",
        "verb",
        "_initialized",
        "_dynamic",
        "_bound",
        "_hub_revision",
    ]

    type: OpType = "blob"
    kind_default = "blob"

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Optional[Dict[str, Dict[str, Param]]]:
        """The ports of *verb*, ``{"in": ..., "out": ...}``; None with no verb (they are
        the verb's)."""
        if verb is None:
            return None
        key = Param(type=str, required=True, description="The blob's key: a path with /")
        if verb == "put":
            return {
                "in": {
                    "key": key,
                    "data": Param(type=bytes, default=None, description="The bytes to keep"),
                    "path": Param(
                        type=str, default=None, description="A file to keep, in place of data"
                    ),
                    "content_type": Param(
                        type=str,
                        default=None,
                        description="The bytes' type; else the key's extension, else the bytes say",
                    ),
                },
                "out": {
                    "ref": Param(
                        type=dict, required=True, description="What was kept: key, size, type"
                    )
                },
            }
        if verb == "get":
            return {
                "in": {"key": key},
                "out": {"data": Param(type=bytes, required=True, description="The bytes kept")},
            }
        if verb == "list":
            return {
                "in": {
                    "prefix": Param(
                        type=str, default="", description="Only the keys that start so"
                    ),
                    "delimiter": Param(
                        type=str,
                        default=None,
                        description="With '/': one folder; deeper keys are its prefixes",
                    ),
                },
                "out": {
                    "refs": Param(
                        type=list,
                        required=True,
                        description="Each blob's key, size and type (by name), by key",
                    ),
                    "prefixes": Param(
                        type=list,
                        default=None,
                        description="With a delimiter: each folder below the prefix, by key",
                    ),
                },
            }
        return {
            "in": {"key": key},
            "out": {
                "done": Param(type=bool, required=True, description="It was there and is gone")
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
        """Initialize BlobOp.

        Args:
            resource: ``"blob:<name>"`` (a bare name is looked up as ``blob:<name>``), or a
                graph input that names one per run.
            verb: ``put``, ``get``, ``list`` or ``drop``.
            inputs: Input variable mappings.
            outputs: Output variable mappings.
            **kwargs: Additional keyword arguments for BaseOp (``retry=``, ``timeout=``...).
        """
        if verb not in VERBS:
            raise ValueError(f"BlobOp: verb is one of {', '.join(VERBS)}, got {verb!r}")
        if verb in ("put", "drop") and kwargs.get("cache"):
            raise ValueError(f"BlobOp {verb}: a write is never memoised; cache= is for a read")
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
        self._hub_revision = None  # the hub's revision when the backend was taken from it
        method = f"_{verb}"
        self._set_core(per_call(self, method) if self._dynamic else getattr(self, method))

    def warmup(self) -> None:
        """Eagerly resolve the backend on engine startup."""
        if self._dynamic:
            return
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        """The backend from the hub at the first call, and again after the hub changed (a resource
        registered again: a test's own folder), as a store's and a model's are."""
        if self._initialized and self._hub_revision == ResourceHub.revision:
            return
        revision = ResourceHub.revision
        key = self.resource if ":" in (self.resource or "") else f"blob:{self.resource}"
        self.backend = resolve_hub().get(key)
        self._initialized = True
        self._hub_revision = revision

    async def _put(
        self,
        key: str,
        data: Optional[bytes] = None,
        path: Optional[str] = None,
        content_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        self._ensure_initialized()
        return {"ref": await self.backend.put(key, data, path, content_type)}

    async def _get(self, key: str) -> Dict[str, Any]:
        self._ensure_initialized()
        return {"data": await self.backend.get(key)}

    async def _list(self, prefix: str = "", delimiter: Optional[str] = None) -> Dict[str, Any]:
        self._ensure_initialized()
        return await self.backend.listing(prefix or "", delimiter or None)

    async def _drop(self, key: str) -> Dict[str, Any]:
        self._ensure_initialized()
        return {"done": bool(await self.backend.drop(key))}

    @shorthand
    def of(cls, resource=None, verb: str = "get", **kwargs) -> "BlobOp":
        """Create a BlobOp with flat kwargs.

        Example::

            kept = BlobOp.of(resource="blob:proofs", verb="put", key=name, data=raw)
        """
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(resource=resource, verb=verb, inputs=input_mappings or None, **init_kwargs)

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """The verb this block carries out, on which resource."""
        return {"resource": self.resource, "verb": self.verb}
