# notify

Tells a person or a system outside, one way. The graph does not use the answer.

## Use when
- A message to a chat, a pager or another team's queue: "order 7 is paid".

## Not when
- The answer goes to whoever started the run: `reply`.
- The graph needs the answer: `http`.
- Another graph of the project does the work: `queue`.

<!-- facts -->

## Config
```yaml file=resources.yaml
queue:main:
  api_type: memory
notify:ops:
  on: queue:main  # or an http: resource
  topic: alerts
  template: {text: "Order {id} is {status}"}
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, bootstrap, graph
from operonx.providers.ops.notify import NotifyOp


@graph
def paid(order):
    told = NotifyOp.of(resource="notify:ops", data=order)  # fills the template
    START >> told >> END


bootstrap()
out = asyncio.run(ExecOp(paid, params={"order": None})
                  .run(inputs={"order": {"id": 7, "status": "paid"}}))
assert out["sent"] is True
```

## Pitfalls
- It fails as what it stands on (`timeout`, `transport`, `denied`...).
- A `key:` on the resource makes it safe to retry: then it retries 3 times.

<!-- neighbours: reply, http, queue -->
