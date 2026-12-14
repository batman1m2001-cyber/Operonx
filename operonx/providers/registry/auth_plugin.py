"""The ``auth:`` category, and its 1.57 names ``keycloak:`` and ``oauth2:``: registered from
:data:`operonx.providers.registry.CATEGORIES`.

A 1.x import path, kept: ``register()`` and ``is_registered()`` as before.
"""

from operonx.providers.registry import plugin

register, is_registered = plugin("auth", "keycloak", "oauth2")
register()
_registered = True
