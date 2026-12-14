"""The ``keycloak:`` and ``oauth2:`` categories: registered from :data:`operonx.providers.registry.CATEGORIES`.

A 1.x import path, kept: ``register()`` and ``is_registered()`` as before.
"""

from operonx.providers.registry import plugin

register, is_registered = plugin("keycloak", "oauth2")
register()
_registered = True
