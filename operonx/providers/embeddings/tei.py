from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Tuple, Union

import aiohttp
from aiohttp.client_exceptions import ClientError, ClientResponseError

from operonx.core.exceptions import ParserError
from operonx.providers.embeddings.base import RemoteEmbedder
from operonx.providers.embeddings.config import EmbeddingConfig


class TEIEmbedding(RemoteEmbedder):
    r"""Text Embedding Inference (TEI) client for generating embeddings via Hugging Face's serving framework.

    This class provides an interface to generate text embeddings using TEI servers, which can serve various
    embedding models deployed through Hugging Face's Text Embedding Inference framework.

    Args:
        config (EmbeddingConfig): Configuration object containing:
            - base_url: URL of the TEI server endpoint
            - api_key: Authentication token for the TEI service
            - api_type: Type of embedding model being served
            - dimensions: Output dimension of the embedding vectors
            - timeout, retry, embed_batch_size: applied to each request
    """

    __slots__ = ["config", "default_headers"]

    def __init__(self, config: EmbeddingConfig) -> None:
        """Initialize the TEI embedding client with the provided configuration."""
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
            Dict of List of embedding vectors, where each vector is a list of floats

        Raises:
            TEIConnectionError: If the connection to the TEI server fails
            TEIResponseError: If the response format is invalid
            ValueError: If the input format is invalid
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
        """One request: the vectors of *texts*, in order (TEI reports no usage)."""
        try:
            payload = json.dumps({"inputs": texts})

            async with aiohttp.ClientSession() as session:
                async with session.post(
                    self.config.base_url,
                    headers=self.default_headers,
                    data=payload,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as response:
                    response.raise_for_status()
                    result = await response.json()
        except asyncio.TimeoutError as e:
            raise TimeoutError("Request timed out") from e
        except ClientError as e:
            if isinstance(e, ClientResponseError) and e.status >= 400:
                # the server answered: its status is the failure's type (401 denied,
                # 429 limit, 5xx transport...), and the retry reads it too
                raise
            raise ConnectionError(f"Failed to connect to TEI server: {str(e)}") from e

        try:
            if not isinstance(result, list):
                raise ValueError("Expected list response from API")

            # Validate and convert embeddings
            embeddings = []
            for embedding in result:
                if not isinstance(embedding, list):
                    raise ValueError("Invalid embedding format in response")
                # embeddings.append([float(x) for x in embedding])
                embeddings.append(embedding)
            return embeddings, {}
        except (json.JSONDecodeError, ValueError) as e:
            # a reply that is not embeddings: its failure type is `invalid`
            bad = ParserError("not a list of embeddings", str(result)[:500], "json", e)
            raise ValueError(f"Invalid response format: {str(e)}") from bad

    def get_output_dim(self) -> int:
        r"""The configured ``dimensions`` (validated positive in ``__init__``); it
        read ``self.output_dim``, which nothing set."""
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
