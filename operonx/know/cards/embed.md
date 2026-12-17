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
embed:bge:  # an OpenAI-style server
  api_type: vllm  # the whole endpoint (openai: the root .../v1)
  base_url: ${EMBED_URL:http://127.0.0.1:8000}/v1/embeddings
  api_key: ${EMBED_API_KEY:}
  model: bge-m3
  dimensions: 1024  # vllm needs it
```

## Example
```python norun
from operonx import END, START, Retry, Timeout, graph
from operonx.core.policy import failure_type
from operonx.providers.ops import EmbeddingOp

AGAIN = ("timeout", "transport", "limit")  # no answer, 5xx, 429


@graph
def vectors(texts):
    emb = EmbeddingOp.of(resource="embed:bge", texts=texts,  # out: embeddings
                         retry=Retry(max_attempts=3, initial=1, jitter=False,
                                     on=lambda e: failure_type(e) in AGAIN),
                         timeout=Timeout(run=30))  # per attempt
    START >> emb >> END
```

## Pitfalls
- Retry, timeout: on the block (the resource's: `triton` only), `on=` as above:
  plain `Retry()` misses a 5xx inside the op's error.
- One request per run (`triton` batches): cut the list yourself.
- `openai` retries twice itself: `vllm` when attempts count.
- `text=` gives one `embedding`.

<!-- neighbours: search, rerank -->
<!-- also: EmbeddingOp, EmbeddingConfig, embedding, embeddings, vectors -->
