"""Speech resource configuration (``speech:<name>``)."""

from enum import Enum
from typing import Any, ClassVar, Dict, List, Optional

from operonx.core.utils import YamlModel


class SpeechType(Enum):
    """The backends a ``speech:`` resource can name (``docs/V2_BLOCK_CONTRACTS.md``,
    ``speech``): ``kserve`` (stt: a KServe v2 model, binary tensors), ``openai`` (stt and tts:
    an OpenAI-compatible ``/audio`` API), ``onnx`` (vad: a Silero model run in the process),
    ``fake`` (scripted, no network)."""

    KSERVE = "kserve"
    OPENAI = "openai"
    ONNX = "onnx"
    FAKE = "fake"


class SpeechConfig(YamlModel):
    """Audio to text, text to audio, finding speech in audio: ``speech:stt``.

    ::

        speech:stt:                     # the call bot's recogniser
          api_type: kserve
          base_url: https://asr.internal
          model: fastconformer_asr
          headers: {x-api-key: ${STT_API_KEY}}

        speech:voice:
          api_type: openai
          base_url: https://api.openai.com/v1
          api_key: ${OPENAI_API_KEY}
          model: gpt-4o-mini-tts
          voice: alloy

        speech:vad:
          api_type: onnx
          model_path: models/silero_vad.onnx

    Audio is 16-bit little-endian PCM, mono, at ``sample_rate``, both ways.

    Attributes:
        api_type: Which backend to build.
        base_url: kserve and openai: where the API is (``/v2/models/...`` or ``/audio/...``
            is joined to it).
        api_key: openai: sent as ``Authorization: Bearer``.
        headers: Sent with every call (a key from the environment goes here, as ``${VAR}``).
        timeout: Seconds one call may take before it fails with type ``timeout``.
        verify_ssl: kserve and openai: check the server's TLS certificate (the default);
            ``false`` for a host whose certificate the image cannot check.
        keepalive: kserve and openai: how many connections stay open between calls (httpx
            keeps 20 when unset); more for a recogniser many calls use at once.
        model: kserve: the model's name; openai: the model asked for.
        version: kserve: the model's version, when the server has several.
        tensors: kserve: the names of the audio input and of the text and embedding outputs.
        ask_embedding: kserve: ask the model for its embedding output too (the default);
            ``false`` asks for the text alone, and ``embedding`` is None.
        voice: tts: the voice when the block gives none.
        language: stt: the language when the block gives none.
        sample_rate: Of the PCM audio in and out.
        model_path: onnx: the Silero VAD model file.
        threshold: vad: the speech probability that starts an utterance.
        neg_threshold: vad: the probability below which a frame is silence.
        min_silence_ms: vad: the silence that ends an utterance.
        min_speech_ms: vad: an utterance shorter than this is dropped.
        max_speech_ms: vad: an utterance this long ends here.
        script: fake: what each call gives, in order, the last repeating: a mapping with
            ``text`` (stt), ``audio`` (tts, text that is encoded), or ``{error: ...}``.
    """

    _category: ClassVar[str] = "speech"

    api_type: SpeechType = SpeechType.KSERVE
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    headers: Dict[str, str] = {}
    timeout: float = 30.0
    verify_ssl: bool = True
    keepalive: Optional[int] = None
    model: Optional[str] = None
    version: Optional[str] = None
    tensors: Dict[str, str] = {
        "audio": "AUDIO_SIGNAL",
        "text": "TRANSCRIPT",
        "embedding": "EMBEDDING",
    }
    ask_embedding: bool = True
    voice: Optional[str] = None
    language: Optional[str] = None
    sample_rate: int = 16000
    model_path: Optional[str] = None
    threshold: float = 0.5
    neg_threshold: float = 0.35
    min_silence_ms: int = 500
    min_speech_ms: int = 60
    max_speech_ms: int = 45000
    script: Optional[List[Any]] = None
