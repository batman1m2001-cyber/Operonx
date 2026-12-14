"""The ``vector:`` category (1.57: ``vector_store``): registered from :data:`operonx.providers.registry.CATEGORIES`.

A 1.x import path, kept: ``register()`` and ``is_registered()`` as before.
"""

from operonx.providers.registry import plugin

register, is_registered = plugin("vector")
register()
_registered = True
