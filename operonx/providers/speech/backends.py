"""The backends of a ``speech:`` resource.

Each takes and gives 16-bit little-endian PCM, mono, at the resource's ``sample_rate``.

* :class:`KServeSpeech` (``kserve``, stt): a KServe v2 model over HTTP, the audio sent as one
  binary FP32 tensor and the text (and the embedding, when the model gives one) read back as
  binary tensors: the call bot's recogniser.
* :class:`OpenAISpeech` (``openai``, stt and tts): ``POST /audio/transcriptions`` and
  ``POST /audio/speech``.
* :class:`SileroVad` (``onnx``, vad): a Silero model run in the process. The state of one
  stream is a :class:`VadState`, kept in a ``session`` and handed to each call.
* :class:`FakeSpeech` (``fake``): scripted, no network.

A failure keeps what the map reads: an HTTP status (``httpx.HTTPStatusError``), a timeout, a
connection error. Audio the backend cannot take raises ``ParserError`` (``invalid``).
"""

from __future__ import annotations

import asyncio
import json
import struct
from typing import Any, Dict, List, Optional

from operonx.core.exceptions import ParserError
from operonx.core.loggings import LOGGER
from operonx.providers.speech.config import SpeechConfig

__all__ = ["FakeSpeech", "KServeSpeech", "OpenAISpeech", "SileroVad", "VadState", "pcm_samples"]


def pcm_samples(audio: bytes) -> Any:
    """16-bit PCM bytes as float32 samples in [-1, 1] (numpy)."""
    import numpy as np

    if not isinstance(audio, (bytes, bytearray, memoryview)):
        raise ParserError(
            f"speech takes 16-bit PCM bytes, got {type(audio).__name__}",
            type(audio).__name__,
            "pcm16",
        )
    if len(audio) % 2:
        raise ParserError(
            f"16-bit PCM has an even number of bytes, got {len(audio)}", f"{len(audio)} bytes",
            "pcm16",
        )  # fmt: skip
    return np.frombuffer(bytes(audio), dtype="<i2").astype(np.float32) / 32768.0


def _not_this_verb(config: SpeechConfig, verb: str) -> NotImplementedError:
    return NotImplementedError(
        f"a speech: resource with api_type {config.api_type.value} does not do {verb}"
    )


class _Http:
    """One ``httpx.AsyncClient`` per event loop, made on first use."""

    def __init__(self, config: SpeechConfig) -> None:
        self.config = config
        self._clients: Dict[Any, Any] = {}

    def _client(self) -> Any:
        import httpx

        loop = asyncio.get_running_loop()
        client = self._clients.get(id(loop))
        if client is None:
            limits = {}
            if self.config.keepalive is not None:
                limits["limits"] = httpx.Limits(
                    max_connections=max(100, self.config.keepalive),
                    max_keepalive_connections=self.config.keepalive,
                )
            client = httpx.AsyncClient(
                timeout=self.config.timeout, verify=self.config.verify_ssl, **limits
            )
            self._clients[id(loop)] = client
        return client

    def _url(self, path: str) -> str:
        return f"{(self.config.base_url or '').rstrip('/')}{path}"

    @staticmethod
    def _checked(response: Any) -> Any:
        response.raise_for_status()  # a status is the failure's type (401 denied, 429 limit...)
        return response

    async def tts(self, text: str, voice: Optional[str] = None) -> bytes:
        raise _not_this_verb(self.config, "tts")

    async def stt(self, audio: bytes, language: Optional[str] = None) -> Dict[str, Any]:
        raise _not_this_verb(self.config, "stt")

    def vad(self, frame: bytes, state: "VadState") -> Optional[Dict[str, Any]]:
        raise _not_this_verb(self.config, "vad")


