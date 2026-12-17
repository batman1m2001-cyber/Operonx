# operonx 2: the contract of every block

**Status (2026-12-14):** proposed, waiting for the owner's approval. It details the blocks of
`V2_BLOCKS_PLAN.md` (approved the same day); the order they are built in is `V2_SYSTEM_PLAN.md` §8.
Nothing here is built. Revised the same day, twice: after the call bot's interrupt path and
qc-snatcher's sentiment_agent were read against it (§1.8, `session`, `speech`, `reply`, `check`,
`branch`, `graph`, `map`, `decide`, §10; agreed by the owner), and after a first review round against
the code and the three projects, marked *(review 1)*.

**Words.** The kind of a graph inside a graph is `graph` (it was `flow` in the first draft). "Flow" in
the prose below means a `@graph`. The unit that runs is an `ExecOp`, and the project is the `Operon`:
`V2_SYSTEM_PLAN.md` §2.

**For whoever builds a block.** One section per kind: what it is for, its resource, how a project
declares it, its ports, how it fails, and what it replaces in 1.57. Build a block from its section and
from §1, which every block obeys. Where a section says *as today*, the 1.57 behaviour stays and its
tests stay green. Where this page and the code disagree about 1.57, the code is right: say so and stop.

What was read in 1.57 to write this: `BaseOp.__init__` (`core/ops/base.py:447`), the provider ops and
their port schemas (`providers/ops/*.py`), `Retry` and `Timeout` (`core/policy.py:234`, `:328`),
`BranchOp`, `InterruptOp`, the door ops (`app/serve/ops.py:34`, `:74`) and `Store` / `Outside`
(`stores.py:97`, `:112`). Not read line by line: operonx-agents, the listeners, the resource guards.
Their sections say *as today* and must be checked against the code before they are changed.

## 1. What every block obeys

### 1.1 Identity

| field | rule |
|---|---|
| `kind` | one of the 28: a class default, and for `FuncOp` set for each instance by its decorator (`@transform`, `@check`, `@trigger`, `@reply`), as `door` is today. It replaces `type: OpType` at step 5 |
| `verb` | one of the kind's verbs, when it has more than one (`store` read / write, `speech` stt / tts / vad) |
| `name` | as today: given, or taken from the variable it is assigned to |
| `description` | one sentence; required by lint for every block a project writes (`transform`, `check`, a store operation) |
| `effect` | `none`, `reads`, `writes` or `calls`. It follows from kind and verb and is never typed by hand. It replaces the `reads=` / `writes=` slots |

### 1.2 Ports

- Ports are `Param(type, required, default, description)`, as today. A port's description is required on
  library blocks: it is what a card shows.
- Every op but a `branch` can fail onto an error edge, as in 1.57. On the picture it is drawn as one
  more port, **`failed`**, described next.

### 1.3 Failing

*(review 1)* `failed` is the error edge 1.57 already has (`BaseOp.on_error`, edge type `"error"`), with
a typed value in place of the raw error. It is not a second mechanism.

- **No handler is wired:** as today, the `ExecOp`'s `errors=` decides. With `errors="record"` (the
  default) the failure is recorded in `$errors`, what depends on the block does not run, and the run
  goes on; with `errors="raise"` the run fails. A `reply` that cannot be sent never fails the run.
- **A handler is wired**, with `block.on_error(next)` as today (there is no second way to write it):
  the failure is still recorded in `$errors`, marked handled, it does not fail the run even with
  `errors="raise"`, and the run goes on along that edge. The handler may also be the block's next op
  (`block >> next` and `block.on_error(next)`): it then runs once when the block ends, either way,
  with the block's outputs and no failure, or the outputs `None` and the failure. The handler gets
  one value, `failed`:

```python
{"type": "timeout", "message": "...", "attempts": 3, "block": "detect_card", "kind": "llm"}
```

`block` is the op's name, as the error record has it today. `type` is one of a closed list of nine, the same for every kind:

| type | means |
|---|---|
| `timeout` | the deadline passed (while writing or reading; a connection that was never made is `transport`) |
| `transport` | the network or the backend did not answer, or the connection could not be made in time |
| `refused` | the other side said no (a model's refusal, a content filter, HTTP 4xx that is not below) |
| `denied` | not allowed (401, 403, a permission in the database) |
| `limit` | rate or quota (429) |
| `not_found` | the thing asked for is not there |
| `conflict` | a write lost (a unique key, a version) |
| `invalid` | the answer could not be parsed or did not pass its validators |
| `internal` | the block's own code raised; nothing outside is at fault. The only type a `transform` or a `graph` gives. Any exception raised in a `check` is `invalid` instead |

This replaces: `LLMOp(on_failure="error")` with its `error` output, the `parsed` nodes after an llm, and
error paths drawn as data edges (`failed["error"] >> told["error"]`). A job's per-item `on_error="skip"`
is a different thing and stays.

One break in 2.0, for `llm`: in 1.57 a parse failure does not raise (the fields are `None`, `error` is
set, what follows runs: `providers/ops/llm.py:1077`). From step 5 it is a failure like any other, so an
llm with no handler stops what depends on it. `operonx migrate` lists every llm with no handler.

How it is built, and the map from exceptions to the types: `V2_SYSTEM_PLAN.md` §8.2.

### 1.4 Policies (not nodes)

Set on the block or on its resource. The defaults are per kind (see each section).

| policy | where | note |
|---|---|---|
| `retry=Retry(...)` | block | as today. A `writes` block is retried only if it is declared `idempotent` |
| `timeout=Timeout(...)` | block | as today |
| `fallback=[...]` | block | other resources of the same category, tried in order on a hard failure. Today only `LLMOp` has it; in 2 every primitive with a resource does |
| rate limit, guard | resource | as today (`core/registry/rate_limit.py`, `guards.py`) |
| `cache=` | block | the memo of today, allowed on `effect: none` and `reads` only. It is not the `cache` kind |

### 1.5 Resources

- A primitive names one resource: `Block.of(resource="<kind>:<name>")`, as the provider ops do today.
  The value is a literal or a parameter of the graph. A parameter that picks among several is typed
  as a plain `Literal["decide:a", "decide:b"]` (`V2_SYSTEM_PLAN.md` §9.4); the IR lists every
  candidate from the annotation. No new function is added for this. The
  category **is** the kind's name (`rerank:`, `vector:` → see `search`). 1.57 names (`reranking`,
  `vector_store`, `doc_store`) are read with a deprecation note through 2.x and removed in 3.
