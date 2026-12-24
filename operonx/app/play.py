"""The playground bridge — a service's doors, driven from outside.

The studio's playground puts a *toy* on a service's doors: a form, a chat
box, later a microphone. The run itself must happen in the project's own
interpreter (the studio never imports a project), so this module is a
small process the studio starts there and talks to in JSON lines::

    python -m operonx.app.play [--root DIR]      # stdin: requests, stdout: events

Nothing here is a second way to run a service. A playground session is a
:class:`~operonx.app.serve.protocol.BoundedConnection` driven through the
same :class:`~operonx.app.serve.runner.ServeRunner` gate (the service's
variants, its input contract), the same
:func:`~operonx.app.serve.runner.serve_connection`, the same door ops and the
same trace consumers as production — only the origin differs:
``origin=playground``, so the run is filed apart and kept 7 days.

**Codecs.** Toys speak one small protocol — messages ``{"kind": "text",
"text": …}``, ``{"kind": "json", "value": …}``, ``{"kind": "bytes", "size":
…}`` — and a door speaks whatever it speaks. A codec translates between
them: :meth:`PlayCodec.to_door` turns a toy message into an ingress item,
:meth:`PlayCodec.from_door` an egress item into a toy message. The built-ins
cover plain transports (http JSON, websocket text); a service whose
protocol is its own declares ``ServiceOp(..., playground=MyCodec)`` (or
``ServiceOp(playground="module:attr")``). A door with no codec
offers no toy.

**Audio.** A codec that sets ``audio = {"rate": 8000, …}`` offers the
Voice toy: the browser sends ``{"kind": "audio", "b64": <pcm16 mono at that
rate>}`` in short batches and plays what comes back the same way. The
codec cuts a batch into the door's own frames (``to_door_items``).

**Conditions.** A session can run in a worse world than the one it was
built in: ``latency_ms`` before each inbound item, ``drop`` (the share of
inbound items lost), ``noise_dbfs`` (white noise mixed into audio),
``silence_ms`` (quiet audio before the first message) and ``fail`` (resource
keys that raise for this session only — the resource objects are wrapped
once and fail only where a session asked them to).

**A simulated user.** ``simulate`` opens a session and lets an LLM persona
play the other side for a number of turns: it waits for the service to go
quiet, reads the conversation, answers in character, and ends it when the
persona says so. The run records what the persona said, like any session.

**Where it is recorded.** A playground run goes to the service's local
consumers only — files and run stores in the project — so a test session
never lands in a production Langfuse; ``"remote": true`` on a session
sends it everywhere the service traces to.

**Re-running one op.** ``rerun`` runs a single op of a service's graph
with the inputs it had in a recorded run — a failing op deep inside a
call retried in a second, without making the call. It is recorded as a
run of its own (``toy=rerun``, ``rerun_of=<run>``).

Requests (one JSON object per line; ``id`` is echoed back)::

    {"op": "describe"}
    {"op": "open",  "sid": "s1", "service": "chat", "query": {...}, "variant": null,
                    "send": [msg, ...], "end": false}
    {"op": "send",  "sid": "s1", "msg": {"kind": "text", "text": "hi"}}
    {"op": "end",   "sid": "s1"}
    {"op": "simulate", "sid": "s2", "service": "chat", "persona": "a busy parent…", "llm": "llm:x",
                       "turns": 6, "first": "user", "conditions": {...}}
    {"op": "rerun", "service": "chat", "op_name": "reply", "inputs": {...}, "of": "run-id"}
    {"op": "rerun", "job": "score_calls", "op_name": "scored", "inputs": {...}}
    {"op": "parked"}
    {"op": "answer", "run_id": "...", "answers": {"<interrupt id>": "approve"}}
    {"op": "retry", "run_id": "...", "service": "refund"}      # or "job": "orders"
    {"op": "fork", "run_id": "...", "service": "refund", "at": "quote", "ctx": ["main"],
                   "outputs": {"price": 90}}

Events: ``doors``, ``opened``, ``refused``, ``out`` (an egress item, as a
toy message), ``said`` (what a simulated user sent), ``ops`` (the op
executions that finished since the last batch — ``{"op", "status",
"ms"}`` each — so a canvas can follow the run live; the last batch comes
before ``ended``), ``ended`` (status, error, duration), ``rerun``,
``parked`` (the journal's runs waiting for an answer, each with its
questions), ``answer`` (the answered run's status: ``ok``, ``error``, or
``interrupted`` again with its new questions), ``retry`` (the same, for a
failed run run again from its failed op), ``fork`` (the new run's id as
``run_id``, its status, ``forked_from``), ``error``.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextvars
import inspect
import json
import math
import os
import random
import re
import struct
import sys
import threading
import time
import uuid
from pathlib import Path
from time import perf_counter
from typing import Any, Callable, Dict, List, Optional, Tuple, get_args

from operonx.core.loggings import LOGGER
from operonx.core.media import Clip, Media
from operonx.core.recording_store import RecordingNotFound

from .origin import ORIGIN_PLAYGROUND, origin_metadata
from .serve.protocol import BoundedConnection, RunRequest
from .serve.registry import resolve_ref

__all__ = [
    "Bridge",
    "PlayCodec",
    "JsonPlayCodec",
    "PcmPlayCodec",
    "TextPlayCodec",
    "codec_for",
    "main",
    "toy_message",
]

PROTOCOL = 1
#: A session's script (what the toy sent) is kept on the trace for replay,
#: up to this many messages; bytes are counted, never stored.
SCRIPT_LIMIT = 500
#: A message bigger than this (as JSON) is counted in a script, not kept.
SCRIPT_MESSAGE_LIMIT = 64 * 1024


def script_entry(message: Dict[str, Any]) -> Dict[str, Any]:
    """One toy message as a replay script keeps it: text and JSON as they
    are; audio and bytes counted, never kept (a script is text); anything
    over :data:`SCRIPT_MESSAGE_LIMIT` counted too. Stamped with when it was
    said, so a session reads back in order."""
    kind = message.get("kind")
    if kind in ("bytes", "audio"):
        size = message.get("size")
        if size is None:
            size = len(base64.b64decode(message.get("b64") or ""))
        kept: Dict[str, Any] = {"kind": kind, "size": int(size)}
    else:
        kept = dict(message)
        size = len(json.dumps(kept, ensure_ascii=False, default=str))
        if size > SCRIPT_MESSAGE_LIMIT:
            kept = {"kind": "large", "size": size}
    kept["at"] = round(time.time(), 3)
    return kept


# ── codecs ────────────────────────────────────────────────────────────────


def toy_message(item: Any) -> Dict[str, Any]:
    """Any item as a toy message: text, json, or bytes (sized, and a short
    base64 preview so a toy can play or show it later)."""
    if isinstance(item, str):
        return {"kind": "text", "text": item}
    if isinstance(item, (bytes, bytearray)):
        return {
            "kind": "bytes",
            "size": len(item),
            "b64": base64.b64encode(bytes(item[:65536])).decode(),
        }
    try:
        json.dumps(item)
        return {"kind": "json", "value": item}
    except (TypeError, ValueError):
        return {"kind": "json", "value": repr(item)}


class PlayCodec:
    """Toy messages ↔ door items. Subclass for a door with its own protocol.

    ``toys`` names the toys the codec can drive (``form``, ``chat``; the
    voice toy arrives with audio codecs).
    """

    toys: Tuple[str, ...] = ()
    #: For a voice door: ``{"rate": 8000, "encoding": "pcm16", "frame_ms": 40}``
    #: — the rate the toy captures and plays at.
    audio: Optional[Dict[str, Any]] = None
    #: Connection defaults the toy fills in (``{uuid}`` becomes a fresh id).
    query: Dict[str, str] = {}

    def to_door(self, message: Dict[str, Any]) -> Any:
        kind = message.get("kind")
        if kind == "text":
            return str(message.get("text", ""))
        if kind == "json":
            return message.get("value")
        if kind in ("bytes", "audio"):
            return base64.b64decode(message.get("b64") or "")
        raise ValueError(f"a toy message has kind text, json, bytes or audio — got {kind!r}")

    def to_door_items(self, message: Dict[str, Any]) -> List[Any]:
        """The ingress items one toy message becomes — one, unless the door
        takes audio in frames smaller than the toy's batches."""
        return [self.to_door(message)]

    def from_door(self, item: Any) -> Dict[str, Any]:
        return toy_message(item)

    def to_toy(self, item: Any) -> Dict[str, Any]:
        """What a client sent the door, as a toy message — the inverse of
        :meth:`to_door`, for recording a real session so it can be replayed
        (``ServiceOp(replay=True)``). A door whose items carry audio inside
        JSON overrides this to say so (``{"kind": "audio", "size": …}``):
        audio is never kept."""
        if isinstance(item, (bytes, bytearray)):
            return {"kind": "bytes", "size": len(item)}
        return toy_message(item)


