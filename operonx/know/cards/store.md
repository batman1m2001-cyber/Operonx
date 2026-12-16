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
  api_type: sqlite  # postgres, redis: dsn:
  path: data/state.db  # from this file's folder
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, Store, bootstrap, graph

NOTES = Store("notes", "What we were told.", resource="store:main", tables=["notes"],
              schema="create table if not exists notes (text text primary key);")


@NOTES.writes(idempotent=True)  # twice is one change
def keep(db, text: str) -> int:
    db.execute("insert or ignore into notes values (?)", (text,))
    return db.execute("select count(*) from notes").fetchone()[0]


@graph
def remember(text):
    k = keep(text=text)
    START >> k >> END


bootstrap()
out = asyncio.run(ExecOp(remember, params={"text": None}).run(inputs={"text": "milk"}))
assert out["value"] == 1
```

## Pitfalls
- SQL lives only in operations; a new question, a new one.
- `db` is the library's: never connect. One transaction per resource;
  redis: none, a write retried only if idempotent.
- `schema=` runs once, at the first open.
- Two stores, one read: stack marks.

<!-- neighbours: cache, blob, session, memory -->
