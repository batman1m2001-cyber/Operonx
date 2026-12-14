"""The backends of a ``blob:<name>`` resource: bytes kept by key.

Its block is :class:`operonx.providers.ops.blob.BlobOp`. Built: ``local`` (a folder); ``s3``
is named and not built yet. Not ``operonx.core.media_store``, which keeps a trace's media by
the hash of its bytes: a blob is kept by the key its block gives.
"""

from typing import Any

from operonx.providers.blob.config import BlobConfig, BlobType

__all__ = ["BlobConfig", "BlobType", "create_blob"]


def create_blob(config: BlobConfig) -> Any:
    """The backend a ``blob:`` resource names.

    Raises:
        NotImplementedError: For a backend of 2.0 that is not built yet.
        ValueError: For an ``api_type`` that is not a blob backend.
    """
    if config.api_type == BlobType.LOCAL:
        from operonx.providers.blob.local import LocalBlob

        return LocalBlob(config)
    if config.api_type == BlobType.S3:
        raise NotImplementedError(
            f"Blob backend '{config.api_type.value}' is not built yet. Available today: "
            f"{BlobType.LOCAL.value}."
        )
    raise ValueError(f"Unsupported blob backend: {config.api_type}")
