# reply

The answer to whoever started the run, whole or as a stream.

## Use when
- A graph streams pieces to its caller: `egress(item=...)` per piece.
- A per-packet block of your own: `@reply` with `transient=True` (hot).

## Not when
- One answer at the end: no door. The outputs wired to `END` are the answer.
- Someone outside, one way: `notify`. Another graph: `queue`.

<!-- facts -->

## Config
None. On `http(..., sse=True)` each piece is one server-sent event.

## Example
```yaml file=resources.yaml
llm:assistant:
  api_type: openai
  api_key: ${LLM_API_KEY}
  base_url: ${LLM_BASE_URL}
  model: gpt-4o-mini
```

```python
from starlette.testclient import TestClient

from operonx import END, START, bootstrap, graph
from operonx.app import Application, ServiceOp, http
from operonx.app.serve import egress
from operonx.providers.ops import LLMOp


@graph
def story(topic):
    s = LLMOp.of(resource="assistant", prompt="A story about {topic}", stream=True, topic=topic)
    out = egress(item=s["content"])  # each piece
    START >> s >> out >> END


bootstrap()
svc = ServiceOp("story", http("GET", "/story/{topic}", sse=True), graph=story)
with TestClient(Application("demo", services=[svc]).asgi()) as client:
    assert "event: done" in client.get("/story/cats").text
```

## Pitfalls
- A graph that sends with `egress` answers only with what it sent.
- A reply that cannot be sent never fails the run.

<!-- neighbours: trigger, notify -->
