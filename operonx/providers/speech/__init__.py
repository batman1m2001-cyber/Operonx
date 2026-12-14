"""The backends of a ``speech:<name>`` resource: audio to text, text to audio, finding speech.

Its block is :class:`operonx.providers.ops.speech.SpeechOp`. Built: ``kserve`` (stt),
``openai`` (stt, tts), ``onnx`` (vad, a Silero model; ``pip install operonx[onnx]``) and
``fake``. ``onnx`` is a backend, not a kind.
"""

from typing import Any

from operonx.providers.speech.backends import VadState
from operonx.providers.speech.config import SpeechConfig, SpeechType

__all__ = ["SpeechConfig", "SpeechType", "VadState", "create_speech"]


def create_speech(config: SpeechConfig) -> Any:
    """The backend a ``speech:`` resource names.

    Raises:
        ValueError: For an ``api_type`` that is not a speech backend.
    """
    from operonx.providers.speech import backends

    made = {
        SpeechType.KSERVE: backends.KServeSpeech,
        SpeechType.OPENAI: backends.OpenAISpeech,
        SpeechType.ONNX: backends.SileroVad,
        SpeechType.FAKE: backends.FakeSpeech,
    }.get(config.api_type)
    if made is None:
        raise ValueError(f"Unsupported speech backend: {config.api_type}")
    return made(config)
