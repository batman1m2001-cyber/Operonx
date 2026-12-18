"""Factory for the backends of a ``store:`` resource.

This is where a backend is registered: one branch per ``api_type``, its module
imported only when a resource names it.
"""

from typing import Any

from operonx.providers.stores.config import StoreConfig, StoreType


def create_store(config: StoreConfig) -> Any:
    """The backend a ``store:`` resource names.

    Raises:
        ValueError: For an ``api_type`` that is not a store backend, or a backend's
            missing location (``path:``, ``dsn:``).
    """
    if config.api_type == StoreType.SQLITE:
        from operonx.providers.stores.sqlite import SqliteStore

        return SqliteStore(config)
    if config.api_type == StoreType.POSTGRES:
        from operonx.providers.stores.postgres import PostgresStore

        return PostgresStore(config)
    if config.api_type == StoreType.REDIS:
        from operonx.providers.stores.redis import RedisStore

        return RedisStore(config)
    raise ValueError(f"Unsupported store backend: {config.api_type}")
