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
  timeout: ${EMBED_TIMEOUT:30}  # seconds per request
  embed_batch_size: 32  # texts per request; unset: the whole list
  retry:  # each request; only timeouts, 429, 5xx, no connection
    max_attempts: ${EMBED_ATTEMPTS:3}
    initial: 1
```

## Example
```python norun
from operonx import END, START, graph
from operonx.providers.ops import EmbeddingOp


@graph
def vectors(texts):
    emb = EmbeddingOp.of(resource="embed:bge", texts=texts)  # out: embeddings
    START >> emb >> END
```

## Pitfalls
- Retry, timeout and batches are the resource's, the same on every `api_type`;
  `operonx know resource embed:vllm` lists every field.
- A block's `retry=` does not retry an error the resource already retried.
- `text=` gives one `embedding`.
- `emb["usage"]`: the service's `prompt_tokens`, `requests`; a job sums it in
  `by_kind["embed"]`.

<!-- neighbours: search, rerank -->
<!-- also: EmbeddingOp, EmbeddingConfig, embedding, embeddings, vectors, embedding usage -->
