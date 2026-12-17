# add a store and its operations

The project's records, read and written by named operations. The card: `operonx know store`.

1. [easy] Declare where in `resources.yaml`, and only there: `store:main` with
   `api_type: sqlite` and `path:` (read from that file's folder), or `api_type: postgres`
   and `dsn: ${PG_DSN}`. A test, or a command given `--db PATH`, points the store
   elsewhere by registering the resource again: `hub = bootstrap()`, then
   `hub.register(StoreConfig(path=...), "store:main", persist=False)`
   (`from operonx.providers.stores import StoreConfig`; `operonx know cli`).
2. [easy] In the feature's `store.py`: `LEDGER = Store("ledger", "One sentence.",
   resource="store:main", tables=["transactions"], schema=SCHEMA)`. `SCHEMA` is DDL safe
   to run twice (`create table if not exists`); the library runs it once, at the first
   open. Leave `schema=` out when a job with DDL rights makes the tables, or when a file
   someone gives is only checked (the first open would add the tables to it).
3. [easy] A read: `@LEDGER.reads def name(db, ...) -> ...:` with a docstring. `db` is
   the backend's handle (sqlite: a connection with `sqlite3.Row` rows; postgres: a
   psycopg connection). An `async def` operation gets the async handle.
4. [hard] A write: `@LEDGER.writes`, one transaction: a raise keeps nothing of it. Add
   `idempotent=True` only when the same call twice is one change; else it is never
   retried. Never open a connection yourself (lint C21, C22).
5. [easy] A rebuild (all the rows from a file, the old ones kept if it fails):
   `@LEDGER.writes(replace=True)`. Every table in `tables=` is emptied in the write's own
   transaction, then the function writes the new rows. No temporary file, no swap.
6. [hard] Keep all SQL in `store.py`. A new question to the data is a new operation.
   An operation may call another on the same resource, of any store: one transaction.
   A view that needs several reads and logic is a graph of reads and transforms.
7. [easy] In a graph, call it with keywords: `rows = transactions(until=day)`. Its output
   is `rows["value"]`.
8. [easy] Outside a graph (a test, a check in the entry file) it is a plain call that
   returns the function's own value, with no `["value"]`: `transactions(until="2026-01-01")`
   is the list. `bootstrap()` (and the store's `hub.register`) first.
9. [easy] Vectors in the project's own sqlite file (a few thousand rows, exact scores):
   keep each as JSON text in a column, read the rows with an operation and rank them in a
   `transform`. `search` is for a `vector:` index (faiss, pgvector, qdrant).

<!-- also: StoreConfig, Store, sqlite, sqlite3, database, db, schema, ResourceHub, register, hub.register, table, tables, replace, rebuild, os.replace -->

