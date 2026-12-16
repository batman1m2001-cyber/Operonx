# add a store and its operations

The project's records, read and written by named operations. The card: `operonx know store`.

1. [easy] Declare where in `resources.yaml`, and only there: `store:main` with
   `api_type: sqlite` and `path:` (read from that file's folder), or `api_type: postgres`
   and `dsn: ${PG_DSN}`. A test points the store elsewhere by registering the resource
   again: `hub.register(StoreConfig(path=...), "store:main", persist=False)`.
2. [easy] In the feature's `store.py`: `LEDGER = Store("ledger", "One sentence.",
   resource="store:main", tables=["transactions"], schema=SCHEMA)`. `SCHEMA` is DDL safe
   to run twice (`create table if not exists`); the library runs it once, at the first
   open. Leave `schema=` out when a job with DDL rights makes the tables.
3. [easy] A read: `@LEDGER.reads def name(db, ...) -> ...:` with a docstring. `db` is
   the backend's handle (sqlite: a connection with `sqlite3.Row` rows; postgres: a
   psycopg connection). An `async def` operation gets the async handle.
4. [hard] A write: `@LEDGER.writes`. Add `idempotent=True` only when the same call twice
   is one change; else it is never retried. Never open a connection yourself (lint C21,
   C22).
5. [hard] Keep all SQL in `store.py`. A new question to the data is a new operation.
   An operation may call another on the same resource, of any store: one transaction.
   A view that needs several reads and logic is a graph of reads and transforms.
6. [easy] In a graph, call it with keywords: `rows = transactions(until=day)`. Its output
   is `rows["value"]`.
7. [easy] Test the operation once, outside a graph: `transactions(until="2026-01-01")`.