class KServeSpeech(_Http):
    """stt on a KServe v2 model: ``POST {base_url}/v2/models/{model}[/versions/{v}]/infer``.

    The body is a JSON header and the audio as raw little-endian FP32 (the binary data
    extension); the answer's header length is in ``inference-header-content-length``, and its
    tensors follow it in the order the header lists them. A BYTES tensor is a 4-byte length and
    UTF-8. A server that answers plain JSON is read from ``data``. Besides 16-bit PCM, the
    audio may be the float samples themselves (a numpy array in [-1, 1]): they are sent as
    they are, for a caller that scales its PCM its own way."""

    async def stt(self, audio: Any, language: Optional[str] = None) -> Dict[str, Any]:
        import numpy as np

        if isinstance(audio, np.ndarray) and audio.dtype.kind == "f":
            samples = audio.reshape(-1)
        else:
            samples = pcm_samples(audio)
        if samples.size == 0:  # nothing said: nothing sent (the call bot's STTOp)
            return {"text": "", "segments": [], "embedding": None}
        c = self.config
        names = c.tensors
        raw = np.ascontiguousarray(samples, dtype="<f4").tobytes()
        header = json.dumps(
            {
                "inputs": [
                    {
                        "name": names["audio"],
                        "shape": [1, int(samples.size)],
                        "datatype": "FP32",
                        "parameters": {"binary_data_size": len(raw)},
                    }
                ],
                "outputs": [
                    {"name": names[k], "parameters": {"binary_data": True}}
                    for k in ("text", "embedding")
                    if names.get(k) and (k != "embedding" or c.ask_embedding)
                ],
            }
        ).encode()
        model = c.model or "asr"
        path = f"/v2/models/{model}" + (f"/versions/{c.version}" if c.version else "") + "/infer"
        response = self._checked(
            await self._client().post(
                self._url(path),
                content=header + raw,
                headers={
                    **{k.lower(): v for k, v in c.headers.items()},
                    "content-type": "application/octet-stream",
                    "inference-header-content-length": str(len(header)),
                },
            )
        )
        try:
            return self._read(response.content, response.headers)
        except (ValueError, KeyError, struct.error) as e:
            raise ParserError(
                f"the answer of {model} is not a KServe v2 inference: {e}",
                response.content[:300].decode("utf-8", "replace"),
                "kserve",
                e,
            ) from e

    def _read(self, content: bytes, headers: Any) -> Dict[str, Any]:
        import numpy as np

        names = self.config.tensors
        size = int(headers.get("inference-header-content-length") or 0)
        head = json.loads(content[:size] if size else content)
        out: Dict[str, Any] = {"text": "", "segments": [], "embedding": None}
        offset = size
        for o in head.get("outputs", []):
            n = int((o.get("parameters") or {}).get("binary_data_size") or 0)
            chunk, offset = content[offset : offset + n], offset + n
            if o.get("name") == names.get("text"):
                if n >= 4:
                    (length,) = struct.unpack_from("<I", chunk, 0)
                    out["text"] = chunk[4 : 4 + length].decode("utf-8", "replace").strip()
                else:
                    data = o.get("data") or [""]
                    value = data[0]
                    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else value
                    out["text"] = str(text).strip()
            elif o.get("name") == names.get("embedding"):
                out["embedding"] = self._embedding(o, chunk, n)
        return out

    def _embedding(self, o: Dict[str, Any], chunk: bytes, n: int) -> Any:
        """The embedding tensor, squeezed; ``None`` (and a warning) when it is not the shape it
        says: the transcript beside it is kept, as a model that gave no embedding."""
        import numpy as np

        try:
            if n:
                arr = np.frombuffer(chunk, dtype="<f4").reshape(o["shape"])
            elif o.get("data") and o.get("shape"):
                arr = np.asarray(o["data"], dtype=np.float32).reshape(o["shape"])
            else:
                return None
        except (ValueError, KeyError, TypeError) as e:
            LOGGER.warning(
                f"[speech:{self.config.model or 'asr'}] the embedding {o.get('name')!r} is not "
                f"shaped {o.get('shape')!r} ({e}); the transcript is kept, the embedding is None"
            )
            return None
        return np.squeeze(arr)


