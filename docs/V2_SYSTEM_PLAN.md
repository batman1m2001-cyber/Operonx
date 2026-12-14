# operonx 2: one tree of ops, from the socket to the picture

**Status (2026-12-14):** the direction of §2 is agreed by the owner: one tree of ops, written with
`@operon`, with `ExecOp` as the unit that runs; so are the four decisions of §9.1 to §9.4. The rest is
proposed. Nothing here is built. Revised the
same day after a first review round (three read-only passes: the three documents against each other,
against the library, against the three projects); what that round changed is marked *(review 1)*.

This page is above `V2_BLOCKS_PLAN.md` (the kinds; approved) and `V2_BLOCK_CONTRACTS.md` (each kind's
contract; proposed). **The order of work in §8 and the open points in §9 are the only ones:** the other
two pages point here.

**The question.** A project has two kinds of flow today: the graph (blocks wired in one `@graph`), and
the picture of the whole project (services, jobs, stores, outside systems and how they join). They are
made by two mechanisms. Should v2 make them one?

**The answer: yes.** One tree of ops, declared like a graph and read at three zooms. The picture is the
tree at its top zoom, with threads computed from the blocks. It is not declared twice and not guessed.

## 1. What is wrong today

| in the picture | how 1.57 gets it | the fault |
|---|---|---|
| a graph reads / writes a store | a scan of the op's bytecode for `@Store.reads/writes` marks (`stores.py:174`) | misses a call through a callback or an injected object; counts every branch; when the scan fails the op silently has no threads (`ir/extract.py:624`) |
| a graph calls an outside system | the same scan, for `@Outside.calls` | the same |
| a graph holds a graph | the studio matches the shape of the graphs (`factorymodel.js:62`) | wrong when two graphs have the same shape; the IR puts the held graph inline with no name |
| a job's steps | the IR has the ordered names (`jobs/job.py:513`) | the studio does not draw the order; qc-snatcher has 9 such jobs |
| where a job's items come from | the IR has only the function's name (`jobs/job.py:519`) | what it reads is not known |
| a service with no graph (`asgi`) | not in the model | what it reads and writes is invisible (mr-finance `web`, the call bot's `admin`) |
| a resume graph | exported, never drawn | |
| a queue between two graphs | not in the model | |

And the same fact is kept twice: store touches on each node and again on each store; a store's
description in `operonx.toml` and in `Store(...)`; service to graph in `serves` and in `services`; a held
graph both inline and as a graph of its own.

## 2. One tree of ops (direction agreed by the owner)

Everything a project declares is an op, and the ops form one tree. The project is declared in one
place; it still runs as separate graphs, one run for each start of an `ExecOp`, as today.

| tier | op | what it is | in 1.57 |
|---|---|---|---|
| 0 | `Operon` | the whole project: declared, compiled, linted, drawn and looked up as one. It is never run as one | `Application`, and `[project]`, `[[graph]]`, `[zones]`, `[stores]` in `operonx.toml` |
| 1 | zone | a group of entries: an `@operon` called inside an `@operon` | the name patterns in `[zones]` |
| 2 | `ServiceOp` | an entry that waits for callers, up for as long as `operonx serve` runs | `Service()`, `[[serve]]` |
| 2 | `JobOp` | an entry that runs when it is started: by hand, by a clock, by a queue. Over a list, with a record, resume and `reduce` | `Job`, `Eval`, `OnlineEval` |
| 3 | `ExecOp` | **the unit of execution**: one graph and how it runs (build parameters, trace, errors, journal). One start is one run | `Operon(graph, …)`, which `Job` and `Service` build unseen (`app/jobs/job.py:68`) |
| 4 | `GraphOp` | a graph of blocks; it may hold graphs. Unchanged | `GraphOp`, `@graph` |
| 5 | a block | one of the 28 kinds | the op classes and `@op` |
| — | a resource | `<category>:<name>`, declared once, used by blocks | `resources.yaml`, the `Store` / `Outside` marks |

**In qc-snatcher:** `Operon "sentiment"` › `JobOp "score"` › `ExecOp` › `GraphOp score_call` › `GraphOp
score_cases` › `GraphOp verify_sentiment_agent` › `GraphOp l1_gates` … › blocks. Scoring one call is one
`ExecOp`; sentiment_agent and its four levels are graphs inside it. `JobOp "main"` is beside `score`
and uses it as a step (§2.3).

### 2.1 The name `Operon` *(review 1)*

In 1.57 `Operon(graph)` is the engine of one graph: about 1,600 uses (library 324, tests 863, docs 277,
packages 80, examples 50), plus the three projects. In v2 that class is `ExecOp`, and the project is an
`Operon`.

The project is made only by the `@operon` decorator. So the call `Operon(<a graph>)` can keep its old
meaning without a clash: through 2.x it returns an `ExecOp` and warns once (agreed, §9.1), and
`operonx migrate` rewrites it. Nothing changes meaning silently. `Operon.serve()` goes (a service is
declared, §6 row 2).

### 2.2 How it is written

It reads like a graph: `@operon`, `START`, `>>`, `END`.

**One syntax (owner, 2026-12-14).** 2.0 adds a name only where 1.57 has none. A new need is first
written with what exists: the trigger factories (`http`, `websocket`, `webhook`, `schedule`), `steps=[…]`,
`items=`, `uses=`, `@X.reads` / `@X.writes`, `on_error`, `transient=` / `bound=`, `ValidatorError`, and
plain Python (`Literal[…]`, `if`). A helper made to patch one case is refused in review. The new names
are only: `@operon`, `ServiceOp`, `JobOp`, `ExecOp`, `Session`, `Queue`, `Verdict`, `.join()`, `map_`,
`@transform`, `@check`, `@trigger`, `@reply`.

```python
@operon
def educa_reminder_agent():
    call     = ServiceOp("call", websocket("/ws/call", workers=env("WS_WORKERS", 4)),
                         trace_id="call_id", max_inflight=4000)
    summary  = ServiceOp("call_summary", http("POST", "/api/v1/calls/summary/batch"), input="request")
    backfill = JobOp("backfill_call_logs", items=call_log_files, input="file", key="name", concurrency=8)

    START >> [configure_thread_pool, start_audio_pool, warmup_llm_at_boot] >> call >> ExecOp(ws_callbot_pipeline) >> END
    START >> summary  >> ExecOp(call_summary_api) >> END
    START >> backfill >> ExecOp(backfill_log)     >> END
```

| in an `@operon` | means |
|---|---|
| `a >> b` | then start: a hook and then the entry; an entry and then its `ExecOp` |
| `START` | the entry is started. A service: when `operonx serve` opens it. A job: when it is run by hand, by its clock or by its queue. Declaring a job does not run it |
| `END` | the entry stops: the service shuts, or the job has run its list. `… >> END >> hook` is a closing hook of that entry |
| a hook | a plain callable. Before an entry it runs in each worker process of that entry, in order, before the entry accepts, as `on_startup` does today; it may leave a task running |
| an `@operon` called inside | a zone |
| several entries into one `ExecOp` | several ways to start the same work. Each start is its own run; nothing is joined |

**It is its own container, not a `GraphOp`** *(review 1)*. In 1.57 `>>` adds a data edge to the graph
being built and does nothing outside one (`BaseOp.__rshift__`, `core/ops/base.py:645`); a node with
several edges in waits for all of them (`core/ops/graph/task_scheduler.py:1207`); a graph has one closing chain
after `END`. None of that fits here. `@operon` has its own builder: `>>` records "starts", there is no
ready-count, no data, and each chain has its own `END`. An `ExecOp` builds its graph with the builder
context reset, as `Job._compile` does today.

**It checks itself when it is built** *(asked by the owner)*. A wrong `>>` is an error at import, with
the file and line, not a silent no-op:

| allowed | |
|---|---|
| `START >> hook`, `START >> entry`, `hook >> hook`, `hook >> entry` | |
| `entry >> ExecOp` | exactly one for each entry; an `asgi` service has none |
| `ExecOp >> END`, `entry >> END` (asgi), `END >> hook` | |

| refused, with what to do instead | |
|---|---|
| a block or a `GraphOp` wired directly in an `@operon` | wrap the graph: `ExecOp(graph)` |
| a `ServiceOp` or `JobOp` inside a `@graph` | hand work over through a `queue` |
| `ExecOp >> ExecOp`; `entry >> entry` | one run does not start another here; use `steps=[…]` (§2.3) or a queue |
| a data reference between entries (`call["x"]`) | entries share data through a store or a queue |
| an entry with no `ExecOp`, or a chain without `START` or `END` | |
| two entries with one name in a zone | |
| `>>` between ops outside any `@graph` or `@operon` | in 1.57 this does nothing and says nothing; in v2 it raises |

### 2.3 Entries keep their options; a job's steps

- **`ServiceOp` takes what `Service()` takes, `JobOp` what `Job` takes, `@operon(...)` what
  `Application` takes, `ExecOp` what `Operon(graph)` takes.** Nothing moves except: `on_startup` (hooks
  in the chain, above), and `on_session` / `on_close` / `session=` (already deprecated, removed). So
  `inputs`, `output`, `on_item`, `record_dir`, `fail_run`, `preflight`, `keep_runs`, `variants`, `body`,
  `middleware`, per-item `retry` / `timeout` / `concurrency` / `on_error` all stay where they are.
  `Eval` and `OnlineEval` stay subclasses of the job. *(review 1: an earlier draft grouped options into
  `Limits` and `Show`; dropped, it added names and no meaning.)*
- **A job's steps** are a list, as in 1.57, and are *uses* of jobs:
  `JobOp("main", steps=[preflight, ingest, score, report])`. `>>` is not used between entries anywhere. A job may be a step of several jobs
  and also run alone (qc-snatcher: `preflight` is a step of 4 jobs). Its address is its own; a step's
  run is recorded under the parent's run, as today. A step is not conditional and is not itself drawn as
  a child.
- **A step that reads the step before it** (qc-snatcher's reports read the score run's record) reads a
  `runs:<job>` resource, so the thread is in the picture (§6 row 5).
- Entries may be built in a loop (mr-finance: one price job for each series). An entry that exists only
  when an environment variable is set is built under a plain `if`; the picture shows what was built.

### 2.4 Addresses and the command line

Every op has a path with `/`: `sentiment/score`, `callbot/call/turn/classify_intent` (inside a graph it
is today's `full_name` with its dots turned to `/`). Trace, lint, the picture and the knowledge lookup
use it. `operonx run <job>`, `--resume`, `--set`, `--list` and `operonx serve` work as today; they read
the tree instead of `Application`. A short name works when it is not ambiguous.

### 2.5 Three zooms of the one tree

| zoom | what is drawn | made from |
|---|---|---|
| **system** (the picture) | entries, `ExecOp`s, resources, zones | the `@operon`, and computed threads (§3) |
| **graph** | blocks and their edges | the `@graph` |
| **block** | kind, verb, resource, ports, policies | the block's contract |

A thread of the picture is a fact a block already states. `store · write` on `store:calls` inside the
graph of the `call` entry **is** the thread "call writes calls".

## 3. How each thread of the picture is obtained

| thread | v2 source | exact? |
|---|---|---|
| entry starts an `ExecOp` | `entry >> ExecOp(graph)` in the `@operon` | yes |
| clock starts a job | `JobOp(schedule=)` | yes |
| graph reads / writes a store, cache, blob | a `store` / `cache` / `blob` block: resource and verb | yes |
| graph uses a model | an `llm`, `embed`, `decide`, `speech`… block: resource | yes: a literal, a build parameter, or every candidate of a declared list (§9.4) |
| graph calls outside | an `http` or `tool` block: resource `http:<name>` | yes |
| graph holds a graph | a `graph` block that names the `@graph` it runs | yes |
| graph hands work to an entry | a `queue · publish` block, and a `JobOp(items=ORDERS)` over that queue (`CONTRACTS`, `queue`) | yes |
| a job's steps, in order | `steps=[a, b, c]` | yes |
| a job reads another job's record | a `runs:<job>` read | yes |
| a job's items | `items=` is a store operation, a blob, a queue or a list (open point 6) | yes, when it is one of the four |
| a service resumes a run | `ServiceOp(resume=)` | yes |
| startup and closing hooks | in the chain, before the entry and after `END` | yes |
| code outside the graphs | declared by hand: `uses=[…]` (§4) | as good as the declaration |

**In the IR** *(review 1)*. The studio reads the IR through `operonx extract` and must keep working
while it is changed: a node keeps `kind` (today the class name) and gains `block_kind`; a held graph
keeps its inline copy and gains `source` (`module:qualname` of its `@graph`; a graph the library
synthesises, such as a loop, has none); the system zoom is a new key. `block_kind` only adds a key
(step 1); `IR_VERSION` goes up at step 3 with the system zoom. The old keys go only after the studio
reads the new ones (step 10).

## 4. What a project still declares

- **Zones.** Grouping is the author's intent: an `@operon` inside the `@operon`, in place of name
  patterns.
- **A resource's description**, with the resource (what `store:calls` is; that `http:markets` is six
  feeds). In one place, not also in `operonx.toml`.
- **What runs outside the graphs**, by hand, so it is on the picture:
  - an `asgi` app, a middleware, a script: `uses=[LEDGER.transactions, LEDGER.change]` (store operations
    and `ExecOp`s it calls). mr-finance's `Gate` middleware writes to the ledger before any route runs;
  - a service that starts a job as a process (qc-snatcher's workbench runs `operonx run qc_eval`):
    the same option, `uses=[qc_eval]`;
  - another system that calls in (the telco): 1.57's `Outside("telco", …)`, as today.

## 5. What goes

- The bytecode scan (`stores.touched_by`), the `@Store.reads/writes` and `@Outside.calls` marks, and
  `@op(reads=, writes=)`.
- `[stores.x]`, `[[graph]]`, `[zones]` and `[[serve]]` in `operonx.toml`.
- The studio's matching of graphs by shape, and its second copy of the extractor's joins: the library
  gives the picture's nodes and threads in `operonx extract`, and the studio lays them out and draws them.
- In the IR, once the studio has switched: `serves` next to `services`, the inline copy of a held graph,
  the store lists on both sides.

## 6. Leaner elsewhere

Found while reading the path of a request. "2.0" means it rides the major version (its step is in §8);
"later" means its own plan after 2.0. Claims that something is unused must be checked again before it
is removed.

| # | today | proposed | risk | when |
|---|---|---|---|---|
| 1 | "session" is five things: the connection (`BoundedSession` family), `Service(session=)` (read only to print it), `session_id` = `thread_id`, an eval target, and the v2 `session` kind | the transport object is a **connection**; `session` means only the v2 kind; `Service(session=)` and `session_id` go (open point 7) | low; medium for the rename, since the call bot's doors call `current_session()` | 2.0, step 3 |
| 2 | a service is declared three ways: `[[serve]]` (deprecated), `Service()`, `Operon.serve()`; and a `schedule` listener may sit on a Service | `ServiceOp` only; a clock only on a `JobOp` | low | 2.0, step 3 |
| 3 | a door is detected in three places by the strings "ingress" / "egress" (`doors.py:93`, `engine.py:100`, `engine.py` near 1043) | one function, on the kind | low | 2.0, step 5 |
| 4 | where things are kept has six syntaxes: `[durable] journal=`, `queue=`, `run_store:` / `score_store:`, `[prompts] store`, `[jobs] dir`, `[evals] scores` | each is a resource key; the toml names which key | medium (deployed configs migrate) | later |
| 5 | a job's record is a folder read by path; trace sinks are set in 7 places; a trace consumer and a run store are the same thing twice | one `runs:<name>` resource that writes and reads. Only the read side that steps need is in 2.0 | medium | read side 2.0 (step 5); the rest later |
| 6 | telemetry has two store families (`runs/`, `scores/`), each with files, sqlite, sql, clickhouse, config | one store with two tables, one config | medium | later |
| 7 | a run is recorded in several places with different status words (journal, queue lease, job record, trace) | one status vocabulary | low | later |
| 8 | 8 near-identical provider plugin files, a config and a factory per category | one registration per category | low | 2.0, step 5 |
| 9 | two models of `operonx.toml` (`ir/manifest.py`, `app/manifest.py`) | the IR reads the app's | medium (the studio reads the IR) | 2.0, step 3 |
| 10 | names used twice: three "queue" (run queue, review queue, the kind), two "codec", two "reduce" | the kind keeps the word; review queues and the playground adapter are renamed | low | 2.0, step 5 |
| 11 | shims past their date (`core/manifest.py`, `core/serve/`, `core/_moved.py`), `io.py` Channel, `cli/aliases.py` | delete, after a grep in the three projects | low | 2.0, step 6 |

*(review 1)* Removed from this list: "the `checkpoint` package keeps only two buses". The engine also
uses its `bind_checkpointer` (the public `checkpointer=`) and `bind_observe_budget`
(`core/engine.py:1379`, `:1391`); it is left alone.

**Not touched**, because the call bot's measured capacity rests on them: `BoundedSession` feed / recv
and its backpressure, the transient `ingress` item, `WebSocketSession`, `balance.py`, the scheduler's
dispatch.

## 7. The path of a request (unchanged in v2, named once)

`listener` (workers) → **connection** (codec, bounded queue, backpressure) → **entry** binds the request
to the graph's inputs, or refuses it before any run → **`ExecOp`** starts a run of its graph → blocks
reach **resources** through the hub → `reply` sends, or the graph's outputs are the answer → after the
caller has gone the graph still drains and the blocks after `END` run (10 s at most) → the **trace** is
written.

A job is the same from "entry" on: its runner makes one connection for each item, and adds the record,
resume and `reduce`.

## 8. Order of work (the only one)

| step | what | done when | needs |
|---|---|---|---|
| 1 | The kind registry; every existing op class gets its kind; `operonx blocks --json`; the IR gains `block_kind` (§8.1) | the JSON lists all 28 kinds and tests compare it with the code; the IR's old keys are unchanged | nothing open |
| 2 | Failing (`CONTRACTS` §1.3): the typed `failed` value on the error edge `BaseOp.on_error` already has; the map from exceptions to the 9 types (§8.2) | the tests of §8.2; with no handler wired everything behaves as in 1.57 | nothing open |
| 3 | The tree: `ExecOp` (the engine class, with `Operon(graph)` as its deprecated form); the `@operon` builder and its checks (§2.2); `ServiceOp` and `JobOp` over today's `Service` and `Job`; `Application` built from the tree; the CLI reads the tree; the IR gains the system zoom and `source` on held graphs and reads the app's manifest; `[[serve]]`, `Operon.serve()` and `Service(session=)` go, and "connection" replaces the transport's "session" (§6 rows 1, 2, 9) | the three projects' entries are declared with `@operon` in a test and `operonx run` / `serve` behave the same; every refused form in §2.2 has a test | open points 5, 7 (the proposals are built unless refused) |
| 4 | Graph mechanics (`CONTRACTS` §7): the branch join, ending a graph early with `decided`, the strict join of `map`, build parameters | sentiment_agent's root graph and the call bot's `is_audio` route are rewritten in tests and give the same outputs | nothing open |
| 5 | The blocks, in the order of `CONTRACTS` §10; doors renamed to `trigger` / `reply` and found by one function; one registration per provider category, and the category names; the `runs:` read; the names used twice (§6 rows 3, 5, 8, 10) | each has a contract test, one backend and one real use | open point 8 |
| 6 | Lint B1–B10 and `operonx migrate` (it reports, and rewrites only mechanical renames); the dead code of §6 row 11 | run on the three projects; the reports are read by hand | built on §9.1 and §9.2 (agreed) |
| 7 | Routes without a router graph (rule 3): one graph for each action | mr-finance's ledger has no `keep_ledger_flow` | — |
| 8 | Cards, recipes, the map, `operonx know`; the `AGENTS.md` template shrinks | every example runs in tests; map and card sizes are measured | — |
| 9 | The three projects move to v2, each on its own branch (the call bot on the server, from `staging`) | their own tests pass; lint is clean; the two bars of `CONTRACTS` §10 hold | — |
| 10 | The studio draws kinds and the system zoom from the IR; the old IR keys go | needs its own mock and approval first | — |
| 11 | Measure; improve cards and recipes until the target is met; release 2.0.0 | `BLOCKS_PLAN`, "How it is measured" | the owner's approval |

Steps 1, 2 and 4 depend on nothing open. Steps 3 and 5 use the proposals of §9.5, §9.7 and §9.8; say
no to one before its step starts, or it is built as proposed. Each step is its
own pull request on `v2`, with the tests of 1.57 green unless the step says which ones change.

### 8.1 Step 1, exactly *(review 2)*

Nothing changes how anything runs. It adds a registry, a command and one IR key.

**Every existing class and its kind.** `kind` is a class default; `FuncOp` takes it for each instance
from how it was declared, as `door` is set today (`core/ops/base.py:419`).

| 1.57 | kind |
|---|---|
| `LLMOp`; `LLMStepOp` (operonx-agents `step.py`) | `llm` |
| `EmbeddingOp` · `RerankOp` · `DecisionOp` | `embed` · `rerank` · `decide` |
| `VectorSearchOp`, `VectorUpsertOp`, `VectorDeleteOp` | `search` (verbs search, upsert, delete) |
| `DocFetchOp` | `fetch` |
| `BranchOp` · `InterruptOp` | `branch` · `human` |
| `GraphOp`, also the loop graph the library makes (`cycle_rewrite.py`) | `graph` |
| `EmitOp`; a `FuncOp` with `door="egress"` | `reply` |
| a `FuncOp` with `door="ingress"` | `trigger` |
| any other `FuncOp` (`@op`) | `transform`, until step 5 sorts them |
| the agent ops of operonx-agents (`compose.py`, `serve.py`, type `agent`) | `agent` |
| the agent "parts" the IR draws (`ir/extract.py:403-450`: memory, MCP tools) | `memory`, `tool` |
| `DummyOp` (`START`, `END`, `PARENT`) | none: a marker, not a block; B1 does not apply to it |

`OpType` entries with no class (`data`, `lambda`, `prompt`, `doc-processor`, `default`,
`tool-executor`, `mcp`) are not in the registry; the JSON lists them under `removed`. The `OpType`
literal and each op's `type` stay as they are in this step.

**Resource categories are not renamed in this step.** The registry records, for each kind, the 1.57
category and the v2 one: `llm` → `llm`, `embedding` → `embed`, `rerank` → `rerank`, `decision` →
`decide`, `vector_store` → `vector`, `doc_store` → `doc`, `auth` → `auth`. `onnx` is not a kind: it is a
backend of `decide` and `speech`.

**`operonx blocks --json`**: a new module `operonx/cli/blocks.py`, added to the `DELEGATED` table
(`cli/main.py:43`). Shape:

```json
{"version": 1,
 "kinds": [{"name": "llm", "group": "models", "tier": "primitive", "verbs": ["complete", "stream"],
            "resource_category": "llm", "category_1x": "llm", "built_on": [],
            "status": "built", "classes": ["operonx.providers.ops.llm.LLMOp"],
            "ports": {"in": [{"name": "prompt", "type": "str", "required": false, "description": "…"}],
                      "out": [...]}}],
 "removed": ["data", "lambda", "prompt", "doc-processor", "default", "tool-executor", "mcp"]}
```

`tier` is `primitive`, `composite` or `plain` (the kinds that name no resource). A kind with no class
yet has `"status": "planned"`, `"classes": []` and `"ports": null`. Policies and lint rules are added
by the steps that build them.

**The IR**: the node record (`ir/extract.py:588`) gains `block_kind`; the agent parts get it too.
`kind` (the class name) and `op_type` stay. Only a key is added, so `IR_VERSION` stays 1 here; it goes
up at step 3.

**Done when**: a test builds the JSON and compares every `classes` and `ports` entry with the code,
and fails for a class with no kind; a golden test shows the IR of the repository's example projects is
unchanged except for the added key; the studio is opened by hand on one project once.

### 8.2 Step 2, exactly *(review 2)*

`CONTRACTS` §1.3 has the rule. What is built:

- **Where.** The exception is classified in `BaseOp.run` where it is caught (`core/ops/base.py`, near
  line 1781), while it is still an object. Today it becomes the string `"Type: message"` first.
- **The handler's value.** `block.on_error(handler)` stays the way to wire it. The handler gains one
  parameter, `failed` (the typed value), and keeps `error`, `op` and `inputs` through 2.x. In `failed`,
  `block` is the op's full name.
- **The map.** `core/policy.py` already sorts errors for retry (`_http_status` at `:71`, the gRPC
  status, `_Transient` at `:113-199`); the map is built on it, not beside it:

| exception | type |
|---|---|
| `TimeoutError`, a deadline of `Timeout` | `timeout` |
| a connection error; HTTP 5xx | `transport` |
| HTTP 429 | `limit` |
| HTTP 401, 403 | `denied` |
| HTTP 404 | `not_found` |
| HTTP 409 | `conflict` |
| other HTTP 4xx; `LLMRefusalError` | `refused` |
| `ParserError`, `ValidatorError` | `invalid` |
| anything else | `internal`, with the exception's class name in `message` |

- **A survey first.** Providers raise mostly plain `ValueError` and `RuntimeError`; the builder lists
  each raise under `operonx/providers` with the type it should get, before changing any. The llm's
  fallback chain ends in a bare `RuntimeError` (`providers/ops/llm.py:905`) and must keep its cause.
- **`llm` in this step.** `on_failure=` and the `error` output stay, marked deprecated. A parse or
  validator failure goes to the handler as `invalid` when one is wired; with none wired it behaves as
  today (the fields are `None`, `error` is set, and what follows runs). They are removed at step 5.
- **Tests.** On `llm`, each type its Fails row lists. On one I/O block (`EmbeddingOp` with a fake
  backend), `timeout`, `transport` and `limit`. That a failure with a handler is still recorded in
  `$errors` as handled; that `errors="record"` and `errors="raise"` behave as in 1.57 with no handler.

## 9. Decisions and open points (the only list)

**Agreed by the owner on 2026-12-14** (after review 1; the second and third change a rule agreed
earlier, because the projects' code did not fit it):

1. **`Operon(graph)`** stays through 2.x as a deprecated form that returns an `ExecOp` and warns once
   (§2.1). The project is made only by `@operon`.
2. **Rule B6, a graph's shape.** A graph's shape may depend on **build parameters its `ExecOp` passes**
   (`ExecOp(graph, params={…})`, as `Operon(graph, params=)` today), which are in the IR and on the
   picture. It may not depend on config or environment read inside the graph's body. Why: sentiment_agent
   has 6 build-time switches; two change a prompt and one swaps an `llm` block for a `decide` block; a
   `branch` for each would need both arms' resources declared and alive.
3. **One typed `query`.** A store may declare **one** `query` operation that takes a typed query its
   backend checks (for mr-finance, the ontology's own query form, which the assistant's model writes:
   `assistant/ops.py:89-105`, `:475`). It never takes SQL text. Every other operation stays named.
4. **A block's resource** is a literal or a parameter of the graph; a parameter that picks among
   several is typed `Literal["decide:glide-2b", "decide:sl-2b"]`, so the picture shows every
   candidate. Plain Python typing, no new function. qc-snatcher's
   Jev evals pass the model as a `--set` input; the call bot looks up one script for each call.

**Still open.** Each has a proposal that is used in the pages until it is refused:

5. **Folders.** One package for each zone, with `zone.py` holding its `@operon` (proposed), or keep
   `app/` for declarations and `src/` for graphs, as mr-finance does on purpose.
6. **A job's items.** A store operation, a blob or a list is drawn with its source; any other function
   still runs and is drawn as "unknown source" (proposed).
7. **Connection.** Rename the transport's "session" to "connection" in 2.0 (proposed). It also frees the
   class name `Session` for the kind, which `operonx.app.serve` exports today.
8. **Three smaller ones from the contracts:** keep the class names (`LLMOp`… and add `HttpOp`,
   `CacheOp`…) (proposed); keep `@op` through 2.x as a deprecated `@transform` (proposed); `redis` as a
   `store` backend, records by key (proposed).
9. **The call bot's `agent:` resources** are dialogue scripts, not agents, and clash with the `agent`
   kind. Proposed: the project renames them `script:` when it moves.
