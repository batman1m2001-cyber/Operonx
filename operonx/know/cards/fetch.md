# fetch

Documents kept for retrieval, by their ids, in the order of the ids (`DocFetchOp`).

## Use when
- After `search`: turn the ids it found into the documents.

## Not when
- By likeness: `search`. The project's own rows: `store`.
- Bytes (a file): `blob`.

<!-- facts -->

## Config
```yaml file=resources.yaml
doc:docs:
  api_type: memory  # tests; postgres, mongo, redis for real
  collection: docs
  documents: [{id: a, text: "Refunds take 5 days"}]
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, bootstrap, graph
from operonx.providers.ops import DocFetchOp


@graph
def read(ids):
    got = DocFetchOp.of(resource="doc:docs", ids=ids)
    START >> got >> END


bootstrap()
out = asyncio.run(ExecOp(read, params={"ids": None}).run(inputs={"ids": ["a", "z"]}))
assert out["rows"][0]["text"] == "Refunds take 5 days" and out["missing"] == ["z"]
```

## Pitfalls
- An id with no document is in `missing`, not a failure. Check it.

<!-- neighbours: search, store, blob -->
