"""``api_type: fake``: vectors made from the text itself, for tests and dummy runs.

    embed:bge:
      api_type: fake
      dimensions: 8          # the default

The same text always gets the same unit vector (from its SHA-256), different texts almost
always different ones, so a search over them is stable. Nothing goes over the network.
``calls`` keeps the texts of every call, for a test to look at.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any, Dict, List, Union

from operonx.providers.embeddings.base import BaseEmbedder

__all__ = ["FakeEmbedding"]


class FakeEmbedding(BaseEmbedder):
    """Answers every text with a vector of its own."""

    __slots__ = ["config", "calls"]

    def __init__(self, config: Any) -> None:
        self.config = config
        self.calls: List[List[str]] = []

    def get_output_dim(self) -> int:
        return int(self.config.dimensions or 8)

    def vector(self, text: str) -> List[float]:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        raw = [(digest[i % len(digest)] - 127.5) / 127.5 for i in range(self.get_output_dim())]
        norm = math.sqrt(sum(x * x for x in raw)) or 1.0
        return [x / norm for x in raw]

    async def run(self, texts: Union[str, List[str]], **kwargs: Any) -> Dict[str, Any]:
        texts = [texts] if isinstance(texts, str) else list(texts)
        self.calls.append(texts)
        return {"embeddings": [self.vector(t) for t in texts]}
