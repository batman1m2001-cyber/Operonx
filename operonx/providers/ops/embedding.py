"""EmbeddingOp — converts text to vector embeddings via ResourceHub."""

from typing import Any, Dict, List, Optional, Union

from operonx.core.configs import OpType
from operonx.core.exceptions import EmbeddingError
from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, split_shorthand_kwargs
from operonx.core.utils.common import Param
from operonx.providers.ops._runtime_resource import RESOURCE_PARAM, per_call, take_resource
from operonx.providers.ops._utils import resolve_hub, resource_key


class EmbeddingOp(BaseOp):
    """Op that converts texts to vector embeddings via ResourceHub.

    Wraps an embedding backend (e.g. BGE-M3, OpenAI, TEI) and returns
    a list of embedding vectors matching the input order, or one vector for one text.

    Inputs (one of them, given where the op is used):
        texts (list[str]): Texts to embed.
        text (str): One text to embed.

    Outputs:
        embeddings (list[list[float]]): Embedding vectors, one per text.
        embedding (list[float]): The one text's vector (``text`` given; ``embeddings`` is
            then a list of that one).
        usage (dict): What the service reported, summed over its answers
            (``prompt_tokens``, ``total_tokens``), with ``requests``: how many answered.
            Only from a backend that calls a server; a job's record counts it under
            ``by_kind["embed"]`` and the resource's name in ``by_model``.
        cost_usd (None): Embeddings are not priced.

    Example::

        embed = EmbeddingOp.of(resource="bge-m3", texts=PARENT["texts"])
        query = EmbeddingOp.of(resource="bge-m3", text=PARENT["query"])  # query["embedding"]
    """

    show_keys_default = ("embeddings",)

    __slots__ = ["resource", "backend", "_initialized", "_dynamic", "_bound", "_one"]

    type: OpType = "embedding"
    kind_default = "embed"

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Dict[str, Dict[str, Param]]:
        """The ports every EmbeddingOp has (``resource`` too when it is an input): ``texts``
        or one ``text``, whichever is given where the op is used."""
        return {
            "in": {
                "texts": Param(type=list, description="Texts to embed (or `text`)"),
                "text": Param(type=str, description="One text to embed (or `texts`)"),
            },
            "out": {
                "embeddings": Param(type=list, description="One vector per text, in order"),
                "embedding": Param(type=list, description="The vector of `text`"),
                "usage": Param(type=dict, description="What the service reported, with `requests`"),
                "cost_usd": Param(type=float, description="None: embeddings are not priced"),
                "by_model": Param(type=dict, description="`usage` under the resource's name"),
            },
        }

    def __init__(
        self,
        resource: Optional[str] = None,
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        **kwargs: Any,
    ):
        """Initialize EmbeddingOp.

        Args:
            resource: Resource key for embedding model in ResourceHub (e.g., "bge-m3")
            inputs: Input variable mappings
            outputs: Output variable mappings
            **kwargs: Additional keyword arguments for BaseOp
        """
        # Provider ops are I/O-bound by default (HTTP calls to embedding backends)
        kwargs.setdefault("bound", "io")
        super().__init__(**kwargs)

        resource, inputs, self._dynamic = take_resource(resource, inputs)
        given = set(inputs or ())
        if {"text", "texts"} <= given:
            raise ValueError("EmbeddingOp: give `texts` (a list) or `text` (one), not both")
        #: One text in, one vector out (``text=``); else the list form.
        self._one = "text" in given
        self._bound = {}
        self.resource = resource

        ports = self.static_ports()
        input_schema, output_schema = ports["in"], ports["out"]

        # Merge with user-provided
        if self._dynamic:
            input_schema = {**input_schema, "resource": RESOURCE_PARAM}
        self.inputs = self._merge_params(input_schema, inputs)
        self.outputs = self._merge_params(output_schema, outputs)

        # Embedding backend — lazy-initialized on first use to allow
        # graph construction before ResourceHub is set up
        self.backend = None
        self._initialized = False
        self._set_core(per_call(self, "_process") if self._dynamic else self._process)

    def warmup(self) -> None:
        """Eagerly initialize embedding backend on engine startup."""
        if self._dynamic:  # the key arrives with each call
            return
        self._ensure_initialized()

    def _ensure_initialized(self):
        """Lazy-init embedding backend from ResourceHub on first use."""
        if self._initialized:
            return
        hub = resolve_hub()
        self.backend = hub.get(resource_key(self.resource, "embed"))
        self._initialized = True

    async def _process(
        self, texts: Union[str, List[str], None] = None, text: Optional[str] = None
    ) -> Dict[str, Any]:
        """Process texts and return embeddings (one ``embedding`` for one ``text``)."""
        self._ensure_initialized()
        if self._one:
            texts = [text]
        text_list = [texts] if isinstance(texts, str) else texts
        try:
            result = await self.backend.run(texts)
        except EmbeddingError as e:
            self._carry_spent(e, e)
            raise  # Already wrapped
        except Exception as e:
            wrapped = EmbeddingError(
                message="Embedding backend failed",
                resource=self.resource or "unknown",
                text_count=len(text_list),
                original_error=e,
            )
            self._carry_spent(e, wrapped)
            raise wrapped from e
        # backend.run() returns {"embeddings": [[...], ...]}, and "usage" when it calls a server
        out = {"embeddings": result.get("embeddings")}
        if self._one:
            out["embedding"] = (out["embeddings"] or [None])[0]
        if isinstance(result.get("usage"), dict):
            out.update(self._spent(result["usage"]))
        return out

    def _spent(self, usage: Dict[str, Any]) -> Dict[str, Any]:
        """``usage`` as a block's spending (``usage``, ``cost_usd``, ``by_model``), the
        form a job's record sums (``run_cost``): under ``by_kind["embed"]``, and under the
        resource's name (``bge`` for ``embed:bge``) in ``by_model``."""
        spent = {"usage": dict(usage), "cost_usd": None}
        name = str(self.resource or "").split(":", 1)[-1]
        return {**spent, "by_model": {name: spent}} if name else spent

    def _carry_spent(self, cause: BaseException, error: BaseException) -> None:
        """What the backend had spent before it failed (``op_outputs``), on *error*: the
        trace keeps it as the failed row's outputs, as an llm block's."""
        said = getattr(cause, "op_outputs", None)
        usage = said.get("usage") if isinstance(said, dict) else None
        if isinstance(usage, dict) and "cost_usd" not in said:
            try:
                error.op_outputs = self._spent(usage)
            except Exception:  # pragma: no cover - an error that takes no attribute
                pass

    @shorthand
    def of(cls, resource=None, **kwargs) -> "EmbeddingOp":
        """Create an EmbeddingOp with flat kwargs.

        Example::

            embed = EmbeddingOp.of(resource="bge-m3", texts=PARENT["texts"], outputs={"*": PARENT})
        """
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(resource=resource, inputs=input_mappings or None, **init_kwargs)

    def serialize(self) -> dict:
        """Serialize EmbeddingOp, including the resolved backend config."""
        if not self._dynamic:  # a runtime resource has no backend to describe
            self._ensure_initialized()
        base = super().serialize()
        base["resource"] = self.resource
        if self.backend and hasattr(self.backend, "config"):
            base["resource_config"] = self.backend.config.model_dump(mode="json")
        return base

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """Return embedding-specific metadata dictionary."""
        return {"model": self.resource}
