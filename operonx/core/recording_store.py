"""Recordings: one long audio file, read back a named part at a time.

A trace that keeps the audio of every step keeps a long recording twice.
Instead an op returns a :class:`~operonx.core.media.Clip`, and the trace
holds only its names::

    {"$clip": "<recording id>", "part": "<part name>", "mime": "audio/wav", "duration_s": 1.5}

The recording may not exist yet when the op runs. Whoever makes it — another
process, later — calls :meth:`RecordingStore.save` with the file and where
each part lies in it, and :meth:`RecordingStore.read` gives a part back as
WAV, sample for sample::

    store.save("call-1", flac, {
        "turn-1": Part(channel=0, segments=[(0, 16000), (24000, 8000)]),
        "reply-1": wav_bytes,          # kept whole, as a blob of its own
    })
    wav = store.read("call-1", "turn-1")

A :class:`RecordingStore` keeps the index (id → the file's blob and its
parts); the bytes go to a :class:`~operonx.core.media_store.MediaStore`.
Another backend implements :meth:`~RecordingStore.put`,
:meth:`~RecordingStore.get` and :meth:`~RecordingStore.blobs`; references in
traces do not change with it. :class:`LocalRecordingStore` is a directory;
ClickHouse's is in :mod:`operonx.telemetry.runs.clickhouse`.

Saving needs only the stdlib. Reading decodes with ``soundfile`` (the
``audio`` extra), imported on the first read.
"""

from __future__ import annotations

import hashlib
import io
import json
import operator
import os
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple, Union

from operonx.core.media_store import (
    _BYTES,
    _HEX64,
    LocalMediaStore,
    MediaInfo,
    MediaStore,
    detect_media,
)

__all__ = [
    "LocalRecordingStore",
    "Part",
    "PartNotFound",
    "Recording",
    "RecordingCorrupt",
    "RecordingError",
    "RecordingNotFound",
    "RecordingStore",
]

#: What a recording, or a part kept whole, may be: lossless, and decodable.
_LOSSLESS = ("audio/flac", "audio/wav")


class RecordingError(Exception):
    """A part could not be read. ``recording`` and ``part`` say which."""

    def __init__(self, message: str, recording: str, part: Optional[str] = None):
        super().__init__(message)
        self.recording = recording
        self.part = part


class RecordingNotFound(RecordingError):
    """The store has no such recording: not saved yet, or expired."""


class PartNotFound(RecordingError):
    """The recording is there and names no such part."""


class RecordingCorrupt(RecordingError):
    """The recording and part are named, and their audio cannot be had: a
    blob is missing or altered, or the index does not fit it."""


@dataclass(frozen=True)
class Part:
    """Where a part's audio is: ``segments`` — ``(first sample, how many)``,
    joined in order — of one ``channel`` (from 0) of the recording; or
    ``sha``, a blob holding the part whole."""

    channel: Optional[int] = None
    segments: Tuple[Tuple[int, int], ...] = ()
    sha: Optional[str] = None

    def __post_init__(self) -> None:
        if self.sha is not None:
            if self.channel is not None or self.segments:
                raise ValueError("a part is a channel and segments, or a sha, not both")
            if not isinstance(self.sha, str) or not _HEX64.match(self.sha):
                raise ValueError(f"part sha {self.sha!r} is not a SHA-256 hex digest")
            return
        if self.channel is None or not self.segments:
            raise ValueError("a part needs a channel and at least one segment, or a sha")
        channel = operator.index(self.channel)
        segments = tuple((operator.index(s), operator.index(n)) for s, n in self.segments)
        if channel < 0:
            raise ValueError(f"part channel is {channel}; must be >= 0")
        for start, count in segments:
            if start < 0 or count <= 0:
                raise ValueError(f"part segment [{start}, {count}]: start >= 0 and count > 0")
        object.__setattr__(self, "channel", channel)
        object.__setattr__(self, "segments", segments)

    def as_dict(self) -> Dict[str, Any]:
        if self.sha is not None:
            return {"sha": self.sha}
        return {"channel": self.channel, "segments": [list(s) for s in self.segments]}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Part":
        return cls(d.get("channel"), tuple(d.get("segments") or ()), d.get("sha"))


@dataclass(frozen=True)
class Recording:
    """A recording as its store keeps it: the file's blob, and its parts."""

    id: str
    sha: str
    parts: Dict[str, Part] = field(default_factory=dict)

    def blobs(self) -> List[str]:
        """Every blob it needs: the file, then the parts kept whole."""
        return list(dict.fromkeys([self.sha, *(p.sha for p in self.parts.values() if p.sha)]))

    def index(self) -> str:
        """The parts as JSON text, which is what a store writes down."""
        return json.dumps(
            {"parts": {name: p.as_dict() for name, p in self.parts.items()}}, ensure_ascii=False
        )

    @classmethod
    def from_index(cls, recording_id: str, sha: str, index: str) -> "Recording":
        """Back from :meth:`index`; :class:`RecordingCorrupt` when it cannot be read."""
        try:
            if not _HEX64.match(sha):
                raise ValueError(f"{sha!r} is not a SHA-256 hex digest")
            parts = {n: Part.from_dict(p) for n, p in json.loads(index)["parts"].items()}
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise RecordingCorrupt(
                f"recording {recording_id!r}: its index cannot be read ({type(exc).__name__}: {exc})",
                recording_id,
            ) from exc
        return cls(recording_id, sha, parts)


