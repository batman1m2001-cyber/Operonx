"""Queue resource plugin for ResourceHub: the ``queue:`` category.

Auto-registers the queue config class and factory handler with operonx.
"""

from operonx.core.registry import REGISTRY
from operonx.providers.queue import QueueConfig, create_queue

_registered = False


def register():
    """Register the queue config class and factory handler."""
    global _registered
    if _registered:
        return

    REGISTRY.register(QueueConfig, create_queue)
    _registered = True


def is_registered() -> bool:
    """Check if plugin has been registered."""
    return _registered


# Auto-register on import
register()