- A composite names a resource of its own kind, and that resource says what it stands on
  (`notify:ops: {on: http:slack}`). A composite declared in code on its base's own resource names
  that resource and no `on:`: a memory is `Memory("assistant", resource="store:main")`
  (`V2_SYSTEM_PLAN.md` §17).

- A block with no declared resource is lint B3. A resource nothing uses is a lint warning.

### 1.6 Trace

Every block run records: kind, verb, resource, effect, duration, attempts, the `failed` type if any; for
Models also tokens and cost, as today. The studio draws from this and from the IR; nothing else.

### 1.7 What a project may write

| a project writes | how | it may not |
|---|---|---|
| a `transform` | `@transform def …` | do I/O (B2) |
| a `check` | `@check def … -> bool` (or a `Verdict`) | do I/O, change data |
| a store operation | `@LEDGER.reads` / `@LEDGER.writes` in `store.py`. The names are 1.57's; the meaning changes: in 1.57 they only mark a function, in 2.0 the function **is** the operation, its first parameter is the backend's handle, and the decorator takes options (see `store`) | be called in a graph except as a `store` node. Another operation of the same store may call it. Code outside the graphs (an asgi app, a middleware, a script) may call it and says so with `uses=` (`V2_SYSTEM_PLAN.md` §4) |
| a session operation | `@CALL.reads` / `@CALL.writes` beside the `Session`, as on a store | do I/O other than the session |
| a hot door | `@trigger` / `@reply` with 1.57's `transient=True` (§1.8) | be anything but a door on the caller's connection |
| a backend for a resource | a class registered for a category, as today | add a kind |
| a graph, an agent, an entry | `@graph`, as today; `@operon` (`V2_SYSTEM_PLAN.md` §2) | |

Everything else is a library block with config. Proposed (open point 10): `@op` stays through 2.x as a
deprecated name for `@transform`, so lint points at each one that does I/O.

### 1.8 The hot path

