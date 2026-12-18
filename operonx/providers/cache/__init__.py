"""The backends of a ``cache:<name>`` resource: values that may be lost, with a time to live.

Its block is :class:`operonx.providers.ops.cache.CacheOp`. Built: ``memory``; ``redis`` is
named and not built yet.
"""

from typing import Any

from operonx.providers.cache.config import CacheConfig, CacheType

__all__ = ["CacheConfig", "CacheType", "create_cache"]


def create_cache(config: CacheConfig) -> Any:
    """The backend a ``cache:`` resource names.

    Raises:
        NotImplementedError: For a backend of 2.0 that is not built yet.
        ValueError: For an ``api_type`` that is not a cache backend.
    """
    if config.api_type == CacheType.MEMORY:
        from operonx.providers.cache.memory import MemoryCache

        return MemoryCache(config)
    if config.api_type == CacheType.REDIS:
        raise NotImplementedError(
            f"Cache backend '{config.api_type.value}' is not built yet. Available today: "
            f"{CacheType.MEMORY.value}."
        )
    raise ValueError(f"Unsupported cache backend: {config.api_type}")
