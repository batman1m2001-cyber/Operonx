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
```python file=main.py
from operonx import END, START, graph
from operonx.app import ServiceOp, operon, websocket
from operonx.app.serve import egress, ingress


@graph
def echo():
    src = ingress()  # trigger: one item per frame
    out = egress(item=src["item"])  # reply: one frame back
    START >> src >> out >> END


@operon
def demo():
    ServiceOp("echo", websocket("/echo"), graph=echo, max_inflight=8)
```

```toml file=operonx.toml
[project]
app = "main:demo"
```

```python
from starlette.testclient import TestClient

from operonx.app import Application

with TestClient(Application.find(".").asgi()) as client:
    with client.websocket_connect("/echo") as ws:
        ws.send_json("hi")
        assert ws.receive_text() == "hi"
```

## Pitfalls
- `ingress()` is transient: never collect it.
- A stream graph has one `reply` for each kind of answer (B9).

<!-- neighbours: reply, queue -->