A block that runs for every packet of a stream (the call bot: 50 audio packets a second for each call,
one dispatch for each packet) is **hot**. There is no new flag: a block is hot when it has 1.57's
`transient=True`, as the library's own per-packet door has (`app/serve/ops.py:33`); lint and the
picture read that. A hot `@reply` sets it too, though it yields nothing (in 1.57 the flag is about a
generator's yields, `base.py:1543-1557`). For such a block:

- It stays **one block**, however much it does per packet. It still has one kind (rule 1), but it may
  also read its session and keep a timer; splitting work into several blocks is for work done once per
  turn, per call or per request, not per packet.
- It still names its kind, its resources and its session, so the picture and the IR show what it uses.
- A timer it keeps inside (the 200 ms prompt timer) stays inside, with nothing declared. It is not made
  a `schedule` trigger, which would cost a dispatch on every tick.
- Nothing is put between two hot blocks. A flow may not add a node on a hot edge (lint B10).

Why: about 30 calls a worker the event loop is the limit, and dispatch is about 18% of it
(`docs/CCU_CAPACITY_PLAN.md`). Splitting the door ops was tried in the call bot and gave 49 to 70 ms
event-loop spikes at 10 calls.

## 2. Doors

### 2.0 Entries: how a flow is reached (one way)

Read in 1.57 for this: `app/declare.py` (`Listener`, `Service`), `app/doors.py`, `app/serve/ops.py`,
the `Job` signature (`app/jobs/job.py:115`). The runtime under them (listeners, codecs, workers, the job
runner and its record) is not changed by this section.

**An entry is a trigger and a graph.** There are two, both ops of the project's tree, made in its
`@operon` (`V2_SYSTEM_PLAN.md` §2). The entry builds the `ExecOp` of its graph, unseen, as today:

| entry | it is | keeps |
|---|---|---|
| `ServiceOp(name, trigger, graph=…)` | waits for callers: one run for each request or connection | as `Service` today |
| `JobOp(name, graph=…, items=…)` | runs over a list when started, with a record, resume, `reduce` and retry for each item | as `Job` today |

A clock that starts a run belongs to a `JobOp` (`schedule=schedule(every=…)`, as 1.57), never to a
`ServiceOp`. A job with no clock is started by hand. A job whose list is a queue
(`JobOp("orders", graph=…, items=ORDERS)`) drains what is waiting, one message for each item, and
ends; its clock or a hand starts it again. A timer inside a running stream is a `trigger` block the
project writes in that graph: it gives items to a run, it does not start one. Nothing else starts a
run.

**A flow has one of two shapes** (as `app/doors.py` says today), and v2 names them by kind:

| shape | when | doors in the picture |
|---|---|---|
| one-shot | one input, one answer | none. The flow's parameters are the input and its outputs are the answer. No `trigger` or `reply` node is written |
| stream | many items in or out (a call, a chat that streams) | `trigger` nodes take items in, `reply` nodes send items out |

**One way to say a door.** In 1.57 a door is `@op(door="ingress" | "egress")`, used two ways: the
library's `ingress` / `egress` (mr-finance: 8 `egress`, no `ingress`) and a project's own op with the
mark (the call bot's `receive_audio`, `play_frame`, `record_call`). In v2:

- The words are `trigger` and `reply`. `ingress`, `egress` and `door=` are 1.x names; `operonx migrate`
  rewrites them.
- A project writes its own door with `@trigger` or `@reply` in two cases only: a hot block (§1.8),
  and a timer inside a running stream (a `@trigger` with verb `schedule`, not hot). It names what it
  reads or writes. Any other door is the library's.
- A door that is not the caller's connection is not a door: the call bot's `record_call` writes Redis,
  so it is a `store` write.
- Lint (B9): a one-shot flow has no door node; a stream flow has one `reply` for each kind of answer
  (see `reply`).

**Options stay where they are** *(review 1)*: `ServiceOp` takes what `Service()` takes, `JobOp` what
`Job` takes, `ExecOp` what `Operon(graph)` takes (`V2_SYSTEM_PLAN.md` §2.3). `on_startup=` stays on
the entry. `on_session`, `on_close` and `session=` go in 2.0, as 1.57 already warns: the graph's parameters are the connection's data, a
`session` (§5) holds what a run shares, and `END >> block` closes it.

### `trigger`

| | |
|---|---|
| For | what starts a run and hands it its input (on an entry), or gives a running graph its items (a node) |
| Verbs | `http`, `websocket`, `webhook`, `schedule`, `queue` |
| Declared | on the `ServiceOp` or `JobOp`, as today (`Listener` in `app/declare.py`: `http(…)`, `websocket(…)`, `webhook(…)`, `schedule(…)`), plus a `trigger` node in a graph that takes many items |
| Config | per verb, as today: route and method; cron or interval; for `queue`, a `queue:*` resource and a topic |
| Out | `item` (one per item, transient, as today) or the run's inputs |
| Fails | `denied` (auth), `invalid` (the body does not fit the declared input) |
| New | `queue` as a verb. A slow timer a project hid in an op (the call bot's `send_heartbeat`) becomes a `trigger` block of its own in that graph, written by the project with `@trigger(verb="schedule")` (wave L: `verb=` on a door names which verb it carries out; it is drawn and linted so, and runs as any door). A timer on the hot path (`prompt_frames`, every 200 ms) stays in its block (§1.8) |
| From 1.57 | Listener + `ingress` |

### `reply`

| | |
|---|---|
| For | the answer to whoever started the run |
| Verbs | `whole`, `stream` |
| In | `item` |
| Out | `sent: bool` |
| Fails | `transport` (the caller has gone). Not wired by default: a reply that cannot be sent is recorded, and the run goes on, as today |
| Rule | a flow replies in one place for each kind of answer. mr-finance's stream flow has 8 `egress` nodes of 19; with `branch` joining its arms it needs one per stream |
| Rule | a message on the caller's own connection is a `reply`, also when it is a result and not the answer (the call bot's `call_result` on the call's websocket). `notify` is for someone else. The order of two replies is the order of the edges: `call_result` goes before the goodbye audio, because callers hang up during it, and it is sent once |
| Hot | a `stream` reply of audio is one hot block (§1.8): pacing, the check for an interrupt on every chunk, the fade, and dropping the frames of a turn that was passed all stay inside it. It takes `session=` for the interrupt flag |
| From 1.57 | `egress`; `EmitOp` (an event to whoever follows the run) becomes `reply` with verb `stream` on a named channel |

### `notify` · composite on `http` or `queue`

| | |
|---|---|
| For | telling a person or a system outside, one way; the flow does not use the answer |
| Resource | `notify:<name>`, with `on: http:<name>` or `on: queue:<name>`, and a `template` |
| In | `to` (optional), `data: dict` |
| Out | `sent: bool`, `id` (if the other side gives one) |
| Fails | as the kind it stands on. Default policy: `Retry(max_attempts=3)`, and it is declared `idempotent` only if the resource sets a key |
| From 1.57 | hand-written HTTP in ops. None of the three projects has a clean case: the call bot's `call_result` goes on the caller's websocket, so it is a `reply` |

## 3. Models

All Models share: a resource of their category, `fallback=`, tokens and cost in the trace where the
backend reports them, and `failed`.

### `llm`

| | |
|---|---|
| For | text in, text or parsed fields out |
| Verbs | `complete`, `stream` |
| Resource | `llm:<name>`; a list with `ratios=` for load sharing, as today |
| Config | `prompt` (a prompt object or text), `fields`, `parser` (`xml` / `json` / `yaml`), `validators`, `max_retries` (semantic), `retry_hint`, `batch_mode`, `seed`: all as today |
| In | `prompt` or `messages`, the sampling ports (`temperature`, `max_tokens`, `tools`, …) as today |
| Out | `content`, `model_used`, `finish_reason`, `tool_calls`, and one output per field |
| Fails | `invalid` (parse or validators, after `max_retries`), `refused`, `timeout`, `transport`, `limit` |
| Changes | `on_failure=` and the `error` output go; `failed` does both. Building the messages is not the llm's job: a `transform` or a prompt object does it. Reading data to build them is a `store` read before it (mr-finance's `ask` does all three today) |
| From 1.57 | `LLMOp` |

### `embed` · `rerank`

As today (`EmbeddingOp`: `texts` → `embeddings`, or one `text` → one `embedding` (wave L); `RerankOp`: `query`, `documents`, `top_k`, `threshold` →
`reranks`). Category names become `embed:` and `rerank:`. They gain `failed` and `fallback=`.

### `decide`

| | |
|---|---|
| For | a trained model that classifies or scores; no free text out |
| Meta | a backend may give several named scores from one run (qc-snatcher's prefilter: `main` and `doc`), and carries the model's own numbers (thresholds) as `meta`, an output port. A flow reads thresholds from there, not from a file |
| Verbs | `decide` (System One questions), `classify` (a classifier); a resource answers one, the other is refused at warmup |
| Resource | `decide:<name>`; backends: the decision models of today, and **onnx** (built: `api_type: onnx`, `model_path`, `meta`, `outputs`, `activation`, `threshold`, `threads`) and **http** (new) |
| In | as `DecisionOp` today (`state`, `questions`, `assets`) for decision models; for a classifier, `input` (name -> array, or one array for a one-input model; each cast to the dtype the model declares) |
| Out | `answers` (decision models) or `scores` (output name -> list), `score` (the first output when it holds one value), `label` (`score >= threshold`), `meta` (a classifier) |
| Fails | `timeout`, `transport`, `invalid` (the input does not fit the model), `not_found` (the model file is not there) |
| From 1.57 | `DecisionOp`; hand-written onnxruntime (qc-snatcher's prefilter, the call bot's denoise classifier). The `onnx:` category is gone |

### `speech`

| | |
|---|---|
| For | audio to text, text to audio, and finding speech in audio |
| Verbs | `stt`, `tts`, `vad` |
| Resource | `speech:<name>`; backends: **http** (KServe or OpenAI-compatible) for stt and tts, with `verify_ssl` (default true), **onnx** for vad |
| In | `stt`: `audio: bytes`, `language`. `tts`: `text`, `voice`. `vad`: `frame: bytes` (a stream) |
| Out | `stt`: `text`, `segments`, and `embedding` when the backend gives one (the call bot's noise classifier reads it). `tts`: `audio` (whole or a stream of frames). `vad`: `utterance: bytes`, `start`, `end`, one item when an utterance ends, not a flag for each frame |
| Fails | `timeout`, `transport`, `invalid` (an audio format the backend does not take) |
| Note | `vad` keeps state between frames. That state lives in a `session`, passed by reference (`session=`), not in the op. `vad` on a live stream is a hot block (§1.8) |
| From 1.57 | hand-written (the call bot's `STTOp`, `TTSOp`, `vad_stream`, a 746-line worker pool). Rejected on purpose by `OP_TAXONOMY_REFACTOR_PLAN`; reversed by the owner on 2026-12-14 |

### `ocr`

| | |
|---|---|
| For | an image or a page to text |
| Resource | `ocr:<name>`; backend: **http** |
| In | `image: bytes` or `blob` (a reference), `language` |
| Out | `text`, `blocks` (text with its box) |
| Fails | `timeout`, `transport`, `invalid` |
| From 1.57 | hand-written |

### `agent` · composite on `llm`, its tools, a `memory`

| | |
|---|---|
| For | a model that picks its own steps |
| Declared | as `AgentOp` today (operonx-agents), with a closed `tools=[…]` list |
| Tools | each is a block of a known kind, a flow, or a `tool` (lint B8). A block used as a tool keeps its kind and its `effect` |
| In | `input`, `session` (optional) |
| Out | `output`, `steps` (count), `stopped_by` (`done`, `limit`, `human`) |
| Fails | the failure of its llm; `limit` when it reaches `max_steps`. A tool's failure is given to the model, not to the flow, as today |
| In a flow | one node. Its calls are node runs in the trace, under it |
| From 1.57 | `AgentOp`, `AgentDoorOp`, `LLMStepOp`: *as today*, to be checked in operonx-agents before anything changes |

## 4. Retrieval

### `search`

As `VectorSearchOp` today (`query_vector`, `top_k`, `filter`, `collection` → `ids`, `scores`, `metadata`,
`empty_index`). Category `vector:`. Writing to an index (`VectorUpsertOp`, `VectorDeleteOp`) stays, as
verbs `upsert` and `delete` of `search`'s resource; they are `effect: writes`.

### `fetch`

As `DocFetchOp` today (`ids`, `collection`, `fields`, `id_field` → `rows`, `missing`). Category `doc:`.
It is for documents kept for retrieval. A project's own rows are a `store`.

## 5. Data

### `store`

| | |
|---|---|
| For | the project's own records: its truth |
| Verbs | `read`, `write` |
| Resource | `store:<name>`; backends in 2.0: **sqlite** (`path:`), **postgres** (`dsn:`, psycopg 3), **redis** (`dsn:`, `cluster:`, redis-py; records by key). ClickHouse is a trace sink, not a store (`V2_SYSTEM_PLAN.md` §11.2) |
| Declared | once, in the feature's `store.py`; its location only in the resources file |
| In / Out | the operation's own typed parameters; its return is `value`, or, when its every `return` is a dict literal, those keys as named outputs, as a transform's (wave L) |
| Fails | `not_found` (a missing table, or a miss the operation says is a failure), `conflict` (a unique key, a lost race), `denied` (a privilege, a read that writes), `timeout` (a lock wait past the timeout), `transport` (no connection, no file) |
| Policy | a `read` may be retried and memoised. A `write` is retried only if declared `idempotent=True` |
| A job's record | `runs:<job>` (`RunsOp`) reads it with verbs of its own: `read`, one run (`run_id`, else the last) as `run`; `runs`, the job's runs newest first, `limit` of them, older than the run `before`, those whose files hold the key `having`, those with `status`: `runs` (`{run_id, status, started}` each) and `ids`. No run yet is `None` or empty lists, not a failure |
| From 1.57 | the `Store` mark (`stores.py:97`) around hand-written SQL |

```python
LEDGER = Store("ledger", "Every transaction; every number is summed from here.",
               resource="store:main", tables=["transactions", "accounts"], schema=SCHEMA)

@LEDGER.reads
def transactions(db, owner: str | None = None, month: str | None = None) -> list[Transaction]:
    """The transactions of one owner or month."""
    return db.rows("SELECT … WHERE …", owner, month)

@LEDGER.writes(idempotent=True)
def change(db, changes: list[Change]) -> Changed:
    """Make every change or none; the same change twice is one change."""
    ...
```

The names are examples; mr-finance's real ones are read at step 9. Its `book` is not one operation: it
is a view over 7 reads and a review, so in v2 it is a graph of `store` reads and transforms.

- In a graph: `change(changes=…)` is a node of kind `store`, verb `write`, drawn with `store:main`,
  called as any `@op` is. The decorated function is the block; nothing is looked up on `LEDGER`.
- *(review 3)* What changes from 1.57 (`operonx/stores.py:69`, `:103-109`): `Store(...)` gains
  `resource=`, `tables=` and `schema=`; `reads` / `writes` take options (`idempotent=`); the function
  gains the handle as its first parameter. `operonx migrate` reports every marked function, rewrites a
  positional call into keywords, and lists every function that opens a connection.
- **Where, what, who opens** (step 9a, `V2_SYSTEM_PLAN.md` §11.2). The resource says where
  (`store:main: {api_type: sqlite, path: ${MF_STATE:data/state.db}}`; a relative path is read from the
  resources file's folder); the `Store` says what; the library opens. The backend is looked up at the
  first handle, not at load (a project whose tests never open a store needs no `${PG_DSN}`), and again
  when `ResourceHub.revision` moves: a test points a store elsewhere by registering its resource again.
  A file that lives with the store's (`blob:proofs: {api_type: local, beside: store:main, root: proofs}`)
  says so with `beside:`, a hub key like `rate_limit:`: its relative file fields are read from the folder
  of `store:main`'s file, and load again when `store:main` is registered again.
- `schema=` is DDL safe to run twice (`create table if not exists`). At the first handle a backend
  opens, under a lock and on a write connection, the library runs the `schema` of every `Store`
  declared on that resource, once per backend; a read on a new store then returns no rows. A store
  with no `schema` (its tables made by a job with DDL rights) is not touched. Lint B3 checks `tables=`
  against what `schema=` makes, and refuses a `store:` resource whose `api_type` is not built.
- `db` is the backend's handle, given by the library: `handle(write)` for a plain operation,
  `ahandle(write)` for an `async def` one. The open handle is kept per *resource*: an operation called
  inside another on the same resource, of any store, runs on it, in its transaction. Refused, with a
  clear error: a write inside a read; a plain operation inside an async one or the reverse. sqlite: one
  connection per outermost operation, a read `mode=ro` and `query_only`, a write `BEGIN IMMEDIATE`,
  committed on return, rolled back on a raise. postgres: one sync pool per DSN and one async pool per
  DSN and loop; a read in a `READ ONLY` transaction, a write in `conn.transaction()`. A pool's first
  connection is made directly, so a host that refuses or a name that does not resolve fails as
  `transport` at once; only a host that does not answer waits for `timeout`. A plain `def`
  store node runs in a worker thread, never on the loop.
- redis (`api_type: redis`, `dsn: redis[s]://[:password@]host:port[,host:port...][/db]`,
  `cluster: true` for a cluster, whose hosts are seeds, one enough): the handle is the client, a
  `redis.asyncio` one per DSN and loop (closed when the loop ends) or a sync one per process,
  replies as text. **There is no transaction**: a write is the commands its operation sends, one by
  one or in a pipeline (a cluster's is not atomic), so a write that fails halfway leaves what it
  sent; it is retried only when declared `idempotent=True`, and the client itself retries nothing.
  A read is not kept from writing. `schema=` is refused (no tables; `tables=` may name the key
  patterns, for the picture). Failures: no connection, a cluster down or failing over `transport`
  (a host that refuses at once), a reply past `timeout` `timeout`, a refused login or command
  `denied`. The retention time and the key layout are the operation's.
- An operation's body is the only place SQL (or a Redis call) may be, and the project opens no
  connection of its own (lint C21, C22). A graph has none; there is no free `query` verb.
- *(review 1, agreed)* A store may have **one** open read: an ordinary `@ONTOLOGY.reads def ask(db, q:
  OntologyQuery) -> Rows`, with no decorator of its own. Its parameter is a typed query that the
  backend checks before it runs; a `str` of SQL is refused by lint. The picture draws it as reading
  the whole store.
- The operation's name, parameters, return and tables go to the IR, so the picture and the knowledge
  graph know which node touches which table.
- Marks stack: `@LEDGER.reads @PRICES.reads def worth(db)` is one operation of each store, on one
  handle and in one transaction. The stores share one resource and the marks one verb and one
  `idempotent=`; anything else is refused where the function is defined, with its file and line.
  The IR record gives `stores` (top mark first) and the union of their `tables`; the picture draws a
  thread to each store, which lists the node among its readers or writers. Lint C22 warns of a table
  an operation's SQL names outside that union.
- `STORE.where` says where a store is, for a message, with no secret: its backend's `where`, sqlite
  the file's path, postgres `host:port/database` (never the user or the password, whatever form
  the DSN has). It reads the resource's config: nothing connects and no `schema=` runs.

### `cache`

| | |
|---|---|
| For | a value that may be lost and has a time to live |
| Verbs | `get`, `set`, `drop` |
| Resource | `cache:<name>`; backends: **memory**, **redis** |
| In | `key`, and for `set`: `value`, `ttl` (seconds; the resource's default if absent) |
| Out | `get`: `value`, `hit: bool`. `set`, `drop`: `done: bool` |
| Fails | `transport`, `timeout`. A miss is not a failure |
| From 1.57 | none. `@op(cache=)` is a memo in the process and stays as a policy |

### `blob`

| | |
|---|---|
| For | bytes: a file, a recording, an export |
| Verbs | `put`, `get`, `list`, `drop` |
| Resource | `blob:<name>`; backends: **local**, **s3** |
| In | `put`: `key`, `data` or `path`, `content_type`. `get`: `key`. `list`: `prefix`, `delimiter` |
| Out | `put`: `ref` (key, size, type). `get`: `data` or a stream. `list`: `refs`, `prefixes` (with `delimiter="/"`, one folder: the folders below it are `prefixes`; no file is opened, so a ref's `type` is by its key's name) |
| A run's files | `runs:<job>` (`RunsOp`) has `put`, `get`, `list` too, in the folder of the job run an item runs in (`<record>/<job>/<run>/files/`); outside one, `get`/`list` read the job's last run, or `run_id=` |
| Fails | `not_found`, `denied`, `transport`, `timeout` |
| From 1.57 | `LocalMediaStore`, `kb_blob`; otherwise `open()` in ops |

### `queue`

| | |
|---|---|
| For | handing work to another flow, or taking a message inside a run |
| Verbs | `publish`, `consume` |
| Resource | `queue:<name>`; backends: **sqlite**, **postgres** (the two `RunQueue` has), **redis** |
| In | `publish`: `topic`, `message`, `key` (for no duplicates). `consume`: `topic`, `max`, `wait` |
| Out | `publish`: `id`. `consume`: `messages` |
| Fails | `transport`, `timeout`, `conflict` (a duplicate key) |
| Declared | `ORDERS = Queue("orders", resource="queue:main")`; in a graph `ORDERS.publish(message=…)` and `ORDERS.consume(max=…)` are the nodes |
| Not | what starts a run from a queue: that is a job whose list is the queue: `JobOp("orders", graph=…, items=ORDERS)`, which drains what is waiting and ends (§2.0). The trigger forms keep their 1.57 names (`http(…)`, `websocket(…)`, `webhook(…)`, `schedule(…)`); they are not the `http` and `queue` kinds |
| From 1.57 | none for data; `RunQueue` queues runs |

### `memory` · composite on `store`, a store the library writes (`V2_SYSTEM_PLAN.md` §17)

| | |
|---|---|
| For | what an agent keeps between runs |
| Verbs | `recall`, `keep`, `forget` |
| Resource | the `store:<name>` it stands on (sqlite or postgres), named by its declaration |
| Declared | `MEMORY = Memory("assistant", resource="store:main", kinds=..., id_length=32, refresh_expires=False)`; in a graph `MEMORY.recall(...)`, `.keep(...)`, `.forget(...)` are the nodes |
| In | `owner` on each (None: every owner). `recall`: `query` or `key`, `limit`. `keep`: `item`, `key`. `forget`: `key` |
| Out | `recall`: `items`. `keep`: `item` (with its id; None for no such key). `forget`: `done` |
| Fails | as a `store` block |
| From 1.57 | the `memory:` resource, `MemoryStore`, `SQLiteMemoryStore`, `InMemoryMemoryStore` removed; `memory_tools` takes the `Memory` |

### `session` · composite on the run, or a `cache`

| | |
|---|---|
| For | state shared by the blocks of one run and gone when it ends (a call's clock, its interrupt gate, a vad's state) |
| Verbs | `get`, `set`, and the session's own named operations |
| Declared | `CALL = Session("call", fields={"clock": Clock, "gate": Gate, …})`, and operations on it as on a store: `@CALL.writes def claim_turn(s, chain_id, text) -> Claim`. The class name `Session` is free because the transport's becomes `Connection` (agreed, `V2_SYSTEM_PLAN.md` §9.9) |
| In / Out | by field, typed; for an operation, its own |
| By reference | a block that declares `session=CALL` gets the live object. No node and no dispatch are added; the edge is in the IR and the picture draws it as a thread |
| Operations | one operation is one node and is not split. It may wait, read again and write (the call bot's `decide_interrupt` sleeps 700 ms on a short fragment, reads `gate.latest_chain_id` again, merges the text and writes clock and gate: it becomes `claim_turn`; `pick_spoken_text`, which drops a turn that was passed and opens the new one, becomes `start_turn`). A rule that writes session state is an operation, never a `check` |
| Rule | a block touches session state only through a `session` node, an operation, or a declared `session=` parameter. Anything else inside a body is lint (it is I/O for B2) |
| Resource | none when it lives in the run. `session:<name>` with `on: cache:<name>` when a run spans processes |
| From 1.57 | the `SCRATCH` marker and side store, which the call bot reads inside op bodies; also `PARENT` state cells written by two ops (`call/graph.py:116`) |

## 6. Outside

### `http`

| | |
|---|---|
| For | calling an API the project does not own, and using the answer |
| Resource | `http:<name>`: `base_url`, `auth` (an `auth:*` resource or a header from `env()`), default headers, a rate limit, `verify_ssl` (default true; the spelling `auth:` has) |
| Config | `method`, `path` (with `{params}`), `parse` (`json` / `text` / `bytes`), `ok` (which statuses are success; default 2xx) |
| In | `params`, `query`, `json` or `body`, `headers` |
| Out | `status`, `body`, `headers` |
| Fails | `timeout`, `transport`, `denied` (401, 403), `not_found` (404), `limit` (429), `refused` (other 4xx), `transport` (5xx) |
| Policy | default `Retry` on `timeout`, `transport`, `limit`; `GET` is idempotent, other methods only if declared |
| With `Outside` | `binance = Outside("binance", "The exchange's API.", resource="http:binance")` stays the declaration; `binance.call(method=…, path=…)` makes the node |
| From 1.57 | hand-written urllib and httpx (mr-finance's Binance and price sources; the call bot's STT and TTS endpoints) |

### `tool`

A tool served by something outside: an MCP server. *As today* in operonx-agents (to be checked). A
project's own block offered to an agent is not this kind; it keeps its own.

## 7. Control

### `branch`

| | |
|---|---|
| For | choosing the path |
| Declared | `if_(…)` / `BranchOp(cases=…, default=…)`, as today |
| New | **it joins.** `routed.join("name")` gives one value: the output of the arm that ran. On the picture the join is part of the branch, not a node. *(review 1)* It is built as a hidden merge node added when the graph is built: in 1.57 a branch finishes before its arms run and gives only the arm's name, and the scheduler runs only the chosen arm (`core/ops/graph/task_scheduler.py:1310`), so the branch itself cannot carry the value. An arm that does nothing needs no node; the join then gives the value named as its default, so a block after the join runs whichever arm ran (qc-snatcher's `apply_primary` writes its trace on the skipped arm too) |
| Out | `target` (the arm taken), and each join |
| Rule | the conditions are refs and literals, as today. A rule that needs code is a `check` before the branch, so the rule has a name on the picture (qc-snatcher's hangup hides seven rules in `gate_flags`) |
| From 1.57 | `BranchOp`; the `skip_*`, `pick_*` and `merge_*` ops go |

### `map`

| | |
|---|---|
| For | one flow or block per item of a list |
| Declared | `map_(flow_or_block, over=ref, parallel=8, on_item_failed="skip" \| "fail")` |
| Out | `results` (in the order of the items), `failures` (the items that failed, each with its `failed` value) |
| Rule | it joins strictly: what follows runs once, after every item, whatever each item's flow did (ended early, failed, skipped). An item's flow never ends the outer flow. qc-snatcher's `turn_neighbours_fn` calls three stores by hand because a fan-out per turn once gave one END per turn |
| From 1.57 | generators and `Ref.parallel`, `.sequential(max_pending=)`, `.collect()`. Not a `map`: qc-snatcher's 7 cases are a fixed fan-out of 7 different graphs, which stays as it is |

### `graph`

`@graph`, as today. As a node it names the `@graph` it runs; the same graph built twice with different
arguments (qc-snatcher's `corpus_side` for two stores) is two nodes, each with its own resources.

**Its shape (B6).** It does not depend on config or environment read inside its body. *(review 1)*
qc-snatcher's sentiment_agent has 6 such switches; two change a prompt, one swaps an `llm` for a
`decide`, and a `branch` for each would need both arms' resources alive. Agreed
(`V2_SYSTEM_PLAN.md` §9.2): the shape may depend on build parameters the `ExecOp` passes, which are in
the IR; prompt text that config chose becomes named prompts picked by the same parameters.

**Ending early.** A `check` whose `Verdict` carries a `result` and says no ends **the graph it is
in**, not the run. It is the only way to end early; an arm that must end the graph holds such a check. That graph gives its `result` and sets its
output `decided: bool`; the graph that holds it goes on and may branch on `decided`. sentiment_agent's
first two levels end early, and the fourth still runs and may turn the result over.

*(review 1)* How it is built: 1.57 has no "end this graph" (`if_(cond, END)` only stops routing). The
ending edge goes to a hidden exit node, added when the graph is built, that sets `result` and `decided`
and feeds the graph's `END`. Blocks of the same graph already running beside it finish; nothing after
them starts. `decided` is a reserved output name: a graph that declares its own is refused when it is
built. `result` may also come from the graph's normal path (qc-snatcher's cases: the exit's result from
the check, the model's from the path); when a check ended the graph, the check's result wins, even
over one a block running beside it wrote after (wave L, `V2_SYSTEM_PLAN.md` §13.2 C).

### `human`

`InterruptOp(payload, timeout)`, as today, with two verbs named: `ask` (an answer comes back) and
`approve` (yes or no). A timeout is `failed` with type `timeout`.

## 8. Guard

### `check`

| | |
|---|---|
| For | a rule on the data: yes or no, and why |
| Declared | `@check def digit_count(text: str) -> bool`, which only answers; or `-> Verdict(ok, reason, result=…)`, whose no ends the graph; it raises for a no that is an error |
| Out | `ok`, `reason`; the data passes through unchanged. A `-> Verdict` check that says yes with a `result` dict (`Verdict(True, result={"key": …, "data": …})`) also gives its keys as named outputs (`c["key"]`), declared from the dict literals of its yes `Verdict`s; `None` on a no. The same in the normal flow and in the chain after `END`, where the next op reads them (`END >> stage_file >> kept`, `V2_SYSTEM_PLAN.md` §14.2 Q1) |
| When no | a `bool` check, or a `Verdict` without `result`: nothing ends; a `branch` on `ok` picks the path. A `Verdict` with `result`: the graph it is in ends there with that result (see `graph`, ending early). This replaces the `exit` constants. In the chain after `END` (`END >> c >> b`) a no, with or without `result`, stops the chain quietly: not a failure, not logged as an error; it ends nothing (the run is over) |
| When fail | any exception raised in a check is a failure of type `invalid`, handled as §1.3 says. For a state that must not happen (qc-snatcher's `merge_sides` when both pools are empty), where 1.57 raises |
| Rule | no I/O (B2), it does not change its input, and it writes no session state |
| From 1.57 | bare ops (`is_suspicious`, mr-finance's `check`); `validators=` inside `LLMOp` stays, as part of the llm. An op that judges and also rewrites fields (qc-snatcher's `gate_digit_count`) is a `transform` and then a `check` |

### `guardrail` · composite on `check`, `decide` or `llm`

A safety rule on text, in or out. *As today* (the resource guards in `core/registry/guards.py`), made usable
as a node: in `text` → out `ok`, `reason`, `text` (which may be redacted). Fails as what it stands on.

### `auth` · composite on `http`

Who may call, and the token to call out with. *As today* (the keycloak and oauth2 token providers), as a
resource `auth:<name>` that a `trigger` or an `http` resource names. It is rarely a node.

Every backend gives `apply(request) -> request`, which an `http:` resource's client calls on each
request: keycloak and oauth2 add `Authorization: Bearer` (their `get_token()` stays, for a model's
`api_key: auth:x`); **hmac** (`key`, `secret`, `key_header`, `timestamp_param`, `params`,
`signature_param`) appends the timestamp and `params` to the query string as sent, signs it with
HMAC-SHA256 and appends the signature, and sends the key as a header. An empty key or secret fails
`denied` before anything is sent. In tests `operonx.testing.fake_http(key, answers)` answers an
`http:` resource from recorded answers by method and path and keeps the requests sent (signed).

## 9. Pure

### `transform`

| | |
|---|---|
| For | plain code between blocks: shape data, compute, format |
| Declared | `@transform def format(conversation: Conversation) -> str` |
| Rule | no database, network, file, subprocess, clock or randomness without a seed; nothing from the hub; no session read (B2). The same input gives the same output, so it can always be memoised and retried |
| Needs the time or a random number | they come in as inputs: `now` and `seed` are given by the run. A parameter so named and not wired where the block is used gets the run's: `now` an aware `datetime` (UTC), `seed` an `int` in `[0, 2**32)`, made once per run (a run started inside a run takes its parent's), on the trace (`metadata["now"]`, `["seed"]`) and in the journal header, so a resume gives the same; a replay gives them back with `scratch={"$now": …, "$seed": …}`. Wired, the value is the caller's; annotated with another type and left to the run, the block is refused where it is used. `check` too; not a door. Built in wave L (`V2_SYSTEM_PLAN.md` §13.2 A) |
| From 1.57 | `FuncOp` `"code"`, which may do anything |

## 10. Done means

For each block, before the next one starts:

1. A contract test: its ports, each `failed` type it can give, its default policies.
2. At least one backend, tested against the real thing where it is cheap (sqlite, memory, local) and a
   recorded one where it is not.
3. Its entry in `operonx blocks --json`, compared with the code by a test.
4. One real use from the three projects rewritten in a test, so the contract is checked against need:

| block | the use |
|---|---|
| `store` | mr-finance's ledger: one read operation and `change` |
| `http` | mr-finance's Binance account call |
| `llm` + `check` | qc-snatcher's card_number case (7 nodes today; the count after is measured, since `gate_digit_count` splits in two) |
| `branch` (join) | the call bot's `is_audio` route with `skip_transcript` and `pick_transcript` |
| `speech` | the call bot's STT call |
| `session` | the call bot's clock and gate |
| `cache`, `blob`, `queue`, `notify`, `map`, `ocr`, `decide` | one each, picked when the block is started |

5. Two whole-flow bars, checked before 2.0 is released:

| flow | the bar |
|---|---|
| the call bot's call | 100 calls on 4 workers with reply p95 no worse than 1.18 s (the 1.57 figure in `docs/CCU_CAPACITY_PLAN.md`), and the same interrupt behaviour on recorded barge-in cases |
| qc-snatcher's sentiment_agent | the same verdict and the same exit on a fixed set of calls, with the model replies recorded |

Order (`V2_SYSTEM_PLAN.md` §8: `failed` is its step 2, `branch`, `graph` and `map` its step 4, the rest
its step 5): `store`, `http`, `check`, `transform`; then `cache`, `blob`, `queue`, `session`; then
`speech`, `ocr`, `decide`, `notify`; then `memory`, `agent`, `guardrail`, `auth`, which are *as today*
and are checked against operonx-agents and the guards first.

## 11. For the owner to settle

In `V2_SYSTEM_PLAN.md` §9, with the open points of the other two pages. Point 10 there holds the three
that began here: class names, `@op`, and `redis` as a `store` backend.