class RecordingStore(ABC):
    """See the module docstring. The methods are synchronous, as a run
    store's are: async code wraps a call in ``asyncio.to_thread``."""

    #: Where the bytes go.
    media: MediaStore

    # -- what a backend implements ---------------------------------------------

    @abstractmethod
    def put(self, recording: Recording, origin: str = "") -> None:
        """Keep the index. The same id again replaces it."""

    @abstractmethod
    def get(self, recording_id: str) -> Optional[Recording]:
        """The newest index saved under this id, or ``None``."""

    @abstractmethod
    def blobs(self) -> Set[str]:
        """Every blob the recordings need: what pruning media must keep."""

    def _put_blob(self, data: bytes, info: MediaInfo, origin: str) -> str:
        return self.media.put(data, info)

    # -- what callers use --------------------------------------------------------

    def save(
        self,
        recording_id: str,
        audio: bytes,
        parts: Mapping[str, Union[Part, bytes]],
        origin: str = "",
    ) -> Recording:
        """Keep a recording: its *audio* (FLAC or WAV bytes) and *parts*,
        each a :class:`Part`, or the bytes of a part to keep whole.

        Needs no run and no trace. Everything is checked first, then the
        blobs are written, then the index, so an index never names audio
        that was not written. Any failure raises: keep the file and call
        again. Calling again with the same arguments changes nothing.

        *origin* (``"service"``, ``"job"``…) is that of the runs that name
        the recording: a store that expires by origin keeps it as long as
        it keeps them.
        """
        if not isinstance(recording_id, str) or not recording_id:
            raise ValueError(f"recording id is {recording_id!r}; must be a non-empty string")
        info = _checked(audio, f"recording {recording_id!r}")
        frames = round(info.duration_s * info.sample_rate) if info.duration_s else None
        whole: Dict[str, Tuple[bytes, MediaInfo]] = {}
        for name, part in parts.items():
            where = f"recording {recording_id!r}, part {name!r}"
            if not isinstance(name, str) or not name:
                raise ValueError(f"{where}: a part's name is a non-empty string")
            if isinstance(part, _BYTES):
                whole[name] = (bytes(part), _checked(part, where))
            elif not isinstance(part, Part):
                raise TypeError(f"{where}: a Part or bytes, not {type(part).__name__}")
            elif part.sha is None:
                if part.channel >= info.channels:
                    raise ValueError(f"{where}: channel {part.channel} of {info.channels}")
                end = max(start + count for start, count in part.segments)
                if frames is not None and end > frames:
                    raise ValueError(f"{where}: ends at sample {end} of {frames}")
            else:  # put again below: the blob then lives as long as the recording
                data = self.media.get(part.sha)
                if data is None:
                    raise ValueError(f"{where}: no blob {part.sha} in the media store")
                whole[name] = (data, _checked(data, where))
        sha = self._put_blob(bytes(audio), info, origin)
        kept = {
            name: Part(sha=self._put_blob(*whole[name], origin)) if name in whole else part
            for name, part in parts.items()
        }
        recording = Recording(recording_id, sha, kept)
        self.put(recording, origin)
        return recording

    def read(self, recording_id: str, part: str) -> bytes:
        """One part as WAV bytes: the recording's samples, unchanged, at its
        rate and bit depth. Raises :class:`RecordingNotFound`,
        :class:`PartNotFound` or :class:`RecordingCorrupt`; never returns
        empty audio. A store that cannot be reached raises its own error."""
        recording = self.get(recording_id)
        if recording is None:
            raise RecordingNotFound(
                f"no recording {recording_id!r}: not saved yet, or expired", recording_id, part
            )
        at = recording.parts.get(part)
        if at is None:
            raise PartNotFound(
                f"recording {recording_id!r} has no part {part!r} (it has {len(recording.parts)})",
                recording_id,
                part,
            )
        sha = at.sha or recording.sha
        data = self.media.get(sha)
        where = f"recording {recording_id!r}, part {part!r}"
        if data is None:
            raise RecordingCorrupt(f"{where}: its blob {sha} is missing", recording_id, part)
        if hashlib.sha256(data).hexdigest() != sha:
            raise RecordingCorrupt(f"{where}: its blob {sha} was altered", recording_id, part)
        try:
            return _cut(data, at)
        except _Undecodable as exc:
            raise RecordingCorrupt(f"{where}: {exc}", recording_id, part) from exc


