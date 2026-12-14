"""Blob resource configuration (``blob:<name>``)."""

from enum import Enum
from typing import ClassVar, Optional

from operonx.core.utils import YamlModel


class BlobType(Enum):
    """The backends a ``blob:`` resource can name. ``local`` is built; ``s3`` is the backend
    of 2.0 still to come (``docs/V2_BLOCK_CONTRACTS.md``, ``blob``)."""

    LOCAL = "local"
    S3 = "s3"


class BlobConfig(YamlModel):
    """Where bytes are kept by key: a file, a recording, an export. ``blob:proofs``.

    ::

        blob:proofs:
          api_type: local
          root: data/proofs

    Attributes:
        api_type: Which backend to build.
        root: local only: the folder; a key is a path below it (``2026/11/a.jpg``). The
            folder is made on the first ``put``.
    """

    _category: ClassVar[str] = "blob"

    api_type: BlobType = BlobType.LOCAL
    root: Optional[str] = None
