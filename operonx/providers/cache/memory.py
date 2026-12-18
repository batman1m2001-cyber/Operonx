"""The memory backend of a ``cache:`` resource: a dict in the process."""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional, Tuple

from operonx.providers.cache.config import CacheConfig

__all__ = ["MemoryCache"]

#: What ``get`` gives for a key that is not there.
_MISS: Tuple[Any, bool] = (None, False)


class MemoryCache:
    """Values by key in this process, each with the time it stops living.

    A value past its time is a miss, and is let go when it is read. Every worker
    process has its own: a value set in one is not seen by another. Safe from any thread.
    """

    __slots__ = ("config", "_values", "_lock")

    def __init__(self, config: CacheConfig):
        self.config = config
        self._values: Dict[str, Tuple[Any, Optional[float]]] = {}
        self._lock = threading.Lock()

    async def get(self, key: str) -> Tuple[Any, bool]:
        """``(value, hit)``; ``(None, False)`` for a miss."""
        with self._lock:
            found = self._values.get(key)
            if found is None:
                return _MISS
            value, until = found
            if until is not None and time.monotonic() >= until:
                del self._values[key]
                return _MISS
            return value, True

    async def set(self, key: str, value: Any, ttl: Optional[float] = None) -> bool:
        """Keep ``value`` under ``key`` for ``ttl`` seconds (the resource's when ``None``)."""
        ttl = self.config.ttl if ttl is None else ttl
        until = None if ttl is None else time.monotonic() + float(ttl)
        with self._lock:
            self._values[key] = (value, until)
        return True

    async def drop(self, key: str) -> bool:
        """Let ``key`` go; whether a living value was there."""
        with self._lock:
            found = self._values.pop(key, None)
        if found is None:
            return False
        until = found[1]
        return until is None or time.monotonic() < until
