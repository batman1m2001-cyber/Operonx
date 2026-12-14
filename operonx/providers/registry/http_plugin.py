"""HTTP resource plugin for ResourceHub: the ``http:`` category.

Auto-registers the HTTP config class and factory handler with operonx.
"""

from operonx.core.registry import REGISTRY
from operonx.providers.http import HttpConfig, create_http

_registered = False


def register():
    """Register the HTTP config class and factory handler."""
    global _registered
    if _registered:
        return

    REGISTRY.register(HttpConfig, create_http)
    _registered = True


def is_registered() -> bool:
    """Check if plugin has been registered."""
    return _registered


# Auto-register on import
register()