class OpenAISpeech(_Http):
    """stt and tts on an OpenAI-compatible API: ``POST /audio/transcriptions`` (the audio as a
    WAV file, ``response_format=verbose_json`` for the segments) and ``POST /audio/speech``
    (``response_format=pcm``)."""

    def _auth(self) -> Dict[str, str]:
        auth = {"Authorization": f"Bearer {self.config.api_key}"} if self.config.api_key else {}
        return {**auth, **self.config.headers}

    async def stt(self, audio: bytes, language: Optional[str] = None) -> Dict[str, Any]:
        pcm_samples(audio)  # the format is checked before anything is sent
        c = self.config
        data = {"model": c.model or "whisper-1", "response_format": "verbose_json"}
        if language or c.language:
            data["language"] = language or c.language
        response = self._checked(
            await self._client().post(
                self._url("/audio/transcriptions"),
                data=data,
                files={"file": ("audio.wav", _wav(bytes(audio), c.sample_rate), "audio/wav")},
                headers=self._auth(),
            )
        )
        try:
            body = response.json()
            segments = [
                {"start": s.get("start"), "end": s.get("end"), "text": s.get("text", "")}
                for s in body.get("segments") or []
            ]
            return {"text": str(body["text"]).strip(), "segments": segments, "embedding": None}
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise ParserError(
                f"the answer is not a transcription: {e}", response.text[:300], "json", e
            ) from e

    async def tts(self, text: str, voice: Optional[str] = None) -> bytes:
        c = self.config
        response = self._checked(
            await self._client().post(
                self._url("/audio/speech"),
                json={
                    "model": c.model or "tts-1",
                    "input": text,
                    "voice": voice or c.voice or "alloy",
                    "response_format": "pcm",
                },
                headers=self._auth(),
            )
        )
        return response.content


def _wav(pcm: bytes, rate: int) -> bytes:
    """16-bit mono PCM in a WAV file."""
    head = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, 1, rate, rate * 2, 2, 16,
        b"data", len(pcm),
    )  # fmt: skip
    return head + pcm


class VadState:
    """The state of one audio stream under ``vad``: the model's own, the frames of the
    utterance being heard, and where the stream is. Made with no arguments, so a ``Session``
    field can hold it (``fields={"vad": VadState}``)."""

    def __init__(self) -> None:
        self.model: Any = None  # Silero's recurrent state
        self.context: Any = None  # the last samples of the previous frame
        self.pending = b""  # bytes not yet a whole frame
        self.sample = 0  # samples heard since the stream began
        self.heard: List[bytes] = []  # the frames of the utterance being heard
        self.started: Optional[int] = None  # its first sample
        self.silent_from = 0  # the sample its silence began at, 0 while speech goes on


