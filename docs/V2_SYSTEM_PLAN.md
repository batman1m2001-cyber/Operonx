# operonx 2: one model, from the socket to the picture

**Status (2026-12-14):** proposed, waiting for the owner's approval. Nothing here is built. It adds to
`V2_BLOCKS_PLAN.md` (approved) and `V2_BLOCK_CONTRACTS.md` (proposed); where they disagree, say so.

**The question.** A project has two kinds of flow today: the graph (blocks wired in one `@graph`), and
the picture of the whole project (services, jobs, stores, outside systems and how they join). They are
made by two mechanisms. Should v2 make them one?

**The answer proposed: yes.** One model, read at three zooms. The picture is computed from the flows
and the entries. It is not declared and not guessed.

What was read for this, by two read-only passes over 1.57 (their claims about dead code and unused
options must be checked again before anything is removed): `ir/extract.py`, `stores.py`,
`app/declare.py`, `app/serve/*`, `app/jobs/*`, `core/engine.py`, `telemetry/`, and the studio's
`factorymodel.js` and `extract.rs`.

## 1. What is wrong today

| in the picture | how 1.57 gets it | the fault |
|---|---|---|
| flow reads / writes a store | a scan of the op's bytecode for `@Store.reads/writes` marks (`stores.py:174`) | misses a call through a callback or an injected object; counts every branch; when the scan fails the op silently has no threads (`ir/extract.py:624`) |
| flow calls an outside system | the same scan, for `@Outside.calls` | the same |
| flow holds a flow | the studio matches the shape of the graphs (`factorymodel.js:62`) | wrong when two flows have the same shape; the IR puts the held graph inline with no name |
| a job's steps | only the step names | the order is not drawn; qc-snatcher has 9 such jobs |
| where a job's items come from | not in the model | `items=` is never read |
| a service with no graph (`asgi`) | not in the model | what it reads and writes is invisible (mr-finance `web`, the call bot's `admin`) |
| a resume graph | exported, never drawn | |
| a queue between two flows | not in the model | |

And the same fact is kept twice: store touches on each node and again on each store; a store's
description in `operonx.toml` and in `Store(...)`; service to graph in `serves` and in `services`; a held
flow both inline and as a graph of its own.

## 2. One model, three zooms

| zoom | what is drawn | made from |
|---|---|---|
| **system** (the picture) | entries, flows, resources, zones | computed (§3) |
| **flow** | blocks and their edges | the `@graph` |
| **block** | kind, verb, resource, ports, policies | the block's contract |

The parts, all already in the v2 contracts:

- **Entry**: a `Service` or a `Job`: a trigger and a flow (contracts §2.0).
- **Flow**: a `@graph` of blocks.
- **Block**: one of the 28 kinds. A block that does I/O names a resource and a verb.
- **Resource**: `<category>:<name>`, declared once, with its description.

So a thread of the picture is a fact a block already states. `store · write` on `store:calls` inside the
flow `call` **is** the thread "call writes calls".

## 3. How each thread of the picture is obtained

| thread | v2 source | exact? |
|---|---|---|
| entry runs flow | `Service(flow=)`, `Job(flow=)` | yes |
| clock starts a job | `Job(schedule=)` | yes |
| flow reads / writes a store, cache, blob | a `store` / `cache` / `blob` block: resource and verb | yes |
| flow uses a model | an `llm`, `embed`, `decide`, `speech`… block: resource | yes |
| flow calls outside | an `http` or `tool` block: resource `http:<name>` | yes |
| flow holds a flow | a `flow` block that names the `@graph` it runs. The IR keeps the name, not an inline copy | yes |
| flow hands work to a flow | a `queue · put` block and a `Job` or `Service` whose trigger is that queue | yes |
| a job's steps, in order | each step is an entry; the job lists them | yes |
| a job's items | `items=` is a store operation, a blob, or a list (§4, open point 1) | yes, when it is one of the three |
| a service resumes a run | `Service(resume=)` | yes |

## 4. What a project still declares

- **Zones.** Grouping is the author's intent. As today.
- **A resource's description**, with the resource (what `store:calls` is; that `http:markets` is six
  feeds). In one place, not also in `operonx.toml`.
- **What runs outside the flows:**
  - an `asgi` app says what it touches: `Service(app=…, uses=[ledger.read, calls.write])`;
  - another system that calls in (the telco) is the trigger's `from_="telco"`;
  - an entry that exists only when an environment variable is set is marked so.

## 5. What goes

- The bytecode scan (`stores.touched_by`), the `@Store.reads/writes` and `@Outside.calls` marks, and
  `@op(reads=, writes=)`. A store operation (`@ledger.read`) is the only way to touch a store.
