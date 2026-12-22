# reply

The answer to whoever started the run, whole or as a stream.

## Use when
- A graph streams pieces to its caller: `egress(item=...)` per piece.
- Your own per-packet block: `@reply(transient=True)` (hot).

## Not when
- One answer at the end: no door; what is wired to `END` is it.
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

```python file=main.py
from operonx import END, START, graph
from operonx.app import ServiceOp, http, operon
from operonx.app.serve import egress
from operonx.providers.ops import LLMOp


@graph
def story():
    s = LLMOp.of(resource="assistant", prompt="A story", stream=True)
    out = egress(item=s["content"])
    START >> s >> out >> END


@operon
def demo():
    ServiceOp("story", http("GET", "/story", sse=True), graph=story)
```

```toml file=operonx.toml
[project]
app = "main:demo"
```

```python
from starlette.testclient import TestClient

from operonx.app import Application

with TestClient(Application.find().asgi()) as client:
    assert "event: done" in client.get("/story").text
```

## Pitfalls
- A graph that sends with `egress` answers only with what it sent.
- A reply that cannot be sent never fails the run.

<!-- neighbours: trigger, notify -->