class SileroVad:
    """vad with a Silero ONNX model (onnxruntime, ``pip install operonx[onnx]``), on frames of
    512 samples at 16 kHz.

    An utterance starts on a frame whose speech probability is ``threshold`` or more, and ends
    after ``min_silence_ms`` below ``neg_threshold`` (or at ``max_speech_ms``). One that is
    shorter than ``min_speech_ms`` is dropped. The probability is asked of
    :meth:`probability`, so the state machine is the same whatever answers it."""

    FRAME = 512
    CONTEXT = 64

    def __init__(self, config: SpeechConfig) -> None:
        if config.sample_rate != 16000:
            raise ValueError("a Silero vad takes 16 kHz audio: sample_rate: 16000")
        self.config = config
        self._session: Any = None

    async def stt(self, audio: bytes, language: Optional[str] = None) -> Dict[str, Any]:
        raise _not_this_verb(self.config, "stt")

    async def tts(self, text: str, voice: Optional[str] = None) -> bytes:
        raise _not_this_verb(self.config, "tts")

    def _model(self) -> Any:
        if self._session is None:
            if not self.config.model_path:
                raise ValueError("an onnx speech: resource needs model_path: (silero_vad.onnx)")
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.intra_op_num_threads = 1
            self._session = ort.InferenceSession(
                self.config.model_path, options, providers=["CPUExecutionProvider"]
            )
        return self._session

    def probability(self, samples: Any, state: VadState) -> float:
        """Silero's speech probability of one frame; moves the stream's model state."""
        import numpy as np

        if state.model is None:
            state.model = np.zeros((2, 1, 128), dtype=np.float32)
            state.context = np.zeros((1, self.CONTEXT), dtype=np.float32)
        x = np.concatenate([state.context, samples.reshape(1, -1)], axis=1).astype(np.float32)
        prob, state.model = self._model().run(
            ["output", "stateN"],
            {"input": x, "state": state.model, "sr": np.array(16000, dtype=np.int64)},
        )
        state.context = x[:, -self.CONTEXT :]
        return float(prob[0][0])

    def vad(self, frame: bytes, state: VadState) -> Optional[Dict[str, Any]]:
        """Hear *frame*; the utterance it ends, if it ends one: ``{utterance, start, end}``
        (``start`` and ``end`` in milliseconds from the stream's start)."""
        pcm_samples(frame)  # the format is checked
        c = self.config
        data = state.pending + bytes(frame)
        size = self.FRAME * 2
        whole, state.pending = len(data) - len(data) % size, data[len(data) - len(data) % size :]
        ended = None
        for at in range(0, whole, size):
            chunk = data[at : at + size]
            prob = self.probability(pcm_samples(chunk), state)
            state.sample += self.FRAME
            if state.started is None:
                if prob >= c.threshold:
                    state.started, state.heard, state.silent_from = (
                        state.sample - self.FRAME,
                        [chunk],
                        0,
                    )
                continue
            state.heard.append(chunk)
            if prob < c.neg_threshold:
                state.silent_from = state.silent_from or state.sample
                silence_ms = (state.sample - state.silent_from) * 1000 / 16000
                if silence_ms >= c.min_silence_ms:
                    ended = self._end(state) or ended
            else:
                state.silent_from = 0
                if len(state.heard) * self.FRAME * 1000 / 16000 >= c.max_speech_ms:
                    ended = self._end(state) or ended
        return ended

    def _end(self, state: VadState) -> Optional[Dict[str, Any]]:
        start, heard = state.started, b"".join(state.heard)
        end = state.silent_from or state.sample
        state.started, state.heard, state.silent_from = None, [], 0
        speech = heard[: (end - start) * 2]
        if len(speech) / 2 * 1000 / 16000 < self.config.min_speech_ms:
            return None
        return {"utterance": speech, "start": start * 1000 // 16000, "end": end * 1000 // 16000}


class FakeSpeech:
    """Scripted answers, no network: ``script`` entries in order, the last repeating. stt
    gives the entry's ``text``; tts the entry's ``audio`` (text, encoded); vad ends an
    utterance on a frame of all zero bytes after one that is not. ``{error: "timeout"}``
    raises what that failure would. ``calls`` keeps what each call was given."""

    def __init__(self, config: SpeechConfig) -> None:
        self.config = config
        self.script: List[Any] = list(config.script or [{}])
        self.calls: List[Dict[str, Any]] = []
        self._next = 0

    def _entry(self, **call: Any) -> Dict[str, Any]:
        self.calls.append(call)
        entry = self.script[min(self._next, len(self.script) - 1)]
        self._next += 1
        error = entry.get("error")
        if error == "timeout":
            raise TimeoutError("fake speech: scripted timeout")
        if error == "transport":
            raise ConnectionError("fake speech: scripted transport failure")
        return entry

    async def stt(self, audio: bytes, language: Optional[str] = None) -> Dict[str, Any]:
        pcm_samples(audio)
        entry = self._entry(verb="stt", audio=audio, language=language)
        return {
            "text": entry.get("text", ""),
            "segments": entry.get("segments", []),
            "embedding": entry.get("embedding"),
        }

    async def tts(self, text: str, voice: Optional[str] = None) -> bytes:
        entry = self._entry(verb="tts", text=text, voice=voice)
        return str(entry.get("audio", "")).encode()

    def vad(self, frame: bytes, state: VadState) -> Optional[Dict[str, Any]]:
        pcm_samples(frame)
        self.calls.append({"verb": "vad", "frame": frame})
        n = len(frame) // 2
        start, state.sample = state.sample, state.sample + n
        if any(frame):
            if state.started is None:
                state.started = start
            state.heard.append(bytes(frame))
            return None
        if state.started is None:
            return None
        out = {
            "utterance": b"".join(state.heard),
            "start": state.started * 1000 // self.config.sample_rate,
            "end": start * 1000 // self.config.sample_rate,
        }
        state.started, state.heard = None, []
        return out
