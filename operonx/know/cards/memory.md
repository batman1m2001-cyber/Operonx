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
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, bootstrap, graph
from operonx_agents.memory import Memory

NOTES = Memory("notes", resource="store:main")


@graph
def note(person):
    kept = NOTES.keep(owner=person, item={"kind": "preference", "text": "Likes short reports"})
    got = NOTES.recall(owner=person, query="reports")  # out: items
    START >> kept >> got >> END


bootstrap()
out = asyncio.run(ExecOp(note, params={"person": None}).run(inputs={"person": "ann"}))
assert out["items"][0]["text"] == "Likes short reports"
```

## Pitfalls
- A store the library writes: mark your operation `@NOTES.reads` beside other stores and
  `NOTES.recall(...)` runs in its transaction.
- Declared: `kinds=`, `id_length=`, `refresh_expires=`.
- `owner=None` is every owner; `keep` gives the `item`.
- For an agent: `memory_tools(NOTES, owner=...)`.

<!-- neighbours: store, session, agent -->
