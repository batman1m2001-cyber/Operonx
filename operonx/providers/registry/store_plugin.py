"""The ``store:`` category: registered from :data:`operonx.providers.registry.CATEGORIES`.

A 1.x import path, kept: ``register()`` and ``is_registered()`` as before.
"""

from operonx.providers.registry import plugin

register, is_registered = plugin("store")
register()
_registered = True
