# queue

Hands work to another graph, or takes a message inside a run.

## Use when
- One graph leaves work that a job does later (`publish`).
- A run takes waiting messages itself (`consume`).

## Not when
- You need the answer now: `http` or a nested `graph`.
- A job should run once per waiting message: `JobOp(..., items=QUEUE)`, no block.
- You only tell someone outside: `notify`.

<!-- facts -->

## Config
```yaml file=resources.yaml
queue:main:
  api_type: memory  # one process; sqlite (path:) for several
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, Queue, bootstrap, graph

ORDERS = Queue("orders", "Orders paid and not yet packed.", resource="queue:main")


@graph
def hand_over(order):
    sent = ORDERS.publish(message=order, key=order["id"])  # out: id
    taken = ORDERS.consume(max=10)  # out: messages
    START >> sent >> taken >> END


bootstrap()
out = asyncio.run(ExecOp(hand_over, params={"order": None}).run(inputs={"order": {"id": "A1"}}))
assert len(out["messages"]) == 1
```

## Pitfalls
- A `key` published twice fails with `conflict`.
- `consume` of an empty queue gives `[]`, not a failure.
- A `publish` is never retried unless the block asks (`retry=`).

<!-- neighbours: trigger, notify, http -->
