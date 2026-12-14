"""The backends of a ``store:<name>`` resource: where a project's own records are kept.

A store is declared in the project's code (``operonx.stores.Store``) and its operations
run on the backend its resource names. Built: ``sqlite``.
"""

from operonx.providers.stores.config import StoreConfig, StoreType
from operonx.providers.stores.factory import create_store

__all__ = ["StoreConfig", "StoreType", "create_store"]
