from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, Union


class BaseEmbedder(ABC):
    r"""Abstract base class for text embedding functionalities."""

    __slots__ = []  # Abstract base class with no instance attributes

    @abstractmethod
    async def run(self, texts: Union[str, List[str]], **kwargs: Any) -> Dict[str, Any]:
        """
        Abstract method for embedding a list of text strings into a list of numerical vectors.

        Parameters:
            texts (list[str]): A list of text strings to be embedded.
            **kwargs (Any): Extra kwargs passed to the embedding API.

        Returns:
            Dict: A dict["embeddings"] contains the list that represents the
                generated embedding as a list of floating-point numbers.
        """
        pass

    def run_sync(self, texts: Union[str, List[str]], **kwargs: Any) -> Dict[str, Any]:
        """
        Synchronous wrapper for the run method.

        This method allows calling the async run method from synchronous code
        by creating a new event loop or using the existing one.

        Parameters:
            texts (list[str]): A list of text strings to be embedded.
            **kwargs (Any): Extra kwargs passed to the embedding API.

        Returns:
            Dict: A dict["embeddings"] contains the list that represents the
                generated embedding as a list of floating-point numbers.
        """
        import asyncio

        try:
            # Try to get the current event loop
            loop = asyncio.get_event_loop()
            if loop.is_running():
                # If loop is already running, we need to create a new thread
                import concurrent.futures

                with concurrent.futures.ThreadPoolExecutor() as executor:
                    future = executor.submit(asyncio.run, self.run(texts, **kwargs))
                    return future.result()
            else:
                # Loop exists but not running, use it
                return loop.run_until_complete(self.run(texts, **kwargs))
        except RuntimeError:
            # No event loop exists, create one
            return asyncio.run(self.run(texts, **kwargs))

    @abstractmethod
    def get_output_dim(self) -> int:
        r"""Returns the output dimension of the embeddings.

        Returns:
            int: The dimensionality of the embeddings for the current model.
        """
        pass


class RemoteEmbedder(BaseEmbedder):
    """An embedder that calls a server: the resource's ``timeout:``, ``retry:``
    and ``embed_batch_size`` read once, the same way on every such backend.

    :meth:`_batches` sends a long list in requests of ``embed_batch_size``
    texts, each one retried on its own under the resource's ``retry:``
    (``TRANSIENT`` errors only), so a 503 on the fifth batch does not send the
    first four again. The SDK or client underneath retries nothing itself.
    """

    __slots__ = ["_timeout", "_retry", "_batch", "_label"]

    def _transport(self, config: Any, *, batch: Optional[int] = None) -> None:
        """Read the resource's transport keys; *batch* is the backend's own
        default size when ``embed_batch_size`` is unset (None: one request)."""
        from operonx.core.policy import resource_retry
        from operonx.providers.embeddings.config import RETRY_DEFAULTS

        self._timeout = config.timeout
        self._retry = resource_retry(config, **RETRY_DEFAULTS)
        self._batch = config.embed_batch_size or batch
        self._label = f"embed {config.model or config.api_type.value}"

    async def _batches(
        self,
        texts: List[str],
        send: Callable[[List[str]], Awaitable[Tuple[List[Any], Dict[str, Any]]]],
    ) -> Dict[str, Any]:
        """``send(batch)`` for each batch of *texts*, retried; it gives the batch's rows
        and the usage its answer reported (``{}`` when it says none).

        Returns ``{"embeddings": rows in order, "usage": {...}}``: the reported usage
        summed over the answered requests, with ``requests``, how many answered (a
        failed attempt is not one). A failure after some answers carries that
        ``usage`` on its error (``op_outputs``), as an llm block's does."""
        from operonx.core.policy import retry_call

        size = self._batch or max(len(texts), 1)
        rows: List[Any] = []
        usage: Dict[str, Any] = {"requests": 0}
        for i in range(0, len(texts), size):
            batch = texts[i : i + size]
            try:
                got, said = await retry_call(lambda: send(batch), self._retry, label=self._label)
            except Exception as exc:
                if usage["requests"]:
                    try:
                        exc.op_outputs = {"usage": usage}
                    except Exception:  # pragma: no cover - an error that takes no attribute
                        pass
                raise
            rows.extend(got)
            usage["requests"] += 1
            for key, value in (said or {}).items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    usage[key] = usage.get(key, 0) + value
        return {"embeddings": rows, "usage": usage}