- `[stores.x]` in `operonx.toml`.
- The studio's matching of flows by shape, and its second copy of the extractor's joins: the library
  gives the picture's nodes and threads in `operonx extract`, and the studio only lays them out and
  draws them.
- In the IR: `serves` next to `services`; the inline copy of a held flow; the store lists on both sides.

## 6. Leaner elsewhere

Found while reading the path of a request. Ranked by value. "2.0" means it rides the major version;
"later" means it is not needed for the blocks and can follow.

| # | today | proposed | risk | when |
|---|---|---|---|---|
| 1 | "session" is five things: the connection (`BoundedSession` family), `Service(session=)` (read only to print it), `session_id` = `thread_id`, an eval target, and the v2 `session` kind | the transport object is a **connection**; `session` means only the v2 kind; `Service(session=)` and `session_id` go | low; medium for the rename, since the call bot's doors call `current_session()` | 2.0 |
| 2 | a service is declared three ways: `[[serve]]` (deprecated), `Service()`, `Operon.serve()`; and a `schedule` listener may sit on a Service | `Service()` only; a clock only on a `Job` | low | 2.0 |
| 3 | a door is detected in three places by the strings "ingress" / "egress" (`doors.py:93`, `engine.py:100`, `engine.py` near 1030) | one function, on the kind | low | 2.0, with the rename |
| 4 | where things are kept has six syntaxes: `[durable] journal=`, `queue=`, `run_store:` / `score_store:`, `[prompts] store`, `[jobs] dir`, `[evals] scores` | each is a resource key; the toml names which key | medium (deployed configs migrate) | 2.0 |
| 5 | trace sinks are set in 7 places; a trace consumer and a run store are the same thing twice (ClickHouse, local files) | one `runs:<name>` resource that writes and reads; one place to turn sinks on | medium | later |
| 6 | telemetry has two store families (`runs/`, `scores/`), each with files, sqlite, sql, clickhouse, config | one store with two tables, one config | medium | later |
| 7 | a run is recorded in several places with different status words (journal, queue lease, job record, trace) | one status vocabulary; the `checkpoint` package keeps only the two buses the engine uses, moved into core | low | 2.0 for the words, later for the move |
| 8 | 8 near-identical provider plugin files, a config and a factory per category | one registration per category, which the kind registry needs anyway | low | 2.0 (plan step 1) |
| 9 | two models of `operonx.toml` (`ir/manifest.py`, `app/manifest.py`) | the IR reads the app's | medium (the studio reads the IR) | 2.0, with §5 |
| 10 | names used twice: three "queue" (run queue, review queue, the kind), two "codec", two "reduce" | the kind keeps the word; review queues and the playground adapter are renamed | low | 2.0 |
| 11 | shims past their date (`core/manifest.py`, `core/serve/`, `core/_moved.py`), `io.py` Channel, `cli/aliases.py`, an uncalled `WebSocketTransport.handle` | delete, after a grep in the three projects | low | 2.0 |

**Not touched**, because the call bot's measured capacity rests on them: `BoundedSession` feed / recv
and its backpressure, the transient `ingress` item, `WebSocketSession`, `balance.py`, the scheduler's
dispatch.

## 7. The path of a request (unchanged in v2, named once)

`listener` (workers) → **connection** (codec, bounded queue, backpressure) → **entry** binds the request
to the flow's inputs, or refuses it before any run → **engine** runs the flow → blocks reach
**resources** through the hub → `reply` sends, or the flow's outputs are the answer → after the caller
has gone the flow still drains and the blocks after `END` run → the **trace** is written.

A job is the same from "entry" on: its runner makes one connection for each item, and adds the record,
resume and `reduce`.

## 8. Order

This changes step 1 of `V2_BLOCKS_PLAN.md` (the kind registry and `operonx blocks --json`) in one way:
the IR gains the system zoom (§3) in the same step, behind a new key, with the old keys kept until the
studio reads the new one. Rows 1 to 3 and 8 to 11 of §6 ride the block work. Rows 5 and 6 are their own
plan after 2.0.

## 9. For the owner to settle

1. **A job's items.** Limit `items=` to a store operation, a blob or a list (so the picture shows where
   a job's work comes from), or keep any function and draw it as "unknown source"? Proposed: the three,
   with a function still allowed and drawn as unknown.
2. **`asgi` apps.** `uses=[…]` declared by hand (proposed), or leave them out of the picture?
3. **Connection.** Rename the transport's "session" to "connection" in 2.0 (proposed), or keep the word
   and live with two meanings?
