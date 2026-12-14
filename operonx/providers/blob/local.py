"""The local backend of a ``blob:`` resource: a folder."""

from __future__ import annotations

import asyncio
import mimetypes
import os
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional

from operonx.core.media_store import OCTET, detect_media
from operonx.providers.blob.config import BlobConfig

__all__ = ["LocalBlob"]

#: How a file being written is named until it is whole: never listed, never read.
_PART = ".part-"


def _type_of(key: str, head: bytes) -> str:
    """A blob's type: its key's extension says it, else its first bytes do."""
    guessed = mimetypes.guess_type(key)[0]
    return guessed or detect_media(head).mime or OCTET


class LocalBlob:
    """Blobs as files below one folder: the key ``2026/11/a.jpg`` is ``<root>/2026/11/a.jpg``.

    A key is a relative path with ``/``; one that leaves the folder (``../x``, ``/etc/x``)
    is refused with ``PermissionError`` (type ``denied``). A blob is written to a part file
    and moved into place, so a reader never sees half of one. A missing key is
    ``FileNotFoundError`` (``not_found``). The folder keeps no type: a ref's ``type`` is the
    one ``put`` was given, else the key's extension's, else what the first bytes are.
    Files are read and written in a worker thread.
    """

    __slots__ = ("config", "root")

    def __init__(self, config: BlobConfig):
        if not config.root:
            raise ValueError("a local blob needs root: in its resource (the folder)")
        self.config = config
        self.root = Path(config.root)

    def _path(self, key: str) -> Path:
        parts = PurePosixPath(str(key or "")).parts
        if not parts or parts[0] == "/" or ".." in parts or "\\" in str(key) or ":" in str(key):
            raise PermissionError(f"blob key {key!r} is not a path inside {self.root}")
        return self.root.joinpath(*parts)

    def _ref(self, key: str, path: Path, size: int, kind: Optional[str] = None) -> Dict[str, Any]:
        if kind is None:
            with path.open("rb") as fh:
                kind = _type_of(key, fh.read(64))
        return {"key": key, "size": size, "type": kind}

    # -- in a worker thread ----------------------------------------------

    def _put(
        self, key: str, data: Optional[bytes], source: Optional[str], kind: Optional[str]
    ) -> Dict[str, Any]:
        path = self._path(key)
        if (data is None) == (source is None):
            raise ValueError(f"blob put {key!r}: give data or path, one of the two")
        raw = bytes(data) if data is not None else Path(source).read_bytes()
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(f"{_PART}{uuid.uuid4().hex}")
        part.write_bytes(raw)
        os.replace(part, path)
        return {"key": key, "size": len(raw), "type": kind or _type_of(key, raw[:64])}

    def _get(self, key: str) -> bytes:
        path = self._path(key)
        if not path.is_file():
            raise FileNotFoundError(f"blob {key!r} is not in {self.root}")
        return path.read_bytes()

    def _list(self, prefix: str) -> List[Dict[str, Any]]:
        if not self.root.is_dir():
            return []
        refs = []
        for path in sorted(self.root.rglob("*")):
            if not path.is_file() or path.name.startswith(_PART):
                continue
            key = path.relative_to(self.root).as_posix()
            if key.startswith(prefix or ""):
                refs.append(self._ref(key, path, path.stat().st_size))
        return refs

    def _drop(self, key: str) -> bool:
        path = self._path(key)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        return True

    # -- what the block calls --------------------------------------------

    async def put(
        self,
        key: str,
        data: Optional[bytes] = None,
        path: Optional[str] = None,
        content_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Keep ``data`` (or the file at ``path``) under ``key``; its ref."""
        return await asyncio.to_thread(self._put, key, data, path, content_type)

    async def get(self, key: str) -> bytes:
        """The bytes kept under ``key``."""
        return await asyncio.to_thread(self._get, key)

    async def list(self, prefix: str = "") -> List[Dict[str, Any]]:
        """The ref of every blob whose key starts with ``prefix``, by key."""
        return await asyncio.to_thread(self._list, prefix)

    async def drop(self, key: str) -> bool:
        """Let ``key`` go; whether it was there."""
        return await asyncio.to_thread(self._drop, key)
