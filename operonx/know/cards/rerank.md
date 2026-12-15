# rerank

Orders documents by how well they answer a query (`RerankOp`).

## Use when
- After `search`: put the best of the hits first, or drop the weak ones.

## Not when
- You find documents in an index: `search`.
- You score one text alone: `decide`.

<!-- facts -->

## Config
```yaml file=resources.yaml
rerank:bge:
  api_type: tei  # or vllm, pinecone, hf, onnx
  base_url: ${RERANK_URL}
```

## Example
Not run in the tests: it needs a rerank server.
```python norun
from operonx import END, START, graph
from operonx.providers.ops import RerankOp


@graph
def best(query, documents):
    ranked = RerankOp.of(resource="rerank:bge", query=query, documents=documents,
                         top_k=3)  # out: reranks
    START >> ranked >> END
```

## Pitfalls
- `threshold` drops what scores below it; `top_k` keeps the best few.

<!-- neighbours: search, embed, fetch -->
