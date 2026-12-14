"""Cache resource plugin for ResourceHub: the ``cache:`` category.

Auto-registers the cache config class and factory handler with operonx.
"""

from operonx.core.registry import REGISTRY
from operonx.providers.cache import CacheConfig, create_cache

_registered = False


def register():
    """Register the cache config class and factory handler."""
    global _registered
    if _registered:
        return

    REGISTRY.register(CacheConfig, create_cache)
    _registered = True


def is_registered() -> bool:
    """Check if plugin has been registered."""
    return _registered


# Auto-register on import
register()
