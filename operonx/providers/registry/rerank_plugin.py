"""The ``rerank:`` category (1.57: ``reranking``): registered from :data:`operonx.providers.registry.CATEGORIES`.

A 1.x import path, kept: ``register()`` and ``is_registered()`` as before.
"""

from operonx.providers.registry import plugin

register, is_registered = plugin("rerank")
register()
_registered = True
