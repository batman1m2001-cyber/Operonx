# store

The project's own records, read and written only by named operations.

## Use when
- Rows that are the project's truth: a ledger, orders.

## Not when
- Bytes (a file): `blob`. A value that may expire: `cache`.
- State of one run: `session`. What an agent recalls: `memory`.

<!-- facts -->

## Config
```yaml file=resources.yaml
store:main:
  api_type: sqlite  # postgres, clickhouse: to come
  path: data/state.db
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, Store, bootstrap, graph

NOTES = Store("notes", "What we were told.", resource="store:main", tables=["notes"])


@NOTES.writes(idempotent=True)  # the same call twice is one change
def keep(db, text: str) -> int:
    db.execute("create table if not exists notes (text text primary key)")
    db.execute("insert or ignore into notes values (?)", (text,))
    return db.execute("select count(*) from notes").fetchone()[0]


@graph
def remember(text):
    k = keep(text=text)  # store node, verb write, out value
    START >> k >> END


bootstrap()
out = asyncio.run(ExecOp(remember, params={"text": None}).run(inputs={"text": "milk"}))
assert out["value"] == 1
```

## Pitfalls
- SQL lives only in the store's operations; a new question is a new operation.
- The library gives `db`, the first parameter. A write is one transaction.

<!-- neighbours: cache, blob, session, memory -->
