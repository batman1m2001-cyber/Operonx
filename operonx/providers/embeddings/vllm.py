from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, Dict, List, Tuple, Union

import aiohttp
from aiohttp.client_exceptions import ClientError, ClientResponseError
from numpy import array, ndarray
from pydantic import BaseModel, Field

from operonx.core.exceptions import ParserError
from operonx.providers.embeddings.base import RemoteEmbedder
from operonx.providers.embeddings.config import EmbeddingConfig


class EmbeddingData(BaseModel):
    """Single embedding result"""

    index: int
    object: str = Field(default="embedding")
    embedding: List[float]

    def to_numpy(self) -> ndarray:
        """Convert embedding to numpy array"""
        return array(self.embedding)


class UsageInfo(BaseModel):
    """Token usage information"""

    prompt_tokens: int
    total_tokens: int


class EmbeddingResponse(BaseModel):
    """Response from embedding API"""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    object: str = Field(default="list")
    created: int = Field(default_factory=lambda: int(time.time()))
    model: str
    data: List[EmbeddingData]
    usage: UsageInfo

    def embeddings(self, as_numpy: bool = False) -> Union[List[List[float]], List[ndarray]]:
        """Extract embeddings from response.

        Args:
            as_numpy (bool): Convert to numpy arrays. Defaults to False.

        Returns:
            List of embeddings as float lists or numpy arrays.
        """
        if as_numpy:
            return [d.to_numpy() for d in self.data]
        return [d.embedding for d in self.data]


class VLLMEmbedding(RemoteEmbedder):
    """``api_type: vllm`` — a server addressed by its exact embeddings URL
    (``http://host:8000/v1/embeddings``). The resource's ``timeout:``,
    ``retry:`` and ``embed_batch_size`` apply to each request."""

    __slots__ = ["config", "default_headers"]

    def __init__(self, config: EmbeddingConfig) -> None:
        """Initialize the VLLM embedding client with the provided configuration."""
        if not config.base_url:
            raise ValueError("base_url is required in the configuration")
        if not config.dimensions or config.dimensions <= 0:
            raise ValueError("dimensions must be a positive integer")

        self.config = config
        self._transport(config)

        # Set up default headers
        self.default_headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            self.default_headers["Authorization"] = f"Bearer {self.config.api_key}"

    async def run(self, texts: Union[str, List[str]], **kwargs: Any) -> Dict[str, Any]:
        """Generate embeddings for the given texts.

        Args:
            texts: Single text string or list of text strings to embed
            **kwargs: ``timeout`` (seconds) overrides the resource's for this call.

        Returns:
            ``{"embeddings": [[float, ...], ...], "usage": {...}}``: the vectors in input
            order, and the ``prompt_tokens``/``total_tokens`` the server reported, summed,
            with ``requests``.
        """
        # Handle single string input
        if isinstance(texts, str):
            texts = [texts]

        if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
            raise ValueError("Input must be a string or list of strings")
        timeout = kwargs.get("timeout", self._timeout)
        return await self._batches(texts, lambda b: self._post(b, timeout))

    async def _post(
        self, texts: List[str], timeout: float
    ) -> Tuple[List[List[float]], Dict[str, Any]]:
        """One request: the vectors of *texts*, in order, and the usage it reported."""
        try:
            payload = json.dumps({"model": self.config.model, "input": texts})
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    self.config.base_url,
                    headers=self.default_headers,
                    data=payload,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as response:
                    response.raise_for_status()
                    result = await response.json()
                    try:
                        embedding_response = EmbeddingResponse.model_validate(result)
                    except ValueError as e:  # a reply that is not embeddings: `invalid`
                        bad = ParserError("not an embeddings reply", str(result)[:500], "json", e)
                        raise ValueError(f"Invalid response format: {e}") from bad
                    return embedding_response.embeddings(), embedding_response.usage.model_dump()
        except asyncio.TimeoutError as e:
            raise TimeoutError("Request timed out") from e
        except ClientError as e:
            if isinstance(e, ClientResponseError) and e.status >= 400:
                # the server answered: its status is the failure's type (401 denied,
                # 429 limit, 5xx transport...), and the retry reads it too
                raise
            raise ConnectionError(f"Failed to connect to VLLM server: {str(e)}") from e

    def get_output_dim(self) -> int:
        r"""The configured ``dimensions`` (validated positive in ``__init__``).

        It returned ``self.output_dim``, an attribute nothing set — every
        call raised ``AttributeError``.
        """
        return self.config.dimensions


import numpy as np


def cosine_similarity_search(
    query_emb: List[float], embs: List[List[float]]
) -> List[Tuple[int, float]]:
    """
    Calculate cosine similarity between a query embedding and a list of embeddings.

    Args:
        query_emb (List[float]): Query embedding vector
        embs (List[List[float]]): List of embedding vectors to compare against

    Returns:
        List[Tuple[int, float]]: List of tuples containing (index, similarity_score)
                                sorted by similarity score in descending order
    """
    # Convert inputs to numpy arrays for efficient computation
    query = np.array(query_emb)
    embeddings = np.array(embs)

    # Normalize the vectors
    query_norm = query / np.linalg.norm(query)
    embeddings_norm = embeddings / np.linalg.norm(embeddings, axis=1)[:, np.newaxis]

    # Calculate cosine similarity
    similarities = np.dot(embeddings_norm, query_norm)

    # Create list of (index, similarity) tuples
    results = [(idx, float(score)) for idx, score in enumerate(similarities)]

    # Sort by similarity score in descending order
    results.sort(key=lambda x: x[1], reverse=True)

    return results
