"""Cache resource configuration (``cache:<name>``)."""

from enum import Enum
from typing import ClassVar, Optional

from operonx.core.utils import YamlModel


class CacheType(Enum):
    """The backends a ``cache:`` resource can name. ``memory`` is built; ``redis`` is the
    backend of 2.0 still to come (``docs/V2_BLOCK_CONTRACTS.md``, ``cache``)."""

    MEMORY = "memory"
    REDIS = "redis"


class CacheConfig(YamlModel):
    """A place for values that may be lost and have a time to live: ``cache:main``.

    ::

        cache:main:
          api_type: memory
          ttl: 3600

    Attributes:
        api_type: Which backend to build.
        ttl: Seconds a value set with no ``ttl`` of its own lives; ``None``: until it is
            dropped or the process ends.
    """

    _category: ClassVar[str] = "cache"

    api_type: CacheType = CacheType.MEMORY
    ttl: Optional[float] = None
