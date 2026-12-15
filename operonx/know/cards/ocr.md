# ocr

An image or a page to text.

## Use when
- You need the text of a photo, a scan or a receipt.

## Not when
- The image needs a judgement or a description: `llm` with the image.
- Audio to text: `speech` (verb stt).

<!-- facts -->

## Config
```yaml file=resources.yaml
ocr:receipts:
  api_type: fake  # a real server: api_type: http
  script: [{text: "Total 1.250.000 VND"}]
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, bootstrap, graph
from operonx.providers.ops.ocr import OcrOp


@graph
def read(image):
    seen = OcrOp.of(resource="ocr:receipts", image=image)
    START >> seen >> END  # text, and blocks [{text, box}]


bootstrap()
out = asyncio.run(ExecOp(read, params={"image": None}).run(inputs={"image": b"\x89PNG"}))
assert out["text"] == "Total 1.250.000 VND"
```

## Pitfalls
- `image` is bytes. Not an image the backend can read: `invalid`.
- A read may be memoised (`cache=`); no retry unless asked.

<!-- neighbours: llm, speech, blob -->
