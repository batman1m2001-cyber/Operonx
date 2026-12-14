"""Factory for the backends of a ``store:`` resource.

This is where a backend is registered: one branch per ``api_type``, its module
imported only when a resource names it.
"""

from typing import Any

from operonx.providers.stores.config import StoreConfig, StoreType


def create_store(config: StoreConfig) -> Any:
    """The backend a ``store:`` resource names.

    Raises:
        NotImplementedError: For a backend of 2.0 that is not built yet.
        ValueError: For an ``api_type`` that is not a store backend.
    """
    if config.api_type == StoreType.SQLITE:
        from operonx.providers.stores.sqlite import SqliteStore

        return SqliteStore(config)
    if config.api_type in (StoreType.POSTGRES, StoreType.CLICKHOUSE):
        raise NotImplementedError(
            f"Store backend '{config.api_type.value}' is not built yet. Available today: "
            f"{StoreType.SQLITE.value}."
        )
    raise ValueError(f"Unsupported store backend: {config.api_type}")
