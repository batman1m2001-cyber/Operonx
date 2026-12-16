"""Store resource configuration (``store:<name>``)."""

from enum import Enum
from typing import ClassVar, Optional, Tuple

from operonx.core.utils import YamlModel


class StoreType(Enum):
    """The backends a ``store:`` resource can name. Only ``sqlite`` is built; the others are
    the backends of 2.0 still to come (``docs/V2_BLOCK_CONTRACTS.md``, ``store``)."""

    SQLITE = "sqlite"
    POSTGRES = "postgres"
    CLICKHOUSE = "clickhouse"


class StoreConfig(YamlModel):
    """Where a project's own records are kept: ``store:main`` in ``resources.yaml``.

    Connection config only, as every resource: the SQL is in the store's operations
    (``@LEDGER.reads`` / ``@LEDGER.writes``), never here.

    Attributes:
        api_type: Which backend to build.
        path: sqlite only: the database file, read from the resources file's folder when it
            is relative. Its folder is made on the first write.
        timeout: sqlite only: seconds an operation waits for a lock another one holds,
            before it fails with type ``timeout``.
    """

    _category: ClassVar[str] = "store"
    #: Read from the resources file's folder when relative (``ResourceHub``).
    _file_fields: ClassVar[Tuple[str, ...]] = ("path",)

    api_type: StoreType = StoreType.SQLITE
    path: Optional[str] = None
    timeout: float = 30.0