def _checked(audio: Any, where: str) -> MediaInfo:
    if not isinstance(audio, _BYTES):
        raise TypeError(f"{where}: audio is bytes, not {type(audio).__name__}")
    info = detect_media(audio)
    if info.mime not in _LOSSLESS or not info.channels or not info.sample_rate:
        raise ValueError(f"{where}: audio must be FLAC or WAV, not {info.mime}")
    return info


# ── cutting ─────────────────────────────────────────────────────────────

#: A file's sample format → the numpy type that holds it exactly, and the
#: WAV format that does.
_EXACT = {
    "PCM_S8": ("int16", "PCM_U8"),  # WAV's 8-bit samples are unsigned
    "PCM_U8": ("int16", "PCM_U8"),
    "PCM_16": ("int16", "PCM_16"),
    "PCM_24": ("int32", "PCM_24"),
    "PCM_32": ("int32", "PCM_32"),
    "FLOAT": ("float32", "FLOAT"),
    "DOUBLE": ("float64", "DOUBLE"),
    "ULAW": ("int16", "PCM_16"),
    "ALAW": ("int16", "PCM_16"),
}


#: What libsndfile calls the length of a file that does not say it.
_UNKNOWN = 2**63 - 1


class _Undecodable(Exception):
    pass


def _cut(data: bytes, part: Part) -> bytes:
    """*part* of the audio file *data*, as a WAV file."""
    try:
        import soundfile
    except ImportError as exc:
        raise ImportError('reading a recording needs: pip install "operonx[audio]"') from exc
    import numpy as np

    try:
        with soundfile.SoundFile(io.BytesIO(data)) as f:
            if f.subtype not in _EXACT:
                raise _Undecodable(f"{f.subtype} samples are not supported")
            dtype, subtype = _EXACT[f.subtype]
            # soundfile seeks to where a read ended when the file is seekable,
            # and that fails at the end of a FLAC that does not say its length
            f.seekable = lambda: False
            if part.sha is not None:
                pieces = []  # in blocks: a streamed FLAC does not say how long it is
                while len(block := f.read(1 << 16, dtype=dtype, always_2d=True)):
                    pieces.append(block)
                if not pieces:
                    raise _Undecodable("it holds no samples")
                samples = np.concatenate(pieces)
                if len(samples) < f.frames < _UNKNOWN:
                    raise _Undecodable(f"{len(samples)} of its {f.frames} samples decode")
            else:
                if part.channel >= f.channels:
                    raise _Undecodable(f"channel {part.channel} of {f.channels}")
                pieces = []
                for start, count in part.segments:
                    if start + count > f.frames:
                        raise _Undecodable(f"segment [{start}, {count}] of {f.frames} samples")
                    f.seek(start)
                    piece = f.read(count, dtype=dtype, always_2d=True)
                    if len(piece) != count:
                        raise _Undecodable(f"segment [{start}, {count}] is cut short")
                    pieces.append(piece[:, part.channel])
                samples = np.concatenate(pieces)
            out = io.BytesIO()
            soundfile.write(out, samples, f.samplerate, format="WAV", subtype=subtype)
            return out.getvalue()
    except soundfile.LibsndfileError as exc:
        raise _Undecodable(f"cannot be decoded ({exc})") from exc


# ── a directory ─────────────────────────────────────────────────────────


class LocalRecordingStore(RecordingStore):
    """Recordings beside a :class:`LocalMediaStore`'s blobs, one JSON file
    each: ``<media root>/recordings/<sha256 of the id>.json`` (an id is any
    text, a file name is not). Written through a temporary file, so a reader
    never sees half an index. Nothing expires, as in the media store."""

    def __init__(self, media: Union[LocalMediaStore, str, Path]):
        self.media = media if isinstance(media, LocalMediaStore) else LocalMediaStore(media)
        self.root = self.media.root / "recordings"

    def _path(self, recording_id: str) -> Path:
        return self.root / f"{hashlib.sha256(recording_id.encode('utf-8')).hexdigest()}.json"

    def put(self, recording: Recording, origin: str = "") -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(recording.id)
        body = {"id": recording.id, "sha": recording.sha, "index": json.loads(recording.index())}
        tmp = self.root / f".{path.stem}.{uuid.uuid4().hex}.tmp"
        try:
            tmp.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def get(self, recording_id: str) -> Optional[Recording]:
        try:
            text = self._path(recording_id).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        return self._parse(recording_id, text)

    @staticmethod
    def _parse(recording_id: str, text: str) -> Recording:
        try:
            body = json.loads(text)
            sha, index = body["sha"], json.dumps(body["index"])
        except (ValueError, TypeError, KeyError) as exc:
            raise RecordingCorrupt(
                f"recording {recording_id!r}: its index cannot be read ({type(exc).__name__}: {exc})",
                recording_id,
            ) from exc
        return Recording.from_index(recording_id, sha, index)

    def blobs(self) -> Set[str]:
        out: Set[str] = set()
        for path in self.root.glob("*.json") if self.root.is_dir() else ():
            out.update(self._parse(path.stem, path.read_text(encoding="utf-8")).blobs())
        return out
