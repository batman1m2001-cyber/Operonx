# open an http endpoint

One route, one graph, one `ServiceOp`. Never one graph for many actions (lint B4).

1. [easy] Write the graph. Its parameters are the request: the JSON body and the path's
   `{places}` fill them by name. Its outputs wired to `END` are the reply.
2. [easy] Declare the route in the project's `@operon`: `ServiceOp("find_ticket",
   http("GET", "/tickets/{id}"), graph=find_ticket)`.
3. [easy] Another status: a block outputs `"$status": 404` (the key is not sent).
   `"$body"` replaces the whole reply.
4. [hard] Each action (create, update, delete) is its own route and graph.
5. [easy] Test with `TestClient`, as below, then `operonx check`.

```python file=main.py
from operonx import END, START, graph, transform
from operonx.app import ServiceOp, http, operon

TICKETS = {"T1": "printer is down"}


@transform
def find(id: str) -> dict:
    text = TICKETS.get(id)
    return {"ticket": text, "$status": 200 if text else 404}


@graph
def find_ticket(id):
    f = find(id=id)
    START >> f >> END


@operon
def demo():
    ServiceOp("find_ticket", http("GET", "/tickets/{id}"), graph=find_ticket)
```

```toml file=operonx.toml
[project]
app = "main:demo"
```

```python
from starlette.testclient import TestClient

from operonx.app import Application

with TestClient(Application.find(".").asgi()) as client:
    assert client.get("/tickets/T1").json() == {"ticket": "printer is down"}
    assert client.get("/tickets/T9").status_code == 404
```
