"""Blob resource configuration (``blob:<name>``)."""

from enum import Enum
from typing import ClassVar, Optional, Tuple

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
            folder is made on the first ``put``. A relative root is read from the resources
            file's folder, as a store's ``path`` is, not from the working directory.
    """

    _category: ClassVar[str] = "blob"
    _file_fields: ClassVar[Tuple[str, ...]] = ("root",)

    api_type: BlobType = BlobType.LOCAL
    root: Optional[str] = None
