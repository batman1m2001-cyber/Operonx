# embed

Texts to vectors (`EmbeddingOp`).

## Use when
- You index texts for `search`, or compare texts by meaning.

## Not when
- You order a few documents for a query: `rerank`.
- You classify a text: `decide`.

<!-- facts -->

## Config
```yaml file=resources.yaml
embed:bge:
  api_type: openai  # or azure, gemini, tei, vllm, hf, onnx, triton
  api_key: ${EMBED_API_KEY}
  model: text-embedding-3-small
```

## Example
Not run in the tests: it needs an embedding server.
```python norun
from operonx import END, START, graph
from operonx.providers.ops import EmbeddingOp, VectorUpsertOp


@graph
def index(ids, texts):
    emb = EmbeddingOp.of(resource="embed:bge", texts=texts)  # out: embeddings
    put = VectorUpsertOp.of(resource="vector:docs", ids=ids, vectors=emb["embeddings"])
    START >> emb >> put >> END
```

## Pitfalls
- Index and query with the same `embed:` resource: vectors of two models do not mix.
- `texts` is a list; `embeddings` has one vector per text, in order.
- One text (a query): `text=` gives one `embedding`.

<!-- neighbours: search, rerank -->