class JsonPlayCodec(PlayCodec):
    """An http door: a JSON payload in, JSON replies out — the Form toy."""

    toys = ("form",)


class TextPlayCodec(PlayCodec):
    """A websocket door: text frames both ways (the Chat toy); JSON frames
    are sent as objects and come back as events."""

    toys = ("chat", "form")


class PcmPlayCodec(PlayCodec):
    """A door that takes raw 16-bit mono PCM frames and sends them back —
    the Voice toy. Declared, never guessed: ``ServiceOp(...,
    playground=PcmPlayCodec(rate=16000, frame_ms=20))``. What the door sends
    that is not audio (a transcript, an event) still reaches the toy."""

    toys = ("voice",)

    def __init__(self, rate: int = 16000, frame_ms: int = 20):
        self.audio = {"rate": int(rate), "encoding": "pcm16", "frame_ms": int(frame_ms)}

    def to_door_items(self, message: Dict[str, Any]) -> List[Any]:
        if message.get("kind") != "audio":
            return [self.to_door(message)]
        return list(
            pcm_frames(
                base64.b64decode(message.get("b64") or ""),
                self.audio["rate"],
                self.audio["frame_ms"],
            )
        )

    def from_door(self, item: Any) -> Dict[str, Any]:
        if isinstance(item, (bytes, bytearray)):
            return {
                "kind": "audio",
                "b64": base64.b64encode(bytes(item)).decode(),
                "rate": self.audio["rate"],
            }
        return toy_message(item)


def pcm_frames(pcm: bytes, rate: int, frame_ms: int) -> List[bytes]:
    """*pcm* (16-bit mono) cut into frames of *frame_ms*; the last is padded
    with silence, as a telco pads its final packet."""
    size = max(2, int(rate * frame_ms / 1000) * 2)
    out = [pcm[i : i + size] for i in range(0, len(pcm), size)]
    if out and len(out[-1]) < size:
        out[-1] = out[-1] + b"\x00" * (size - len(out[-1]))
    return out


BUILTIN_CODECS: Dict[str, Callable[[], PlayCodec]] = {
    "http": JsonPlayCodec,
    "websocket": TextPlayCodec,
}


def codec_for(spec: Any) -> Optional[PlayCodec]:
    """The codec a service's playground uses: its declared one, else the
    built-in for its transport, else None (no toy)."""
    declared = spec.options.get("playground")
    if declared:
        obj = resolve_ref(declared, field=f"service {spec.name!r} playground")
        return obj() if isinstance(obj, type) else obj
    make = BUILTIN_CODECS.get(spec.kind)
    return make() if make else None


# ── conditions ────────────────────────────────────────────────────────────

#: The resource keys failing for the session this task belongs to.
_FAILING: contextvars.ContextVar = contextvars.ContextVar(
    "operonx_play_failing", default=frozenset()
)
_WRAPPED: set = set()


class PlaygroundFault(RuntimeError):
    """A resource failed because a playground session asked it to."""


def _fail_resources(keys: List[str]) -> None:
    """Make *keys* able to fail: wrap their resource objects' public methods
    once, so a call raises when — and only when — the calling session lists
    the key. Ops hold the same objects the hub hands out, so this reaches a
    warmed op too."""
    from operonx.core.registry import ResourceHub

    hub = ResourceHub.instance()
    for key in keys:
        if key in _WRAPPED:
            continue
        obj = hub.get(key)
        if obj is None:
            raise KeyError(f"no resource {key!r} to fail")
        for name in dir(obj):
            if name.startswith("_"):
                continue
            try:
                attr = getattr(obj, name)
            except Exception:  # noqa: BLE001 — a property that raises is not a method
                continue
            if not inspect.ismethod(attr):
                continue
            setattr(obj, name, _faulty(key, attr))
        _WRAPPED.add(key)


def _faulty(key: str, method: Callable) -> Callable:
    if inspect.iscoroutinefunction(method):

        async def wrapped(*a: Any, **kw: Any) -> Any:
            if key in _FAILING.get():
                raise PlaygroundFault(f"{key} failed (a playground condition)")
            return await method(*a, **kw)
    elif inspect.isasyncgenfunction(method):

        async def wrapped(*a: Any, **kw: Any) -> Any:  # type: ignore[misc]
            if key in _FAILING.get():
                raise PlaygroundFault(f"{key} failed (a playground condition)")
            async for x in method(*a, **kw):
                yield x
    else:

        def wrapped(*a: Any, **kw: Any) -> Any:  # type: ignore[misc]
            if key in _FAILING.get():
                raise PlaygroundFault(f"{key} failed (a playground condition)")
            return method(*a, **kw)

    wrapped.__name__ = getattr(method, "__name__", "method")
    return wrapped


def add_noise(pcm: bytes, dbfs: float, seed: Optional[int] = None) -> bytes:
    """16-bit mono *pcm* with white noise at *dbfs* (e.g. -30) mixed in."""
    rng = random.Random(seed)
    amp = 32767 * (10 ** (float(dbfs) / 20))
    n = len(pcm) // 2
    samples = struct.unpack(f"<{n}h", pcm[: n * 2])
    mixed = (max(-32768, min(32767, int(x + rng.gauss(0, amp)))) for x in samples)
    return struct.pack(f"<{n}h", *mixed)


