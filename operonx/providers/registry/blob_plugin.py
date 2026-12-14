"""Blob resource plugin for ResourceHub: the ``blob:`` category.

Auto-registers the blob config class and factory handler with operonx.
"""

from operonx.core.registry import REGISTRY
from operonx.providers.blob import BlobConfig, create_blob

_registered = False


def register():
    """Register the blob config class and factory handler."""
    global _registered
    if _registered:
        return

    REGISTRY.register(BlobConfig, create_blob)
    _registered = True


def is_registered() -> bool:
    """Check if plugin has been registered."""
    return _registered


# Auto-register on import
register()
