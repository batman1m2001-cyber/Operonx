# speech

Audio to text (stt), text to audio (tts), and finding speech in audio (vad).

## Use when
- A call or a recording: hear it, say an answer, cut it into utterances.

## Not when
- Text of an image: `ocr`.
- Text to text: `llm`.

<!-- facts -->

## Config
```yaml file=resources.yaml
speech:ear:
  api_type: fake  # real: kserve, openai, onnx
  script: [{text: "da vang"}]
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, bootstrap, graph
from operonx.providers.ops.speech import SpeechOp


@graph
def hear(audio):
    heard = SpeechOp.of(resource="speech:ear", verb="stt", audio=audio)
    START >> heard >> END


bootstrap()
pcm = b"\x00\x00" * 160  # 16-bit mono PCM
out = asyncio.run(ExecOp(hear, params={"audio": None}).run(inputs={"audio": pcm}))
assert out["text"] == "da vang"
```

## Pitfalls
- Audio is 16-bit PCM, mono, at the resource's `sample_rate`.
- `vad` keeps state between frames on a `board`: pass `board=CallBoard` (a `VadState` field).
- A per-packet block is hot (`transient=True`): nothing goes between two hot blocks.

<!-- neighbours: ocr, llm, board -->