def _conditions(raw: Any) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    out: Dict[str, Any] = {}
    if raw.get("latency_ms"):
        out["latency_ms"] = max(0.0, float(raw["latency_ms"]))
    if raw.get("drop"):
        out["drop"] = min(1.0, max(0.0, float(raw["drop"])))
    if raw.get("noise_dbfs") not in (None, ""):
        out["noise_dbfs"] = min(0.0, float(raw["noise_dbfs"]))
    if raw.get("silence_ms"):
        out["silence_ms"] = max(0.0, float(raw["silence_ms"]))
    fail = [str(k) for k in raw.get("fail") or [] if str(k).strip()]
    if fail:
        out["fail"] = fail
    return out


# ── where playground runs are recorded ──────────────────────────────────


def _split_consumers(trace: Any) -> Tuple[List[Any], List[Any]]:
    """A service's consumers as (local, remote): local ones write files or a
    run store in the project; the rest (Langfuse…) ship somewhere else."""
    from operonx.core.engine import ExecOp
    from operonx.telemetry.consumers.local import LocalConsumer
    from operonx.telemetry.runs.base import RunStore

    consumers = ExecOp._resolve_trace_consumers(trace)
    local = [c for c in consumers if isinstance(c, (LocalConsumer, RunStore))]
    return local, [c for c in consumers if c not in local]


def _remote_names(spec: Any) -> List[str]:
    """The consumers a playground session leaves out unless asked — by the
    names the service declared them with."""
    names = []
    for ref in spec.options.get("trace") or []:
        if isinstance(ref, str):
            if not (ref.startswith("trace_local:") or ref.startswith("run_store:")):
                try:
                    _, remote = _split_consumers([ref])
                except Exception:  # noqa: BLE001 — unresolvable: not ours to judge here
                    continue
                if remote:
                    names.append(ref)
        elif not _split_consumers([ref])[0]:
            names.append(type(ref).__name__)
    return names


# ── sessions ──────────────────────────────────────────────────────────────


class PlayConnection(BoundedConnection):
    """A session whose peer is a toy: egress items become ``out`` events."""

    def __init__(
        self,
        sid: str,
        meta: Dict[str, Any],
        emit: Callable[[Dict[str, Any]], None],
        codec: PlayCodec,
        max_inflight: Optional[int] = None,
    ):
        super().__init__(meta=meta, max_inflight=max_inflight)
        self.sid, self.emit, self.codec = sid, emit, codec
        #: what the toy sent, in order — shared with the trace's metadata
        #: (the list object itself), so the finished run carries it
        self.script: List[Dict[str, Any]] = []
        self.sent = 0
        self.conditions: Dict[str, Any] = {}
        self.dropped = 0
        self.lock = asyncio.Lock()  # inbound order holds under latency
        self.heard: List[Dict[str, Any]] = []  # what came back — a simulated user reads it
        self.last_out = 0.0
        self.first_in = True

    async def _send(self, item: Any) -> bool:
        try:
            message = self.codec.from_door(item)
        except Exception as exc:  # noqa: BLE001 — a codec bug is shown, not fatal
            message = {"kind": "error", "text": f"codec: {type(exc).__name__}: {exc}"}
        self.sent += 1
        self.last_out = time.monotonic()
        self.heard.append(message)
        self.emit({"t": "out", "sid": self.sid, "msg": message, "at": time.time()})
        return True

    def note(self, message: Dict[str, Any]) -> None:
        if len(self.script) < SCRIPT_LIMIT:
            self.script.append(script_entry(message))


#: An op's words a playground ``ops`` event carries, at most this long.
_SAID_LIMIT = 500


def _said(node: Any) -> Optional[str]:
    """What the user said, when this execution heard it: an output named
    ``transcript`` (the rule the studio's review reads a run by), as the
    exporters see it (redaction applied). A recorded placeholder
    (``<audio …>``) is nobody's words."""
    try:
        _ins, outs = node.exported()
    except Exception:  # noqa: BLE001 — a record that cannot be read says nothing
        return None
    said = outs.get("transcript") if isinstance(outs, dict) else None
    if not isinstance(said, str):
        return None
    said = said.strip()
    if not said or (said.startswith("<") and said.endswith(">")):
        return None
    return said[:_SAID_LIMIT]


def _op_event(node: Any, trace: Any = None) -> Dict[str, Any]:
    """One finished op execution, as the playground's ``ops`` event carries
    it: op, status, ms; ``at`` (wall clock, seconds) when it ended, and
    ``said`` when it heard the user (:func:`_said`)."""
    start, end = getattr(node, "start_time", None), getattr(node, "end_time", None)
    out: Dict[str, Any] = {"op": node.op_name, "status": getattr(node, "status", None) or "ok"}
    if start is not None and end is not None:
        out["ms"] = round((end - start) * 1000, 2)
        if trace is not None and getattr(trace, "wall_started_at", 0):
            out["at"] = round(trace.wall_of(end), 3)
    said = _said(node)
    if said:
        out["said"] = said
    return out


def _status(trace: Any) -> Tuple[str, Optional[str]]:
    """A finished trace's status and its first error, as one line.

    The run's own records first (``trace.errors``, in the order the ops
    failed): they know a failure no node shows — a structured LLM step
    that returned ``error`` — and the first is the likeliest cause."""
    for op_name, record in (getattr(trace, "errors", None) or {}).items():
        lines = str(record.get("message") or record.get("type") or "").strip().splitlines()
        return "error", f"{op_name.rsplit('.', 1)[-1]}: {lines[-1] if lines else 'failed'}"
    for node in getattr(trace, "nodes", None) or []:
        if getattr(node, "status", "ok") == "error":
            lines = str(node.error or "").strip().splitlines()
            return "error", f"{node.op_name}: {lines[-1] if lines else 'failed'}"
    return "ok", None


