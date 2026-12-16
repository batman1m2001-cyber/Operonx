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
    one ``put`` was given, else the key's extension's, else what the first bytes are. A
    ``list`` opens no file: its refs' ``type`` is the key's extension's, ``None`` without
    one. Files are read and written in a worker thread.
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

    @staticmethod
    def _listed(key: str, size: int) -> Dict[str, Any]:
        """A ref as a list gives it, without opening the file: the type by the key's name."""
        return {"key": key, "size": size, "type": mimetypes.guess_type(key)[0]}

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

    def _list(self, prefix: str, delimiter: Optional[str] = None) -> Dict[str, List[Any]]:
        prefix = prefix or ""
        if not self.root.is_dir():
            return {"refs": [], "prefixes": []}
        if delimiter == "/":
            return self._list_level(prefix)
        refs: List[Dict[str, Any]] = []
        prefixes: set = set()
        for path in sorted(self.root.rglob("*")):
            if not path.is_file() or path.name.startswith(_PART):
                continue
            key = path.relative_to(self.root).as_posix()
            if not key.startswith(prefix):
                continue
            cut = key.find(delimiter, len(prefix)) if delimiter else -1
            if cut >= 0:
                prefixes.add(key[: cut + len(delimiter)])
            else:
                refs.append(self._listed(key, path.stat().st_size))
        return {"refs": refs, "prefixes": sorted(prefixes)}

    def _list_level(self, prefix: str) -> Dict[str, List[Any]]:
        """``delimiter="/"``: one folder's entries, read without walking below it."""
        folder, _, start = prefix.rpartition("/")
        try:
            where = self._path(folder) if folder else self.root
        except PermissionError:
            return {"refs": [], "prefixes": []}
        if not where.is_dir():
            return {"refs": [], "prefixes": []}
        refs, prefixes = [], []
        head = f"{folder}/" if folder else ""
        with os.scandir(where) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                if not entry.name.startswith(start) or entry.name.startswith(_PART):
                    continue
                if entry.is_dir():
                    prefixes.append(f"{head}{entry.name}/")
                elif entry.is_file():
                    refs.append(self._listed(head + entry.name, entry.stat().st_size))
        return {"refs": refs, "prefixes": prefixes}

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
        return (await self.listing(prefix))["refs"]

    async def listing(self, prefix: str = "", delimiter: Optional[str] = None) -> Dict[str, Any]:
        """``{"refs", "prefixes"}``: the ref of every blob whose key starts with ``prefix``, by
        key. With a ``delimiter`` (``"/"``), a key with one after the prefix is not listed: the
        part of it up to and with that delimiter is one of ``prefixes`` (a folder), as S3 has
        it; ``"/"`` reads one folder and nothing below it. No file is opened."""
        return await asyncio.to_thread(self._list, prefix, delimiter)

    async def drop(self, key: str) -> bool:
        """Let ``key`` go; whether it was there."""
        return await asyncio.to_thread(self._drop, key)
