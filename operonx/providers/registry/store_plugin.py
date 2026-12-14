"""Store resource plugin for ResourceHub: the ``store:`` category.

Auto-registers the store config class and factory handler with operonx.
"""

from operonx.core.registry import REGISTRY
from operonx.providers.stores.config import StoreConfig
from operonx.providers.stores.factory import create_store

_registered = False


def register():
    """Register the store config class and factory handler."""
    global _registered
    if _registered:
        return

    REGISTRY.register(StoreConfig, create_store)
    _registered = True


def is_registered() -> bool:
    """Check if plugin has been registered."""
    return _registered


# Auto-register on import
register()