def _first_item(job: Any) -> Optional[Dict[str, Any]]:
    """A job's first item, when it is there to read without running anything
    (a list, a ``.jsonl`` file) and is a mapping: the example a flow's own
    door shows. The job's constant ``inputs`` are part of it."""
    if job is None:
        return None
    items, first = getattr(job, "items", None), None
    try:
        if isinstance(items, (list, tuple)) and items:
            first = items[0]
        elif isinstance(items, (str, Path)) and Path(items).is_file():
            with Path(items).open(encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        first = json.loads(line)
                        break
    except Exception:  # noqa: BLE001 — no example is not an error
        return None
    name = getattr(job, "input", None)
    if first is not None and not isinstance(first, dict) and name:
        first = {name: first}
    if not isinstance(first, dict):
        return None
    out = {**(getattr(job, "inputs", None) or {}), **first}
    return _jsonable(out) if isinstance(_jsonable(out), dict) else None


def _jsonable(value: Any) -> Any:
    return json.loads(
        json.dumps(
            value,
            default=lambda v: (
                f"<{len(v)} bytes>"
                if isinstance(v, (bytes, bytearray))
                else v.ref()
                if isinstance(v, Clip)
                else repr(v)
            ),
        )
    )


# ── a rerun's clips ───────────────────────────────────────────────────────


class _ClipUnavailable(Exception):
    """A recorded input is a ``$clip``, and its audio cannot be had."""


def _takes_clip(annotation: Any) -> bool:
    """Whether an op's parameter is declared a ``Clip`` (or ``Optional[Clip]``,
    or either as a string): it gets the marker, as it did when it ran."""
    if isinstance(annotation, str):
        return re.search(r"\bClip\b", annotation) is not None
    return annotation is Clip or Clip in get_args(annotation)


def _read_clip(clip: Clip, consumers: List[Any]) -> bytes:
    """*clip*'s audio as WAV, from the first of *consumers* that has its
    recording."""
    stores = [s for s in (getattr(c, "recordings", None) for c in consumers) if s is not None]
    where = f"clip {clip.part!r} of recording {clip.recording!r}"
    if not stores:
        raise _ClipUnavailable(f"{where}: rerun is not supported, no trace store here keeps them")
    for store in stores:
        try:
            return store.read(clip.recording, clip.part)
        except RecordingNotFound:
            continue
        except Exception as exc:  # noqa: BLE001 — a missing part, a down store: said, not run
            raise _ClipUnavailable(f"{where}: {type(exc).__name__}: {exc}") from exc
    raise _ClipUnavailable(f"{where}: not saved yet, or expired")


def _with_clips(inputs: Dict[str, Any], op: Any, consumers: List[Any]) -> Tuple[Dict, Dict]:
    """A rerun's *inputs* with every ``$clip`` reference as what the op can
    use: the marker where it declares a ``Clip``, else the part's audio
    (WAV bytes). Also the audio read, by ``id``, for :func:`_clips_back`."""
    read: Dict[int, Tuple[bytes, Clip]] = {}

    def walk(value: Any, marker: bool, top: bool = False) -> Any:
        if isinstance(value, dict):
            if "$clip" not in value:
                return {k: walk(v, marker) for k, v in value.items()}
            try:
                clip = Clip.from_ref(value)
            except ValueError as exc:
                raise _ClipUnavailable(str(exc)) from exc
            if marker:
                return clip
            wav = _read_clip(clip, consumers)
            read[id(wav)] = (wav, clip)
            return Media(wav, "audio/wav") if top else wav
        if isinstance(value, list):
            return [walk(v, marker) for v in value]
        return value

    declared = getattr(op, "inputs", None) or {}
    out = {
        name: walk(value, _takes_clip(getattr(declared.get(name), "type", None)), top=True)
        for name, value in inputs.items()
    }
    return out, read


def _clips_back(value: Any, read: Dict[int, Tuple[bytes, Clip]]) -> Any:
    """What a rerun's trace records: the clips again, not the audio read for them."""
    held = value.data if isinstance(value, Media) else value
    if id(held) in read:
        return read[id(held)][1]
    if isinstance(value, dict):
        return {k: _clips_back(v, read) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clips_back(v, read) for v in value]
    return value


# ── the bridge ────────────────────────────────────────────────────────────


class Bridge:
    """Services of one application, driven by toy messages."""

    def __init__(self, app: Any, emit: Callable[[Dict[str, Any]], None]):
        self.app = app
        self.emit = emit
        self._runners: Dict[str, Any] = {}
        self._started_hooks: set = set()
        self._sessions: Dict[str, PlayConnection] = {}
        self._tasks: set = set()
        self._flow_doors: Optional[Dict[str, Tuple[Any, Dict[str, Any]]]] = None

    # -- what there is ---------------------------------------------------

    def _flows(self) -> Dict[str, Tuple[Any, Dict[str, Any]]]:
        """A door for every graph no service serves — a job's, or one the
        manifest only names — so any flow can be played: ``flow:<graph>``, one
        request per run, the JSON filling the graph's parameters (as a
        doorless service's does). Each comes with what to say about it: the
        graph's name, and a job's first item as an example of its input."""
        if self._flow_doors is not None:
            return self._flow_doors
        from .declare import _service, http, ref_name

        served = {ref_name(s.graph) for s in self.app.services if s.graph}
        names = {s.name for s in self.app.services}
        found: Dict[str, Tuple[str, Any, Any]] = {}  # entry → (graph name, graph, job)
        try:
            jobs = list(self.app.jobs)
        except Exception:  # noqa: BLE001 — a job that cannot be settled is not a flow to play
            jobs = []
        for job in jobs:
            graph = getattr(job, "graph", None)
            if graph is not None:
                entry = ref_name(graph)
                found.setdefault(entry, (entry.rpartition(":")[2], graph, job))
        for g in self.app.manifest.graphs:
            found.setdefault(g.entry, (g.name, g.entry, None))
        out: Dict[str, Tuple[Any, Dict[str, Any]]] = {}
        for entry, (name, graph, job) in found.items():
            door = f"flow:{name}"
            if entry in served or door in names or door in out:
                continue
            try:
                spec = _service(
                    door,
                    http("POST", f"/flow/{name}"),
                    graph=graph,
                    description=(
                        f"The flow itself, run once with what you give it (job {job.name} runs it per item)."
                        if job is not None
                        else "The flow itself, run once with what you give it."
                    ),
                )
            except Exception:  # noqa: BLE001 — a graph that cannot be a door is left out
                continue
            out[door] = (
                spec,
                {
                    "flow": True,
                    "graph": name,
                    "job": getattr(job, "name", None),
                    "example": _first_item(job),
                },
            )
        self._flow_doors = out
        return out

    def _spec(self, service: str) -> Any:
        """The service *service* — a declared one, or a flow's own door."""
        flow = self._flows().get(service)
        return flow[0] if flow is not None else self.app.service(service)

    def describe(self) -> Dict[str, Any]:
        doors = []
        said = {spec.name: about for spec, about in self._flows().values()}
        for spec in (*self.app.services, *(spec for spec, _ in self._flows().values())):
            if spec.kind == "asgi":
                continue
            try:
                codec = codec_for(spec)
                codec_err = None
            except Exception as exc:  # noqa: BLE001
                codec, codec_err = None, f"{type(exc).__name__}: {exc}"
            try:
                # a route with body= is filled by its own contract, not the feature graph's
                graph_fn = resolve_ref(
                    spec.options.get("body") or spec.graph, field=f"service {spec.name!r} graph"
                )
                signature = inspect.signature(graph_fn).parameters
                params = list(signature)
                defaults = {
                    n: _jsonable(p.default)
                    for n, p in signature.items()
                    if p.default is not inspect.Parameter.empty
                }
            except Exception:  # noqa: BLE001
                params, defaults = [], {}
            doors.append(
                {
                    "service": spec.name,
                    "kind": spec.kind,
                    "path": spec.path,
                    "inputs": params,
                    # what the connection form shows: each parameter, its
                    # default, and which ones a session must fill
                    "defaults": defaults,
                    "required": [n for n in params if n not in defaults],
                    "variants": list(spec.variants),
                    "toys": list(codec.toys) if codec else [],
                    "codec": type(codec).__name__ if codec else None,
                    "codec_error": codec_err,
                    "audio": getattr(codec, "audio", None) if codec else None,
                    "remote_trace": _remote_names(spec),
                    "query": dict(getattr(codec, "query", None) or {}) if codec else {},
                    "description": spec.description,
                    **said.get(spec.name, {}),
                }
            )
        return {"t": "doors", "protocol": PROTOCOL, "project": self.app.name, "doors": doors}

    # -- engines, compiled once per service -------------------------------

    async def _runner(self, service: str, remote: bool = False) -> Any:
        """The service's runner, its engines compiled once — tracing to the
        service's local consumers only, unless *remote* (then to all of them:
        a playground session lands in Langfuse only when asked to)."""
        cache_key = (service, bool(remote))
        runner = self._runners.get(cache_key)
        if runner is not None:
            return runner
        from .serve.app import engines_for
        from .serve.memory import MemoryTransport
        from .serve.runner import ServeRunner

        spec = self._spec(service)
        if spec.options.get("trace") is None:
            # a playground session is always a run you can open: a door
            # with no consumers declared records locally, as a job does
            # (an explicit empty list still means "trace nothing")
            from dataclasses import replace

            from .declare import default_consumers

            spec = replace(spec, options={**spec.options, "trace": default_consumers()})
        if not remote:
            from dataclasses import replace

            local, _held = _split_consumers(spec.options["trace"])
            spec = replace(spec, options={**spec.options, "trace": local})
        built = engines_for(spec)
        if spec.variants:
            engine, variants = None, {k.partition("/")[2]: e for k, e in built.items()}
        else:
            engine, variants = built[spec.name], None
        runner = ServeRunner(engine, spec, transport=MemoryTransport(), variants=variants)
        # the application's startup hooks, then this service's — once each,
        # as a served worker would run them before accepting
        for hook_ref in (*self.app.manifest.on_startup, *spec.on_startup):
            key = id(hook_ref) if not isinstance(hook_ref, str) else hook_ref
            if key in self._started_hooks:
                continue
            self._started_hooks.add(key)
            result = resolve_ref(hook_ref, field="on_startup")()
            if inspect.isawaitable(result):
                await result
        self._runners[cache_key] = runner
        return runner

    # -- sessions ----------------------------------------------------------

    async def open(self, msg: Dict[str, Any]) -> None:
        from .doors import BindError
        from .serve.runner import serve_connection

        sid = str(msg.get("sid") or uuid.uuid4().hex[:12])
        service = str(msg.get("service") or "")
        runner = await self._runner(service, remote=bool(msg.get("remote")))
        spec = runner.spec
        codec = codec_for(spec)
        if codec is None:
            self.emit({"t": "refused", "sid": sid, "reason": f"{service} has no playground codec"})
            return
        query = {str(k): str(v) for k, v in (msg.get("query") or {}).items()}
        if msg.get("variant") and "variant" not in query:
            query["variant"] = str(msg["variant"])  # the studio sends it beside the query
        meta = {
            "query": query,
            "headers": {},
            "path": spec.path,
            "client": "playground",
            "playground": True,
        }
        session = PlayConnection(sid, meta, self.emit, codec, spec.max_inflight)
        request = runner._request_for(session)
        if request is None:
            why = getattr(session, "refusal_reason", None)
            refused = {
                "t": "refused",
                "sid": sid,
                "reason": why["error"]
                if why
                else "the door refused the session (see the bridge log)",
            }
            if why and why.get("field"):
                refused["field"] = why["field"]
            self.emit(refused)
            return
        if not isinstance(
            request, RunRequest
        ):  # pragma: no cover — the gate returns RunRequest|None
            return
        # a replay is a run of its own, though it resends the recorded query
        # (a call id that is also its trace id)
        if msg.get("replay_of"):
            request.trace_id = str(uuid.uuid4())
        request.trace_id = request.trace_id or str(uuid.uuid4())
        session.conditions = _conditions(msg.get("conditions"))
        if session.conditions.get("fail"):
            try:
                _fail_resources(session.conditions["fail"])
            except Exception as exc:  # noqa: BLE001
                self.emit({"t": "refused", "sid": sid, "reason": f"cannot fail {exc}"})
                return
        self._sessions[sid] = session
        toy = str(msg.get("toy") or (codec.toys[0] if codec.toys else "form"))
        metadata = origin_metadata(
            ORIGIN_PLAYGROUND,
            service=spec.name,
            transport=spec.kind,
            variant=request.variant,
            toy=toy,
        )
        metadata["playground_script"] = session.script  # the same list: filled as the toy sends
        metadata["playground_query"] = dict(meta["query"])  # with the script, all a replay needs
        if session.conditions:
            metadata["playground_conditions"] = dict(session.conditions)
        for key, value in (msg.get("meta") or {}).items():
            if key in ("persona", "simulated_by"):
                metadata[key] = str(value)[:2000]
        if msg.get("replay_of"):
            metadata["replay_of"] = str(msg["replay_of"])
        self.emit(
            {
                "t": "opened",
                "sid": sid,
                "trace_id": request.trace_id,
                "service": spec.name,
                "variant": request.variant,
                "inputs": _jsonable(request.inputs),
            }
        )

        # The run's ops as they finish, so a canvas can follow the session
        # live: serve_connection hands over the handle as the run starts, and
        # this watches its trace grow. Batches go out every ~120 ms; the
        # last one before "ended".
        follow: Dict[str, Any] = {"trace": None, "sent": 0, "done": False}

        async def watch() -> None:
            while True:
                trace = follow["trace"]
                nodes = trace.nodes if trace is not None else []
                if len(nodes) > follow["sent"]:
                    batch = nodes[follow["sent"] : follow["sent"] + 200]
                    follow["sent"] += len(batch)
                    self.emit(
                        {
                            "t": "ops",
                            "sid": sid,
                            "trace_id": request.trace_id,
                            "ops": [_op_event(n, trace) for n in batch],
                        }
                    )
                    continue
                if follow["done"]:
                    return
                await asyncio.sleep(0.12)

        async def run() -> None:
            t0, handle, error = perf_counter(), None, None
            # the run's tasks inherit this: its failing resources fail here only
            _FAILING.set(frozenset(session.conditions.get("fail") or ()))
            watcher = asyncio.ensure_future(watch())
            engine = runner._engine_for(request)
            # a graph without doors takes the toy's first message as its
            # parameters and answers with its outputs, as the door does
            doorless = runner._doorless(engine)
            try:
                bound = await runner._bind(engine, request, session) if doorless else request
                handle = await serve_connection(
                    engine,
                    session,
                    bound,
                    metadata=metadata,
                    on_start=lambda h: follow.__setitem__("trace", getattr(h, "trace", None)),
                    reply=doorless,
                )
            except BindError as exc:  # the message does not fit: no run, as at the door
                error = f"refused: {exc}"
            except Exception as exc:  # noqa: BLE001 — reported as the session's end
                error = f"{type(exc).__name__}: {exc}"
            finally:
                self._sessions.pop(sid, None)
                follow["done"] = True
                try:
                    await asyncio.wait_for(watcher, 5)
                except (asyncio.TimeoutError, Exception):  # noqa: BLE001 — following is best-effort
                    watcher.cancel()
            status, first = _status(getattr(handle, "trace", None))
            ended = {
                "t": "ended",
                "sid": sid,
                "trace_id": request.trace_id,
                "status": "error" if error else status,
                "error": error or first,
                "ms": round((perf_counter() - t0) * 1000, 2),
                "sent": session.sent,
            }
            if session.dropped:
                ended["dropped"] = session.dropped
            self.emit(ended)

        task = asyncio.ensure_future(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        for m in msg.get("send") or []:
            await self.send({"sid": sid, "msg": m})
        if msg.get("end"):
            self.end({"sid": sid})

    async def send(self, msg: Dict[str, Any]) -> None:
        session = self._sessions.get(str(msg.get("sid")))
        if session is None:
            self.emit({"t": "error", "sid": msg.get("sid"), "text": "no such open session"})
            return
        message = dict(msg.get("msg") or {})
        cond = session.conditions
        async with session.lock:  # one message at a time, in the order sent
            if cond.get("latency_ms"):
                await asyncio.sleep(cond["latency_ms"] / 1000)
            if message.get("kind") == "audio" and cond.get("noise_dbfs") is not None:
                noisy = add_noise(base64.b64decode(message.get("b64") or ""), cond["noise_dbfs"])
                message = {**message, "b64": base64.b64encode(noisy).decode()}
            items = session.codec.to_door_items(message)
            if session.first_in and cond.get("silence_ms") and session.codec.audio:
                # quiet before the first word, in the door's own framing
                rate = int(session.codec.audio.get("rate") or 8000)
                quiet = b"\x00\x00" * int(rate * cond["silence_ms"] / 1000)
                items = (
                    session.codec.to_door_items(
                        {"kind": "audio", "b64": base64.b64encode(quiet).decode(), "rate": rate}
                    )
                    + items
                )
            session.first_in = False
            session.note(message)
            for item in items:
                if cond.get("drop") and random.random() < cond["drop"]:
                    session.dropped += 1
                    continue
                await session.feed(item)

    def end(self, msg: Dict[str, Any]) -> None:
        session = self._sessions.get(str(msg.get("sid")))
        if session is not None:
            session.end_input()

    # -- a simulated user -------------------------------------------------

    async def simulate(self, msg: Dict[str, Any]) -> None:
        """An LLM persona plays the other side of a text session."""
        sid = str(msg.get("sid") or uuid.uuid4().hex[:12])
        persona = str(msg.get("persona") or "").strip()
        llm = str(msg.get("llm") or "").strip()
        if not persona or not llm:
            self.emit(
                {
                    "t": "refused",
                    "sid": sid,
                    "reason": "a simulated user needs a persona and an llm",
                }
            )
            return
        runner = await self._runner(str(msg.get("service") or ""))
        codec = codec_for(runner.spec)
        if codec is None or "chat" not in codec.toys:
            self.emit(
                {
                    "t": "refused",
                    "sid": sid,
                    "reason": "a simulated user speaks text, and this door "
                    f"takes {', '.join(codec.toys) if codec else 'no toy'}",
                }
            )
            return
        turns = max(1, min(int(msg.get("turns") or 6), 50))
        quiet = max(0.1, float(msg.get("quiet_ms") or 1200) / 1000)
        wait_max = max(1.0, float(msg.get("wait_s") or 45))
        await self.open(
            {
                "sid": sid,
                "service": runner.spec.name,
                "toy": "simulated",
                "query": msg.get("query"),
                "conditions": msg.get("conditions"),
                "remote": msg.get("remote"),
                "meta": {"persona": persona, "simulated_by": llm},
            }
        )
        session = self._sessions.get(sid)
        if session is None:
            return  # refused, and already said so
        history: List[Tuple[str, str]] = []

        async def replies() -> str:
            """What the service says next: wait for it to start and then go
            quiet; the text of everything it sent meanwhile."""
            mark, start = len(session.heard), time.monotonic()
            while time.monotonic() - start < wait_max and sid in self._sessions:
                if len(session.heard) > mark and time.monotonic() - session.last_out >= quiet:
                    break
                await asyncio.sleep(0.03)
            said = []
            for m in session.heard[mark:]:
                if m.get("kind") == "text" or m.get("text"):
                    said.append(str(m.get("text") or ""))
                elif m.get("kind") == "json":
                    said.append(json.dumps(m.get("value"), ensure_ascii=False, default=str)[:600])
            return " ".join(t for t in said if t).strip()

        try:
            if (msg.get("first") or "user") == "service":
                heard = await replies()
                if heard:
                    history.append(("service", heard))
            for turn in range(turns):
                if sid not in self._sessions:
                    break
                line = await self._persona_line(llm, persona, history)
                done = "[END]" in line
                line = line.replace("[END]", "").strip()
                if line:
                    self.emit(
                        {"t": "said", "sid": sid, "text": line, "turn": turn + 1, "at": time.time()}
                    )
                    history.append(("user", line))
                    await self.send({"sid": sid, "msg": {"kind": "text", "text": line}})
                if done or not line:
                    break
                heard = await replies()
                history.append(("service", heard or "(silence)"))
        except Exception as exc:  # noqa: BLE001 — the persona failing ends the session, says why
            # a KeyError's str() is its repr — quotes and escaped newlines; say the message itself
            text = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
            self.emit(
                {"t": "error", "sid": sid, "text": f"simulated user: {type(exc).__name__}: {text}"}
            )
        finally:
            self.end({"sid": sid})

    async def _persona_line(self, llm: str, persona: str, history: List[Tuple[str, str]]) -> str:
        from operonx.core import END, START, ExecOp
        from operonx.core.ops.graph.graph_op import GraphOp
        from operonx.core.workflow_trace import unhandled
        from operonx.providers.ops import LLMOp

        system = (
            "You are role-playing a person talking to an AI product, to test it. Stay in character.\n"
            f"Who you are and what you want:\n{persona}\n\n"
            "Reply with only your next message — no quotes, no narration. Keep it natural and short. "
            "When you have what you came for, or the conversation is over, reply with [END]."
        )
        messages: List[Dict[str, str]] = [{"role": "system", "content": system}]
        for who, text in history:
            messages.append({"role": "user" if who == "service" else "assistant", "content": text})
        if not history or history[-1][0] == "user":
            messages.append(
                {"role": "user", "content": "(The conversation starts. Say your first line.)"}
            )
        with GraphOp(name="simulated_user") as g:
            node = LLMOp.of(
                resource=llm.partition(":")[2] if llm.startswith("llm:") else llm,
                messages=messages,
                temperature=0.7,
            )
            START >> node >> END
        out = await ExecOp(g).run(inputs={})
        failed = unhandled(out.get("$errors"))
        if failed:  # the llm's failure, from the run's record
            record = next(iter(failed.values()))
            raise RuntimeError(str(record.get("message") or record.get("type")))
        return str(out.get("content") or "").strip()

    # -- one op, again -----------------------------------------------------

    async def rerun(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        """Run one op with recorded inputs, recorded as a run of its own."""
        from operonx.core.states import MemoryState, StateSchema
        from operonx.core.workflow_trace import WorkflowTrace, _current_trace, run_metadata

        if msg.get("job"):
            # a job's graph, compiled as the job compiles it
            job = self.app.job(str(msg["job"]))
            engine, owner, where = job.engine(), {"job": job.name}, f"job {job.name}"
        else:
            runner = await self._runner(str(msg.get("service") or ""))
            engine = runner.engine or next(iter(runner.variants.values()))
            if msg.get("variant") and runner.variants:
                engine = runner.variants[str(msg["variant"])]
            owner = {
                "service": runner.spec.name,
                "transport": runner.spec.kind,
                "variant": msg.get("variant"),
            }
            where = f"{runner.spec.name}'s graph"
        name = str(msg.get("op_name") or "")
        op = _find_op(engine.graph, name)
        if op is None:
            return {"t": "rerun", "error": f"no op {name!r} in {where}", "status": "error"}
        consumers = list(getattr(engine, "_trace_consumers", None) or [])
        try:
            inputs, clips = await asyncio.to_thread(
                _with_clips, dict(msg.get("inputs") or {}), op, consumers
            )
        except _ClipUnavailable as exc:
            return {"t": "rerun", "op": op.name, "error": str(exc), "status": "error"}
        trace = WorkflowTrace(
            trace_id=str(uuid.uuid4()),
            workflow_name=engine.name,
            started_at=perf_counter(),
            wall_started_at=time.time(),
            ended_at=0.0,
            metadata={
                **run_metadata(),
                **origin_metadata(
                    ORIGIN_PLAYGROUND, **owner, toy="rerun", rerun_of=msg.get("of"), op=op.name
                ),
            },
        )
        outputs: List[Any] = []
        token = _current_trace.set(trace)
        t0 = perf_counter()
        try:
            state = MemoryState(StateSchema(op=op), inputs=inputs)
            async for _ctx, result in op.run(state):
                outputs.append(result)
        except Exception as exc:  # noqa: BLE001 — the op's own failure is recorded on its node
            LOGGER.error(f"[play] rerun {name} raised: {type(exc).__name__}: {exc}")
        finally:
            _current_trace.reset(token)
            trace.ended_at = perf_counter()
        ms = (perf_counter() - t0) * 1000
        if clips:
            for node in trace.nodes:
                node.inputs = _clips_back(node.inputs, clips)
                node.outputs = _clips_back(node.outputs, clips)
        for consumer in consumers:
            try:
                await asyncio.to_thread(consumer.consume, trace)
            except Exception:  # noqa: BLE001
                LOGGER.exception("trace consumer failed on a playground rerun")
        status, error = _status(trace)
        return {
            "t": "rerun",
            "trace_id": trace.trace_id,
            "op": op.name,
            "status": status,
            "error": error,
            "ms": round(ms, 3),
            "outputs": _jsonable(outputs[-1] if len(outputs) == 1 else outputs),
        }

    # -- parked runs (docs/N8N_LANGGRAPH_GAP_PLAN.md S1) ----------------------

    async def _durable_engines(self) -> List[Tuple[Dict[str, Any], Any]]:
        """``(owner, engine)`` for each journalled graph of the project: a
        service's (each variant's) and a job's, compiled as they run, tracing
        to all their consumers — an answer is a real run, not a toy's."""
        out: List[Tuple[Dict[str, Any], Any]] = []
        for spec in self.app.services:
            if spec.kind == "asgi" or not spec.options.get("durable"):
                continue
            runner = await self._runner(spec.name, remote=True)
            if runner.variants:
                for variant, engine in runner.variants.items():
                    out.append(({"service": spec.name, "variant": variant}, engine))
            else:
                out.append(({"service": spec.name}, runner.engine))
        for job in self.app.jobs:
            if getattr(job, "journal", None) is None or getattr(job, "steps", None) is not None:
                continue
            out.append(({"job": job.name}, job.engine()))
        return [(owner, e) for owner, e in out if getattr(e, "_journal", None) is not None]

    async def parked(self) -> Dict[str, Any]:
        """The journal's runs waiting for an answer, with their questions."""
        engines = await self._durable_engines()
        owners = {e.fingerprint: owner for owner, e in engines}
        journals = {id(e._journal): e._journal for _, e in engines}
        runs = []
        for journal in journals.values():
            for light in await asyncio.to_thread(journal.runs, "interrupted"):
                header, steps = await asyncio.to_thread(journal.read, light.run_id)
                runs.append(
                    {
                        "run_id": header.run_id,
                        "owner": owners.get(header.fingerprint),
                        "inputs": _jsonable(header.inputs),
                        "created_at": header.created_at,
                        "updated_at": header.updated_at,
                        "questions": _questions(steps),
                    }
                )
        runs.sort(key=lambda r: r["updated_at"], reverse=True)
        return {"t": "parked", "runs": runs}

    async def answer(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        """Resume a parked run with ``answers`` ({interrupt id: value}), by
        the engine whose graph it ran, and wait for it to end or park again."""
        from operonx.durable import JournalError

        run_id = str(msg.get("run_id") or "")
        answers = msg.get("answers")
        if not run_id or not isinstance(answers, dict) or not answers:
            return {"t": "answer", "status": "error", "error": 'needs "run_id" and "answers"'}
        for owner, engine in await self._durable_engines():
            try:
                header, _ = await asyncio.to_thread(engine._journal.read, run_id)
            except JournalError:
                continue
            if header.fingerprint != engine.fingerprint:
                continue
            if header.status != "interrupted":
                return {
                    "t": "answer",
                    "run_id": run_id,
                    "status": "error",
                    "error": f"run {run_id} is {header.status}, not waiting for an answer",
                }
            handle = await engine.resume(run_id, answers=answers)
            return await _resumed("answer", run_id, owner, handle)
        return {
            "t": "answer",
            "run_id": run_id,
            "status": "error",
            "error": f"no journalled service or job of this project ran {run_id}",
        }

    async def retry(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        """Run a failed journalled run again from its first failed op
        (``resume(retry_failed=True)``), what ended before the failure kept.
        By the engine of its *owner* (``service``/``variant`` or ``job``), as
        the code is now: the code was likely fixed since, so the graph may
        have changed (``allow_graph_change``)."""
        from operonx.durable import JournalError

        run_id = str(msg.get("run_id") or "")
        owner = {k: str(msg[k]) for k in ("service", "variant", "job") if msg.get(k)}
        if not run_id or not ({"service", "job"} & set(owner)):
            return {
                "t": "retry",
                "status": "error",
                "error": 'needs "run_id" and its "service" or "job"',
            }
        engines = [(o, e) for o, e in await self._durable_engines() if o == owner]
        if not engines:
            return {
                "t": "retry",
                "run_id": run_id,
                "status": "error",
                "error": f"{_owner_text(owner)} is not journalled in this project ([durable])",
            }
        ((_, engine),) = engines
        try:
            header, _ = await asyncio.to_thread(engine._journal.read, run_id)
        except JournalError:
            return {
                "t": "retry",
                "run_id": run_id,
                "status": "error",
                "error": f"the journal has no run {run_id}",
            }
        if header.status in ("running", "interrupted"):
            return {
                "t": "retry",
                "run_id": run_id,
                "status": "error",
                "error": f"run {run_id} is {header.status}, not finished",
            }
        try:
            handle = await engine.resume(run_id, retry_failed=True, allow_graph_change=True)
        except JournalError as exc:  # nothing of it failed
            return {"t": "retry", "run_id": run_id, "status": "error", "error": str(exc)}
        return await _resumed("retry", run_id, owner, handle)

    async def fork(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        """Run a journalled run again from one op, as if it had answered
        ``outputs`` (``engine.fork``), by its owner's engine as the code is
        now. The new run is a playground run (``toy=fork``), so it is kept
        as a what-if, not as traffic; it says which run and op it forked."""
        from operonx.durable import JournalError

        run_id, at = str(msg.get("run_id") or ""), str(msg.get("at") or "")
        outputs = msg.get("outputs")
        owner = {k: str(msg[k]) for k in ("service", "variant", "job") if msg.get(k)}
        if (
            not run_id
            or not at
            or not isinstance(outputs, dict)
            or not ({"service", "job"} & set(owner))
        ):
            return {
                "t": "fork",
                "status": "error",
                "error": 'needs "run_id", "at", "outputs" and its "service" or "job"',
            }
        engines = [e for o, e in await self._durable_engines() if o == owner]
        if not engines:
            return {
                "t": "fork",
                "status": "error",
                "error": f"{_owner_text(owner)} is not journalled in this project ([durable])",
            }
        ctx = tuple(msg.get("ctx") or ("main",))
        try:
            handle = await engines[0].fork(
                run_id,
                at=at,
                outputs=outputs,
                ctx=ctx,
                occurrence=int(msg.get("occurrence") or 0),
                allow_graph_change=True,
            )
        except JournalError as exc:
            return {"t": "fork", "run_id": run_id, "status": "error", "error": str(exc)}
        new_id = handle.trace.trace_id
        handle.trace.tag(origin_metadata(ORIGIN_PLAYGROUND, **owner, toy="fork"))
        reply = await _resumed("fork", new_id, owner, handle)
        reply["forked_from"] = run_id
        return reply

    # -- the loop ----------------------------------------------------------

    async def handle(self, msg: Dict[str, Any]) -> None:
        kind = msg.get("op")
        rid = msg.get("id")
        try:
            if kind == "describe":
                out = self.describe()
            elif kind == "open":
                await self.open(msg)
                return
            elif kind == "send":
                await self.send(msg)
                return
            elif kind == "end":
                self.end(msg)
                return
            elif kind == "simulate":
                await self.simulate(msg)
                return
            elif kind == "rerun":
                out = await self.rerun(msg)
            elif kind == "parked":
                out = await self.parked()
            elif kind == "answer":
                out = await self.answer(msg)
            elif kind == "retry":
                out = await self.retry(msg)
            elif kind == "fork":
                out = await self.fork(msg)
            else:
                out = {"t": "error", "text": f"unknown op {kind!r}"}
        except Exception as exc:  # noqa: BLE001 — one bad request never ends the bridge
            LOGGER.exception(f"[play] {kind} failed")
            out = {"t": "error", "sid": msg.get("sid"), "text": f"{type(exc).__name__}: {exc}"}
        if rid is not None:
            out["id"] = rid
        self.emit(out)

    async def drain(self) -> None:
        for session in list(self._sessions.values()):
            session.end_input()
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)


async def _resumed(kind: str, run_id: str, owner: Dict[str, Any], handle: Any) -> Dict[str, Any]:
    """Wait for a resumed run (and its trace) and say how it went."""
    from operonx.core.workflow_trace import unhandled

    out = await handle.result()
    ending = getattr(handle, "_scheduler_task", None)
    if ending is not None and not ending.done():
        await asyncio.wait({ending})  # its trace is with the consumers
    parked = out.get("$interrupted") if isinstance(out, dict) else None
    reply: Dict[str, Any] = {"t": kind, "run_id": run_id, "owner": owner}
    if parked:
        reply["status"] = "interrupted"
        reply["questions"] = [
            {"id": p["interrupt_id"], "op": p["op"], "payload": _jsonable(p["payload"])}
            for p in parked
        ]
    elif unhandled(handle.errors):
        reply["status"], reply["error"] = "error", _status(handle.trace)[1]
    else:
        reply["status"] = "ok"
    return reply


def _owner_text(owner: Dict[str, Any]) -> str:
    if "job" in owner:
        return f"job {owner['job']}"
    variant = f" ({owner['variant']})" if owner.get("variant") else ""
    return f"service {owner.get('service')}{variant}"


def _questions(steps: List[Any]) -> List[Dict[str, Any]]:
    """The questions a parked run waits on: each journalled question
    (``PARKED``) whose execution has not ended since."""
    from operonx.durable.journal import END, PARKED

    ended = {(s.op, s.ctx, s.occurrence, s.parent) for s in steps if s.index == END}
    return [
        {"id": s.event[0], "op": s.op, "payload": _jsonable(s.event[1])}
        for s in steps
        if s.index == PARKED and (s.op, s.ctx, s.occurrence, s.parent) not in ended
    ]


def _find_op(graph: Any, name: str) -> Any:
    """An op of *graph* (nested graphs included) by name or full name."""
    for op_name, op in (getattr(graph, "_ops", None) or {}).items():
        if name in (op_name, getattr(op, "full_name", None)):
            return op
        inner = _find_op(op, name) if getattr(op, "_ops", None) else None
        if inner is not None:
            return inner
    return None


async def serve_stdio(app: Any) -> None:
    """Read requests from stdin, write events to stdout, until stdin ends.

    stdout carries the protocol and nothing else. The protocol keeps a
    private copy of file descriptor 1 and fd 1 itself becomes stderr, so
    anything else that writes there — ``print``, a log handler that
    captured ``sys.stdout`` at import — lands in the log instead.
    """
    sys.stdout.flush()
    proto = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    lock = threading.Lock()

    def emit(event: Dict[str, Any]) -> None:
        line = json.dumps(event, default=repr)
        with lock:
            proto.write(line + "\n")
            proto.flush()

    loop = asyncio.get_running_loop()
    inbox: asyncio.Queue = asyncio.Queue()

    def reader() -> None:
        for line in sys.stdin:
            loop.call_soon_threadsafe(inbox.put_nowait, line)
        loop.call_soon_threadsafe(inbox.put_nowait, None)

    threading.Thread(target=reader, daemon=True, name="operonx-play-stdin").start()
    bridge = Bridge(app, emit)
    emit({"t": "ready", "protocol": PROTOCOL, "project": app.name})
    pending: set = set()
    while True:
        line = await inbox.get()
        if line is None:
            break
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            emit({"t": "error", "text": "not JSON"})
            continue
        if not isinstance(msg, dict):
            continue
        # a rerun or an open may take a while; the bridge keeps reading
        task = asyncio.ensure_future(bridge.handle(msg))
        pending.add(task)
        task.add_done_callback(pending.discard)
    if pending:
        await asyncio.gather(*list(pending), return_exceptions=True)
    await bridge.drain()


def main(argv: Optional[List[str]] = None) -> int:
    from .application import Application

    parser = argparse.ArgumentParser(prog="operonx play", description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", default=".", help="the project (an operonx.toml at or above it)")
    args = parser.parse_args(argv)
    app = Application.find(args.root)
    app.bootstrap()
    asyncio.run(serve_stdio(app))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
