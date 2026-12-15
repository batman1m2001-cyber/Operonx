# blob

Bytes kept by key: a file, a recording, an export.

## Use when
- The data is bytes (an image, audio, a PDF) and you read it back by key.

## Not when
- The data is rows or records: `store`.
- You search it by likeness: `search`.

<!-- facts -->

## Config
```yaml file=resources.yaml
blob:proofs:
  api_type: local  # s3 is to come
  root: data/proofs
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, bootstrap, graph
from operonx.providers.ops.blob import BlobOp


@graph
def keep(name, photo):
    kept = BlobOp.of(resource="blob:proofs", verb="put", key=name, data=photo)
    START >> kept >> END  # ref: {key, size, type}


@graph
def read(name):
    got = BlobOp.of(resource="blob:proofs", verb="get", key=name)
    START >> got >> END


bootstrap()
asyncio.run(
    ExecOp(keep, params={"name": None, "photo": None}).run(
        inputs={"name": "a.png", "photo": b"\x89PNG"}
    )
)
out = asyncio.run(ExecOp(read, params={"name": None}).run(inputs={"name": "a.png"}))
assert out["data"] == b"\x89PNG"
```

## Pitfalls
- `get` of a key that is not there fails with `not_found`.
- A key outside the root fails with `denied`.
- `put` takes `data` (bytes) or `path` (a file), not both.

<!-- neighbours: store, fetch -->
