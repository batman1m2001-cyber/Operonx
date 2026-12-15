# trigger

What starts a run and hands it its input, or gives a running graph its items.

## Use when
- A stream: a websocket or a call sends many items into one run (`ingress()`).
- A per-packet block of your own: `@trigger(transient=True)` (hot).

## Not when
- One input, one answer: no door. The graph's parameters are the input.
- A clock starts the run: `JobOp(..., schedule=schedule(...))`.
- A job drains a queue: `JobOp(..., items=QUEUE)`.

<!-- facts -->

## Config
None. The entry names the listener: `http`, `websocket`, `webhook`.

## Example
```python
from starlette.testclient import TestClient

from operonx import END, START, graph, transform
from operonx.app import Application, ServiceOp, websocket
from operonx.app.serve import egress, ingress


@transform
def shout(text: str) -> dict:
    return {"reply": text.upper()}


@graph
def echo():
    src = ingress()  # trigger: one item per frame
    s = shout(text=src["item"])
    out = egress(item=s["reply"])  # reply: one frame back
    START >> src >> s >> out >> END


svc = ServiceOp("echo", websocket("/echo"), graph=echo, max_inflight=8)
with TestClient(Application("demo", services=[svc]).asgi()) as client:
    with client.websocket_connect("/echo") as ws:
        ws.send_json("hi")
        assert ws.receive_text() == "HI"
```

## Pitfalls
- `ingress()` is transient: never collect it.
- A stream graph has one `reply` for each kind of answer (B9).

<!-- neighbours: reply, queue -->
