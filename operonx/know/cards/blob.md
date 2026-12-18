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
    got = BlobOp.of(resource="blob:proofs", verb="get", key=name)
    START >> kept >> got >> END  # ref: key, size, type


bootstrap()
g = ExecOp(keep, params={"name": None, "photo": None})
out = asyncio.run(g.run(inputs={"name": "a.png", "photo": b"x"}))
assert out["data"] == b"x"
```

## Pitfalls
- `get` of a missing key fails with `not_found`; a key outside the root: `denied`.
- `put` takes `data` (bytes) or `path` (a file), not both.
- `list` with `delimiter="/"` lists one folder (`prefixes` below), opening no file.
- `runs:<job>` keeps files in the job run an item runs in.

<!-- neighbours: store, fetch -->
