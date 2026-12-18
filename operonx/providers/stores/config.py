"""Store resource configuration (``store:<name>``)."""

from enum import Enum
from typing import ClassVar, Optional, Tuple

from operonx.core.utils import YamlModel


class StoreType(Enum):
    """The backends a ``store:`` resource can name (``docs/V2_BLOCK_CONTRACTS.md``,
    ``store``). ClickHouse is a trace sink (``trace_clickhouse``), not a store."""

    SQLITE = "sqlite"
    POSTGRES = "postgres"
    REDIS = "redis"


class StoreConfig(YamlModel):
    """Where a project's own records are kept: ``store:main`` in ``resources.yaml``.

    Connection config only, as every resource: the SQL is in the store's operations
    (``@LEDGER.reads`` / ``@LEDGER.writes``), never here.

    Attributes:
        api_type: Which backend to build.
        path: sqlite only: the database file, read from the resources file's folder when it
            is relative. Its folder is made on the first write.
        dsn: postgres and redis: the database's DSN, ``${PG_DSN}``; for redis
            ``redis[s]://[:password@]host:port[,host:port...][/db]``. Read when the first
            handle opens, so a project whose tests never open the store needs none.
        timeout: seconds an operation waits. sqlite: for a lock another one holds, then it
            fails with type ``timeout``. postgres: for a connection, then it fails with type
            ``transport``. redis: for a connection (``transport``) and for each reply
            (``timeout``).
        cluster: redis only: the DSN's hosts are seeds of a redis cluster (one seed is
            enough, so it cannot be read from the DSN).
    """

    _category: ClassVar[str] = "store"
    #: Read from the resources file's folder when relative (``ResourceHub``).
    _file_fields: ClassVar[Tuple[str, ...]] = ("path",)

    api_type: StoreType = StoreType.SQLITE
    path: Optional[str] = None
    dsn: Optional[str] = None
    timeout: float = 30.0
    cluster: bool = False
