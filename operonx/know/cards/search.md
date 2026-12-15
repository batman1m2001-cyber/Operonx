# search

Finds by likeness in a vector index, and writes to it.
<!-- requires: faiss -->

## Use when
- Documents like this one, by a vector.

## Not when
- By id: `fetch`. The project's rows: `store`.
- The hits' text: `search` gives ids, `fetch` the documents.

<!-- facts -->

## Config
```yaml file=resources.yaml
vector:docs:
  api_type: faiss  # pgvector, qdrant
  metric: ip
  dim: 2
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, bootstrap, graph
from operonx.providers.ops import VectorSearchOp, VectorUpsertOp


@graph
def put_and_find(q):
    put = VectorUpsertOp.of(resource="vector:docs", ids=[1, 2],
                            vectors=[[1.0, 0.0], [0.0, 1.0]])
    hits = VectorSearchOp.of(resource="vector:docs", query_vector=q, top_k=1)
    START >> put >> hits >> END


bootstrap()
out = asyncio.run(ExecOp(put_and_find, params={"q": None}).run(inputs={"q": [0.9, 0.1]}))
assert out["ids"] == [1]
```

## Pitfalls
- The index holds no text: keep it in a `doc:` resource.
- FAISS: ids are integers, and it cannot `filter`.
- A delete takes `ids` or `filter`, not both.

<!-- neighbours: fetch, embed, rerank -->
