# add a store and its operations

The project's records, read and written by named operations. The card: `operonx know store`.

1. [easy] Declare the backend in `resources.yaml`: `store:main` with `api_type: sqlite`
   and `path:`.
2. [easy] In the feature's `store.py`: `LEDGER = Store("ledger", "One sentence.",
   resource="store:main", tables=["transactions"])`.
3. [easy] A read: `@LEDGER.reads def name(db, ...) -> ...:` with a docstring. `db` is
   the backend's handle (sqlite: a connection with `sqlite3.Row` rows).
4. [hard] A write: `@LEDGER.writes`. Add `idempotent=True` only when the same call twice
   is one change; else it is never retried.
5. [hard] Keep all SQL in `store.py`. A new question to the data is a new operation.
   A view that needs several reads and logic is a graph of reads and transforms.
6. [easy] In a graph, call it with keywords: `rows = transactions(until=day)`. Its output
   is `rows["value"]`.
7. [easy] Test the operation once, outside a graph: `transactions(until="2026-01-01")`.
