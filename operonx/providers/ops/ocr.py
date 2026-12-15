"""OcrOp — an image or a page to text (kind ``ocr``, verb ``read``).

``docs/V2_BLOCK_CONTRACTS.md``, ``ocr``. The resource (``ocr:<name>``) says which backend::

    read = OcrOp.of(resource="ocr:receipts", image=upload["data"])
    read["text"] >> PARENT["text"]

In: ``image`` (bytes), ``language``. Out: ``text``, ``blocks`` (each ``{"text", "box"}``).
Fails with ``timeout``, ``transport``, ``invalid`` (not an image the backend can read). No
retry unless asked (``retry=``); a read may be memoised (``cache=``).
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from operonx.core.configs import OpType
from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, split_shorthand_kwargs
from operonx.core.utils.common import Param
from operonx.providers.ops._runtime_resource import RESOURCE_PARAM, per_call, take_resource
from operonx.providers.ops._utils import resolve_hub, resource_key

__all__ = ["OcrOp"]


class OcrOp(BaseOp):
    """One ``read`` on an ``ocr:`` resource."""

    show_keys_default = ("text",)

    __slots__ = ["resource", "backend", "verb", "_initialized", "_dynamic", "_bound"]

    type: OpType = "ocr"
    kind_default = "ocr"

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Dict[str, Dict[str, Param]]:
        """The ports every OcrOp has (``resource`` too when it is an input)."""
        return {
            "in": {
                "image": Param(type=bytes, required=True, description="The image or page"),
                "language": Param(
                    type=str, default=None, description="The language; the resource's if absent"
                ),
            },
            "out": {
                "text": Param(type=str, required=True, description="The text read"),
                "blocks": Param(
                    type=list, default=None, description="The text in pieces, each with its box"
                ),
            },
        }

    def __init__(
        self,
        resource: Optional[str] = None,
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        **kwargs: Any,
    ):
        """Initialize OcrOp.

        Args:
            resource: ``"ocr:<name>"`` (a bare name is looked up as ``ocr:<name>``), or a graph
                input that names one per run.
            inputs: Input variable mappings.
            outputs: Output variable mappings.
            **kwargs: Additional keyword arguments for BaseOp (``retry=``, ``timeout=``...).
        """
        kwargs.setdefault("bound", "io")
        super().__init__(**kwargs)
        resource, inputs, self._dynamic = take_resource(resource, inputs)
        self._bound = {}
        self.resource = resource
        self.verb = "read"

        ports = self.static_ports()
        input_schema = ports["in"]
        if self._dynamic:
            input_schema = {**input_schema, "resource": RESOURCE_PARAM}
        self.inputs = self._merge_params(input_schema, inputs)
        self.outputs = self._merge_params(ports["out"], outputs)

        self.backend = None
        self._initialized = False
        self._set_core(per_call(self, "_read") if self._dynamic else self._read)

    def warmup(self) -> None:
        """Eagerly resolve the backend on engine startup."""
        if self._dynamic:
            return
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        self.backend = resolve_hub().get(resource_key(self.resource, "ocr"))
        self._initialized = True

    async def _read(self, image: bytes, language: Optional[str] = None) -> Dict[str, Any]:
        self._ensure_initialized()
        read = await self.backend.read(image, language)
        return {"text": read.get("text", ""), "blocks": read.get("blocks")}

    @shorthand
    def of(cls, resource=None, **kwargs) -> "OcrOp":
        """Create an OcrOp with flat kwargs.

        Example::

            read = OcrOp.of(resource="ocr:receipts", image=upload["data"])
        """
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(resource=resource, inputs=input_mappings or None, **init_kwargs)

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """The resource this block reads with."""
        return {"resource": self.resource, "verb": self.verb}
