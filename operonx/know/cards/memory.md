# memory

What an agent keeps between runs, about an owner. It stands on a `store`.
<!-- requires: operonx_agents -->

## Use when
- An agent recalls facts about a person in a later run.

## Not when
- The project's records: `store`. One run's state: `session`.
- A value that may expire: `cache`.

<!-- facts -->

## Config
```yaml file=resources.yaml
store:main:
  api_type: sqlite
  path: app.db
memory:assistant:
  on: store:main
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, bootstrap, graph
from operonx.agents import MemoryOp


@graph
def note(person):
    kept = MemoryOp.of(
        resource="memory:assistant",
        verb="keep",
        owner=person,
        item={"kind": "preference", "text": "Likes short reports"},
    )
    got = MemoryOp.of(
        resource="memory:assistant", verb="recall", owner=person, query="reports"
    )  # out: items
    START >> kept >> got >> END


bootstrap()
out = asyncio.run(ExecOp(note, params={"person": None}).run(inputs={"person": "ann"}))
assert out["items"][0]["text"] == "Likes short reports"
```

## Pitfalls
- Recall by meaning (`embed:`) is not built: it is refused.
- It fails as a `store` block does.
- Hand it to an agent: `AgentOp.of(..., deps=got["items"])`.

<!-- neighbours: store, session, agent -->
