"""Queue resource configuration (``queue:<name>``)."""

from enum import Enum
from typing import ClassVar, Optional

from operonx.core.utils import YamlModel


class QueueType(Enum):
    """The backends a ``queue:`` resource can name. ``memory`` and ``sqlite`` are built;
    ``postgres`` and ``redis`` are the backends of 2.0 still to come
    (``docs/V2_BLOCK_CONTRACTS.md``, ``queue``)."""

    MEMORY = "memory"
    SQLITE = "sqlite"
    POSTGRES = "postgres"
    REDIS = "redis"


class QueueConfig(YamlModel):
    """Where messages wait for whoever takes them: ``queue:main`` in ``resources.yaml``.

    ::

        queue:main:
          api_type: sqlite        # every process on the host shares it
          path: data/queue.db

    Attributes:
        api_type: Which backend to build. ``memory`` lives in one process; ``sqlite`` in a
            file every process of the host can open.
        path: sqlite only: the database file. Its folder is made when it is opened.
        timeout: sqlite only: seconds a publish or a take waits for a lock another process
            holds, before it fails with type ``timeout``.
    """

    _category: ClassVar[str] = "queue"

    api_type: QueueType = QueueType.MEMORY
    path: Optional[str] = None
    timeout: float = 30.0
