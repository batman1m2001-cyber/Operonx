# operonx 2: one tree of ops, from the socket to the picture

**Status (2026-12-14):** the direction of §2 is agreed by the owner: one tree of ops, declared in one
`@operon` as a plain list of entries (no `>>` above a graph: review 3), with `ExecOp` as the unit that
runs; so are the decisions of §9.1 to §9.6, §9.9, §9.12 and §9.13. The rest is proposed; the design debts left after step 8 are in §10. Nothing here is built. Revised the
same day after a first review round (three read-only passes: the three documents against each other,
against the library, against the three projects); what that round changed is marked *(review 1)*.

This page is above `V2_BLOCKS_PLAN.md` (the kinds; approved) and `V2_BLOCK_CONTRACTS.md` (each kind's
contract; proposed). **The order of work in §8 and the open points in §9 are the only ones:** the other
two pages point here.

**The question.** A project has two kinds of flow today: the graph (blocks wired in one `@graph`), and
the picture of the whole project (services, jobs, stores, outside systems and how they join). They are
made by two mechanisms. Should v2 make them one?

**The answer: yes.** One tree of ops, declared in one place and read at three zooms. The picture is the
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
| 2 | `JobOp` | an entry that runs when it is started: by hand or by a clock. Over a list, with a record, resume and `reduce` | `Job`, `Eval`, `OnlineEval` |
| 3 | `ExecOp` | **the unit of execution**: one graph and how it runs (build parameters, trace, errors, journal). One start is one run. An entry builds it from its `graph=`, unseen, as today; a script or a test writes `ExecOp(graph)` to run a graph directly | `Operon(graph, …)`, which `Job` and `Service` build unseen (`app/jobs/job.py:68`) |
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
meaning without a clash: through 2.x `Operon` is a deprecated subclass of `ExecOp` that warns once
(agreed, §9.1), so an old `Operon(g)` is still an `Operon`; the library's own checks
(`app/jobs/job.py:90`) change to `isinstance(x, ExecOp)`, and
`operonx migrate` rewrites it. The class of the tree that `@operon` returns is not a public name in
2.x. Nothing changes meaning silently. `Operon.serve()` goes (a service is
declared, §6 row 2).

### 2.2 How it is written

**One syntax (owner, 2026-12-14).** 2.0 adds a name only where 1.57 has none. A new need is first
written with what exists: the trigger factories (`http`, `websocket`, `webhook`, `schedule`), `graph=`,
`steps=[…]`, `items=`, `on_startup=`, `@X.reads` / `@X.writes`, `on_error`, `transient=`, and plain
Python (`Literal[…]`, `if`). A helper made to patch one case is refused in review. The new names are
only: `@operon`, `ServiceOp`, `JobOp`, `ExecOp`, `Session`, `Queue` (with `.publish` and `.consume`),
`Verdict`, `.join()`, `map_`, `@transform`, `@check`, `@trigger`, `@reply`; and the options `uses=`,
`session=` on a block, `fallback=` on a block, `idempotent=` on a write, `resource=` and `tables=` on
a `Store`.

**`>>` has one meaning in operonx: data flows, inside a `@graph`** *(review 3, agreed)*. An earlier
draft wired the top level with `START >> entry >> ExecOp(graph) >> END`. It is dropped: no data flows
between entries, the edge from an entry to its graph is the option `graph=` that 1.57 already has, and
a link between two entries written by hand can go stale. The links are computed (§3).

```python
@operon
def educa_reminder_agent():
    ServiceOp("call", websocket("/ws/call", workers=env("WS_WORKERS", 4)),
              graph=ws_callbot_pipeline, trace_id="call_id", max_inflight=4000,
              on_startup=[configure_thread_pool, start_audio_pool, warmup_llm_at_boot])
    ServiceOp("call_summary", http("POST", "/api/v1/calls/summary/batch"),
              graph=call_summary_api, input="request")
    JobOp("backfill_call_logs", graph=backfill_log,
          items=call_log_files, input="file", key="name", concurrency=8)
```

| in an `@operon` | means |
|---|---|
| `ServiceOp(…)`, `JobOp(…)` | an entry of the project. It is registered where it is made, as a block is in a `@graph`; the function returns nothing. The call still gives the entry, so a job in the same function can be a step: `steps=[preflight, score]` |
| `graph=` | the graph the entry runs; the entry builds its `ExecOp` from it. Build parameters are passed as today: `variants=` on a service (`app/declare.py:206`); a job also takes `ExecOp(graph, params=…)` as its graph (`app/jobs/job.py:90`), and in 2.0 the project's trace, retry and journal settings apply to it too (1.57 drops them there, `job.py:79-83`) |
| `on_startup=` | as 1.57: hooks that run in each worker process of that entry, in order, before it accepts |
| an `@operon` called inside | a zone |
| the same graph in two entries | two ways to start the same work. Each start is its own run |

Declaring a job does not run it: a job runs when it is started by hand (`operonx run`) or by its clock
(`schedule=`). A service is up while `operonx serve` runs.

**When it is built** *(review 4; agreed, §9.12)*. Decorating does nothing but record the
function. The tree is built when the project is loaded: `[project] app = "main:educa_reminder_agent"`
in `operonx.toml` names the root, as it names the `Application` today, and the CLI, the server and
`operonx extract` build it once. A zone is built when its parent calls it, never as a root of its own.

**It checks itself when it is built** *(asked by the owner)*. An error when the project is loaded,
with the file and line. "A graph" below is a `@graph` or a `with GraphOp(...)` block:

| refused | what to do instead |
|---|---|
| `>>`, `START` or `END` in an `@operon` | wiring is for a `@graph`; an entry names its graph with `graph=` |
| a block or a `@graph` called directly in an `@operon` | give it to an entry: `graph=` |
| a `ServiceOp` or `JobOp` made inside a graph | hand work over through a `queue` |
| two entries with one name in the project, in any zone | a job's name is its command-line name and its record folder (`<record_dir>/<name>`), so it is one for the whole project |
| an entry with neither `graph=`, `steps=` nor an `asgi` app | |
| `>>` between ops outside any graph | in 1.57 this does nothing and says nothing; in v2 it raises |

An entry made outside any `@operon` is not refused: it belongs to no project and can be run
directly, as scripts, tests and `Eval` do today (`JobOp(...).run()`).

**An entry of another zone** *(review 4; agreed, §9.13)* is named by its address:
`steps=["eval/qc_eval", report]`, `uses=["eval/qc_eval"]`. It is looked up when the tree is built,
and a wrong address is an error there.

### 2.3 Entries keep their options; a job's steps

- **`ServiceOp` takes what `Service()` takes, `JobOp` what `Job` takes, `@operon(...)` what
  `Application` takes except `services=` and `jobs=` (the entries register themselves), `ExecOp` what
  `Operon(graph)` takes.** Nothing moves; `on_session` /
  `on_close` / `session=` (already deprecated) are removed. So `graph`, `on_startup`, `inputs`, `output`, `on_item`, `record_dir`, `fail_run`, `preflight`, `keep_runs`, `variants`, `body`,
  `middleware`, per-item `retry` / `timeout` / `concurrency` / `on_error` all stay where they are.
  `Eval` and `OnlineEval` stay subclasses of the job. *(review 1: an earlier draft grouped options into
  `Limits` and `Show`; dropped, it added names and no meaning.)*
- **A job's steps** are a list, as in 1.57, and are *uses* of jobs:
  `JobOp("main", steps=[preflight, ingest, score, report])`. A job of steps has no graph of its own, as
  in 1.57 (`Job._check_steps`). A job may be a step of several jobs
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
| **system** (the picture) | entries, resources, outside systems, zones | the `@operon`, and computed threads (§3) |
| **graph** | blocks and their edges | the `@graph` |
| **block** | kind, verb, resource, ports, policies | the block's contract |

A thread of the picture is a fact a block already states. `store · write` on `store:calls` inside the
graph of the `call` entry **is** the thread "call writes calls".

## 3. How each thread of the picture is obtained

Nothing joins two entries by hand. A block states the resource it touches and the direction (its
verb); two entries are joined on the picture because they touch the same resource. The picture has
seven kinds of thing: services, jobs, stores, queues, caches and blobs, models, outside systems. A zone
is a frame around them.

| thread | v2 source | exact? |
|---|---|---|
| entry runs a graph | the entry's `graph=` | yes |
| clock starts a job | `JobOp(schedule=)` | yes |
| graph reads / writes a store, cache, blob | a `store` / `cache` / `blob` block: resource and verb | yes |
| graph uses a model | an `llm`, `embed`, `decide`, `speech`… block: resource | yes: a literal, a build parameter, or every candidate of a declared list (§9.4) |
| graph calls outside | an `http` or `tool` block: resource `http:<name>` | yes |
| graph holds a graph | a `graph` block that names the `@graph` it runs | yes |
| graph hands work to an entry | a `queue · publish` block, and a `JobOp(items=ORDERS)` that drains that queue (`CONTRACTS`, `queue`) | yes |
| a job's steps, in order | `steps=[a, b, c]` | yes |
| a job reads another job's record | a `runs:<job>` read | yes |
| a job's items | `items=` is a store operation, a blob, a queue or a list (open point 8) | yes, when it is one of the four |
| a service resumes a run | `ServiceOp(resume=)` | yes |
| an outside system calls in | the service's trigger, and `Outside(…)` for who calls | yes |
| startup hooks | the entry's `on_startup=` | yes |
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
  - an `asgi` app, a middleware, a script: `uses=[transactions, change]` (the store operations and
    graphs it calls). `uses=` is new in 2.0. mr-finance's `Gate` middleware writes to the ledger before any route runs;
  - a service that starts a job as a process (qc-snatcher's workbench runs `operonx run qc_eval`):
    the same option, `uses=[qc_eval]`;
  - another system that calls in (the telco): 1.57's `Outside("telco", …)`, as today.

## 5. What goes

- The bytecode scan (`stores.touched_by`), the `@Outside.calls` mark (a call out is an `http` block)
  and `@op(reads=, writes=)`. `@Store.reads` / `@Store.writes` do **not** go: they change meaning
  (`CONTRACTS`, `store`), and lint C21, built on the old marks, is rebuilt on the operations.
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
| 1 | "session" is five things: the connection (`BoundedSession` family), `Service(session=)` (read only to print it), `session_id` = `thread_id`, an eval target, and the v2 `session` kind | the transport object is a **connection**; `session` means only the v2 kind; `Service(session=)` and `session_id` go (agreed, §9.9) | low; medium for the rename, since the call bot's doors call `current_session()` | 2.0, step 3 |
| 2 | a service is declared three ways: `[[serve]]` (deprecated), `Service()`, `Operon.serve()`; and a `schedule` listener may sit on a Service | `ServiceOp` only; a clock only on a `JobOp` (`schedule=`, as 1.57) | low | 2.0, step 3 |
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
| 3 | The tree: `ExecOp` (the engine class, with `Operon` as its deprecated subclass); the `@operon` registry and its checks (§2.2); `ServiceOp` and `JobOp` over today's `Service` and `Job`; `Application` built from the tree; the CLI reads the tree; the IR gains the system zoom and `source` on held graphs and reads the app's manifest; `[[serve]]`, `Operon.serve()` and `Service(session=)` go, and "connection" replaces the transport's "session" (§6 rows 1, 2, 9) | the three projects' entries are declared with `@operon` in a test and `operonx run` / `serve` behave the same; every refused form in §2.2 has a test | nothing open (§9.7, §9.8 agreed) |
| 4 | Graph mechanics (`CONTRACTS` §7): the branch join, ending a graph early with `decided`, the strict join of `map`, build parameters | sentiment_agent's root graph and the call bot's `is_audio` route are rewritten in tests and give the same outputs | nothing open |
| 5 | The blocks, in the order of `CONTRACTS` §10; doors renamed to `trigger` / `reply` and found by one function; one registration per provider category, and the category names; the `runs:` read; the names used twice (§6 rows 3, 5, 8, 10) | each has a contract test, one backend and one real use | open point 10 |
| 6 | Lint B1–B10 and `operonx migrate` (it reports, and rewrites only mechanical renames); the dead code of §6 row 11 | run on the three projects; the reports are read by hand | built on §9.1 and §9.2 (agreed) |
| 7 | Routes without a router graph (rule 3): one graph for each action | mr-finance's ledger has no `keep_ledger_flow` | — |
| 8 | Cards, recipes, the map, `operonx know`; the `AGENTS.md` template shrinks | every example runs in tests; map and card sizes are measured | — |
| 8b | Consolidation before the projects move (§10): debts 2, 3, 5, 6, the registry half of 1, and the small defects of §10.9 | one way to declare an entry; ports from one method; `@X.reads` / `@X.writes` have one meaning; `runs:` needs no path; the tests of step 8 still pass | — |
| | *Built (branch `v2-step8b-consolidate`):* debts 3, 5, 6, the registry half of 1 and §10.9 are settled; debt 2 is half done: the tree is `Application.tree` and the options are one list, but `Application(services=, jobs=)`, `Service()` and `Job()` are still public (8c below) | | |
| 8c | The rest of debt 2 (§10.2, "Left after 8b"): the old declaration leaves the public API, and every test, example, scaffold and guide declares its entries in an `@operon` | `Application(services=, jobs=)`, `Service()` and `Job()` are not public; the suite passes | 8b |
| | *Built (branch `v2-step8c-debts`):* 8b and 8c are settled, so is debt 2 (§10.2); debt 8 is settled too (§10.8), before step 9 by the owner's choice: the old names are gone and `operonx migrate` rewrites or lists each. Still open: the scheduler half of debt 1 (after step 9), and debt 7, left by decision | | |
| 9 | The three projects move to v2, each on its own branch (the call bot on the server, from `staging`) | their own tests pass; lint is clean; the two bars of `CONTRACTS` §10 hold | — |
| 10 | The studio draws kinds and the system zoom from the IR; the old IR keys go | needs its own mock and approval first | — |
| 11 | Measure; improve cards and recipes until the target is met; release 2.0.0 | `BLOCKS_PLAN`, "How it is measured" | the owner's approval |

Steps 1, 2 and 4 depend on nothing open. Step 5 uses the proposal of §9.10; say
no to one before its step starts, or it is built as proposed. Each step is its
own pull request on `v2`, with the tests of 1.57 green unless the step says which ones change.

### 8.1 Step 1, exactly *(review 2)*

Nothing changes how anything runs. It adds a registry, a command and one IR key.

**Every existing class and its kind.** `kind` is a class default; `FuncOp` takes it for each instance
from how it was declared, as `door` is set today (`core/ops/base.py:407`, `:437`, set at `:502-505`):
the class attribute is `kind_default` and the instance has a `kind` slot. `FuncOp`'s default is
`transform`; its instances may be `trigger` or `reply`.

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
| the agent "parts" the IR draws (`ir/extract.py:370`, `:395-470`) | the model part: `llm`; memory: `memory`; a tool part keeps the kind of what backs it, as `_TOOL_NODE_KIND` already tells them apart (`ir/extract.py:369-376`): function or op → `transform`, graph → `graph`, agent → `agent`, MCP → `tool` |
| `DummyOp` (`START`, `END`, `PARENT`) | none: a marker, not a block; B1 does not apply to it |

`OpType` entries with no class (`data`, `lambda`, `prompt`, `doc-processor`, `default`,
`tool-executor`, `mcp`) are not in the registry; the JSON lists them under `removed`. The `OpType`
literal and each op's `type` stay as they are in this step.

**Resource categories are not renamed in this step.** The registry records, for each kind, the 1.57
category and the v2 one: `llm` → `llm`, `embedding` → `embed`, `reranking` → `rerank`, `decision` →
`decide`, `vector_store` → `vector`, `doc_store` → `doc`, `keycloak` and `oauth2` → `auth`. `onnx` is not a kind: it is a
backend of `decide` and `speech`.

**Where the registry is.** One table in a new module `operonx/core/kinds.py`: for each kind its
tier, verbs, categories, what it is built on, a one-line description, and its classes as dotted names
(strings, so the core does not import `operonx-agents`). A class also carries `kind_default`; the
test checks the two agree. Verbs belong to the kind; a class that covers only some
(`VectorUpsertOp`) lists its own.

**`operonx blocks --json`**: a new module `operonx/cli/blocks.py`, added to the `DELEGATED` table
(`cli/main.py:43`). Shape:

```json
{"version": 1,
 "kinds": [{"name": "llm", "tier": "primitive", "verbs": ["complete", "stream"],
            "description": "…", "resource_category": "llm", "category_1x": ["llm"], "built_on": [],
            "status": "built",
            "classes": [{"name": "operonx.providers.ops.llm.LLMOp", "verbs": ["complete", "stream"],
                         "ports": {"in": [{"name": "prompt", "type": "str", "required": false,
                                           "description": "…"}], "out": [...]}}]}],
 "removed": ["data", "lambda", "prompt", "doc-processor", "default", "tool-executor", "mcp"]}
```

`tier` is `primitive`, `composite` or `plain` (the kinds that name no resource). There is no `group`:
the groups are headings in the documents, not part of the model *(review 3)*. Ports are per class.
No class has ports today: every provider op builds its schema in `__init__` (`llm.py:466-547`,
`embedding.py:61-73`, `vector_search.py:66-78`). Step 1 adds a classmethod `static_ports()` to each
provider op, giving the ports every instance has (without the `resource` port, which exists only
when the resource is a parameter, and without an llm's per-field outputs); `__init__` builds on it.
A class whose ports are set per instance (`FuncOp`, `GraphOp`, `BranchOp`, the agent ops) has
`"ports": null`. A kind with no class yet has `"status": "planned"` and `"classes": []`. Policies and
lint rules are added by the steps that build them.

**The IR**: the node record (`ir/extract.py:588`) gains `block_kind`; the agent parts get it too. For
`START`, `END` and `PARENT` it is `null`.
`kind` (the class name) and `op_type` stay. Only a key is added, so `IR_VERSION` stays 1 here; it goes
up at step 3.

**Done when**:

- a test builds the JSON and checks that every dotted name resolves (a name whose package is not
  installed is skipped) and that its ports are the class's `static_ports()`, and that an instance has
  at least those;
- a test walks every `BaseOp` subclass defined under `operonx.` (not under a `tests` package) and fails
  for one with no kind. Exempt: `DummyOp` (a marker) and abstract bases (`VectorStoreOpBase`,
  `vector_search.py:27`). The same test for `operonx_agents.` lives in `packages/operonx-agents/tests` and
  runs when that package is installed;
- a golden test: the first commit of the step saves the IR of two example projects under `examples/`
  (`examples/python/ex17_jobs`: a service and three jobs, one of steps; `ex18_variants`: services) as it is in 1.57; the last commit shows it is unchanged except
  for the added key;
- the studio is opened by hand on one project once.

### 8.2 Step 2, exactly *(review 2)*

`CONTRACTS` §1.3 has the rule. What is built:

- **Where.** The exception is classified in `BaseOp.run` where it is caught (`core/ops/base.py:1731`), while it is still an object. Today it becomes the string `"Type: message"` first.
- **The handler's value.** `block.on_error(handler)` stays the way to wire it. The handler gains one
  parameter, `failed` (the typed value), and keeps `error`, `op` and `inputs` through 2.x. In `failed`,
  `block` is the op's name as the error record has it today (`self.name`, `base.py:1784`).
- **The map.** `core/policy.py` already sorts errors for retry (`_http_status` at `:71`, the gRPC
  status, `_Transient` at `:113-199`); the map is built on it, not beside it. It maps only what the
  code raises today. Rows are tried from the top, so a timeout that is also a transport error
  (`httpx.TimeoutException`) is a `timeout`, except `httpx.ConnectTimeout` (the request never reached the other side): `transport`. An exception that matches no row is looked up again
  through its `__cause__` chain, because `EmbeddingError` and `RerankError` wrap every error
  (`providers/ops/embedding.py:105-111`, `rerank.py:164`):

| exception | type |
|---|---|
| `TimeoutError`, `asyncio.TimeoutError` (Python 3.10), a deadline of `Timeout`; gRPC `DEADLINE_EXCEEDED` | `timeout` |
| a connection error; HTTP 5xx; gRPC `UNAVAILABLE`, `INTERNAL`; a type added with `TRANSIENT.also` | `transport` |
| HTTP 429; gRPC `RESOURCE_EXHAUSTED` | `limit` |
| HTTP 401, 403; gRPC `UNAUTHENTICATED`, `PERMISSION_DENIED` | `denied` |
| HTTP 404; gRPC `NOT_FOUND` | `not_found` |
| HTTP 409; gRPC `ALREADY_EXISTS`, `ABORTED` (still retried, as `policy.py:86-88` does today) | `conflict` |
| other HTTP 4xx; gRPC `INVALID_ARGUMENT`, `FAILED_PRECONDITION`; `LLMRefusalError` | `refused` |
| an llm parse or validator failure (below) | `invalid` |
| anything else | `internal`, with the exception's class name in `message` |

- **`attempts`** in `failed` is the op's own count under its retry policy (the frame's attempt). The
  llm's inner transport retries are not counted.
- **`$errors` and the trace.** The entry in `$errors` (`core/states/state.py:389`) and the op's trace record
  gain one key, `failed`, with the type. No existing key changes.

- **A survey first.** Providers raise mostly plain `ValueError` and `RuntimeError`; the builder lists
  each raise under `operonx/providers` with the type it should get, before changing any. The llm's
  fallback chain ends in a bare `RuntimeError` with no cause (`providers/ops/llm.py:880-906`; the
  primary's error is swallowed at `:857-861`). In this step it raises `LLMRefusalError` when every
  model refused, and otherwise raises `from` the last error, so the map sees it.
- **`llm` in this step.** `on_failure=` and the `error` output stay, marked deprecated. In 1.57 a
  parse or validator failure raises nothing: it is recorded as a string (`providers/ops/llm.py:1078`),
  and `ParserError` / `ValidatorError` exist but are never raised. In this step, when a handler is
  wired, the llm raises those two there, and the handler gets `invalid`; `on_failure=` is then ignored,
  with a warning when the graph is built. With no handler wired it behaves as today (the fields are
  `None`, `error` is set, and what follows runs). `on_failure=` and `error` are removed at step 5.
- **A 1.57 handler** that already has a parameter named `failed` starts to receive the value
  (`ERROR_EDGE_VARS`, `core/ops/_events.py:109`); the release notes say so.
- **Tests.** On `llm`, each type its Fails row lists. On one I/O block (`EmbeddingOp` with a fake
  backend), `timeout`, `transport` and `limit`. That a failure with a handler is still recorded in
  `$errors` as handled; that `errors="record"` and `errors="raise"` behave as in 1.57 with no handler.

## 9. Decisions and open points (the only list)

**Agreed by the owner on 2026-12-14** (after review 1; the second and third change a rule agreed
earlier, because the projects' code did not fit it):

1. **`Operon(graph)`** stays through 2.x as a deprecated form that returns an `ExecOp` and warns once
   (§2.1). The project is made only by `@operon`.
   *(Changed by the owner on 2026-12-15: `Operon(graph)` is removed, with the other old names, once
   the three projects have moved, §10.8. `operonx migrate` rewrites it.)*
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

**Agreed by the owner on 2026-12-14, after review 3** (the design had grown; these cut it):

5. **No `>>` above a graph.** An `@operon` is a plain list of entries; an entry names its graph with
   `graph=`; a job's steps are the list `steps=[…]`. `START`, `>>` and `END` belong to `@graph` only
   (§2.2). This replaces the chain form agreed earlier the same day.
6. **Six smaller cuts.**
   - `@X.reads` / `@X.writes` become the operation itself: the first parameter is the backend's
     handle, and the decorator takes options (`CONTRACTS`, `store`). It is a change of meaning, said
     as one.
   - `JobOp(items=QUEUE)` drains what is waiting and then ends; it is started by hand or by its clock.
     One message is one item.
   - A hot block is one with `transient=True`. No flag is added.
   - Any exception raised in a `@check` is a failure of type `invalid`.
   - `group` is not part of the model. The eight groups are headings in the documents.
   - The nine failure types stay; the map covers only what the code raises today (§8.2).

**Still open.** Each has a proposal that is used in the pages until it is refused:

7. **Folders** (agreed 2026-12-14). One package for each zone, with `zone.py` holding its `@operon`; not
   `app/` for declarations and `src/` for graphs, as mr-finance does on purpose.
8. **A job's items.** A store operation, a blob, a queue or a list is drawn with its source; any other function
   still runs and is drawn as "unknown source" (agreed 2026-12-14).
10. **Three smaller ones from the contracts:** keep the class names (`LLMOp`… and add `HttpOp`,
   `CacheOp`…) (proposed); keep `@op` through 2.x as a deprecated `@transform` (proposed); `redis` as a
   `store` backend, records by key (proposed).
11. **The call bot's `agent:` resources** are dialogue scripts, not agents, and clash with the `agent`
   kind. Proposed: the project renames them `script:` when it moves.
   *(Dropped by the owner on 2026-12-16: the category stays `agent:`, §12.1 point 5.)*

**Agreed by the owner on 2026-12-14, after review 4** (they keep their numbers):

9. **Connection.** The transport's "session" is renamed "connection" in 2.0: `BoundedConnection`,
   `WebSocketConnection`, `current_connection()`, and the Protocol (`app/serve/protocol.py:102`). Only
   names change; feed, recv and backpressure are not touched. `Session` then means only the kind.
   `operonx migrate` rewrites the names.
12. **When the tree is built** Lazily, when the project is loaded;
    `[project] app = "module:function"` names the root `@operon`; a zone is built by its parent (§2.2).
13. **An entry of another zone** Named by its address, a string
    (`"eval/qc_eval"`), in `steps=` and `uses=`. In the same zone the entry itself is used.

## 10. Design debts after step 8 (to settle before 2.0)

Found by reading the reports of steps 1 to 8 against the code (branch `v2-step8-know`). Each is
what was built, what it costs, the smallest clean design, its size and when. Paths are under
`operonx/` unless they say otherwise.

| # | debt | size | when |
|---|---|---|---|
| 1 | join and early end are hidden nodes; an item parked on a sequential edge still starts after the end | small | registry half **done in 8b**; the scheduler half after step 9 (trigger below) |
| 2 | `@operon` builds a 1.x `Application`; two ways to declare an entry | large (the callers) | **done in 8b and 8c** |
| 3 | ports are `null` for the kinds with verbs; a second source in `operonx know` | small | **done in 8b** |
| 4 | the B rules read source, not the IR | medium | during step 9 |
| 5 | `@X.reads` / `@X.writes` have two meanings, and a call guesses its form | small | **done in 8b** |
| 6 | `runs:` is not a resource: it needs a folder as input | small | **done in 8b** |
| 7 | `tool` and `auth` are kinds with no block | — | leave |
| 8 | old names kept beside new ones | small | **done** (branch `v2-step8c-debts`, before step 9) |

### 10.1 Join and early end are hidden nodes

**What was built.** `.join()` adds a hidden `_BranchJoin` named `<branch>__join`
(`core/ops/flow/branch_op.py:271`, `:288`); a check declared `-> Verdict` gets a hidden `_GraphEnd`
named `<check>__end` (`core/ops/transform/check.py:149`, `:185`). `GraphOp.build` wires both
(`wire_joins`, `wire_ends`; `core/ops/graph/graph_op.py:396-397`). The join uses the scheduler's soft
edges, which already count as one arrival between them (`_count`, `core/ops/graph/task_scheduler.py:1228`):
that is the OR the join needs. The end adds an `ended` list (`:459`, `:1316-1317`) that `_route` reads
before it dispatches (`:1346-1353`). An item parked on a sequential edge is dispatched from
`seq_queues` (`:1505`, `:1735`) without passing `_route`, so it still starts after the graph ended:
`tests/internal/core/ops/test_check.py:414` is a strict xfail for it. The two hidden classes are
also listed as classes of `branch` and `check` (`core/kinds.py:280`, `:313`), so `operonx blocks`
shows them.

**What it costs.** A known wrong behaviour: work after a check ended the graph, on a stream with
`sequential` edges. Two internal classes appear in the kinds' JSON and in the cards as if a user
could write them.

**Proposal.** Keep the hidden nodes: they are ordinary nodes, with a `hidden` role in the IR
(`ir/extract.py:755-757`), and they use only what the scheduler already has. Moving join and end
into the scheduler would change its dispatch path for no new behaviour. Two changes: (a) in
`kinds.py` mark the two classes hidden, and leave them out of `cli/blocks.py` and `know/`;
(b) at the two places a parked item leaves `seq_queues`, skip it when its context is ended, with the
same test `_route` makes; the xfail becomes a test. (b) is on the dispatch path that the call bot's
measured capacity rests on (§6, "Not touched"). Measure before and after, on the call bot, at the
same CCU and workers: the CCU run (`docs/CCU_CAPACITY_PLAN.md`, "Reproduce"), the per-packet loop
cost and the stream bench. When no check has ended a graph, `ended` is empty and the new test is one
falsy check; the numbers must not move.

**Size** small. **When** (a) in 8b. (b) after step 9, when the call bot has moved and can be
measured; trigger: a project ends a graph with a check on a sequential stream, or step 11 at the
latest.

**Settled in 8b: (a).** `KindClass` has `hidden`; `_BranchJoin` (kind `branch`) and `_GraphEnd`
(kind `check`) are `hidden=True`: they keep their kind in the registry, and `cli/blocks.py` and
`know/` leave them out. **Left: (b)**, the scheduler half, untouched; the xfail stays.

### 10.2 `@operon` builds a 1.x `Application`

**What was built.** `_build` flattens the tree into `_Built(Application)` with `services=` and
`jobs=` (`app/tree.py:369`, `:383-394`; the subclass at `:340`). `ServiceOp` calls `Service()`
(`:444-472`); `JobOp` subclasses `Job` (`:475`). The CLI, the server and the job runner read the
`Application` (`cli/run.py:36`, `cli/serve.py:54`, `app/serve/app.py:1094`). Zones, addresses and
`uses=` reach the IR's `system` key only through the private `app._tree` (`ir/extract.py:1470`,
`:1478`). The options are listed twice, once for `@operon` (`app/tree.py:298-301`, `:402-418`) and
once for `Application` (`app/application.py:80-99`). `Service` checks only `asgi` listeners
(`app/declare.py:290-299`), so `ServiceOp("x", schedule(every=...))` is taken, which §6 row 2 forbids.

**What it costs.** Two declaration models live side by side, both public. Each option the
`Application` has must be plumbed through the tree by hand (step 5e did it for `middleware` and
`on_startup`). An `Application` made without the tree has no system zoom. A forbidden form is
accepted.

**Proposal.** The tree is the only declaration. `Application(services=, jobs=)`, `Service()` and
`Job()` leave the public API; `ServeSpec` and `Job` stay as the internal types an entry builds.
`_Built` folds into `Application`, which takes the built tree and keeps its options in one list.
`extract_system` reads the same tree the CLI reads, through a public attribute. `ServiceOp` refuses
a `schedule` listener with the hint "a clock is on a `JobOp`". Touches `app/tree.py`,
`app/application.py`, `app/declare.py`, `ir/extract.py`; removes `_Built` and the second option
list.

**Size** medium. **When** before step 9 (8b): the projects then move once, onto the only form.

**Settled in 8b (the library half).** `_Built` is gone: `_build` makes a plain `Application` and
sets the public `Application.tree`; `Application.job`, `.serve(only=)` and `.asgi(only=)` look an
address up in it; `extract_system` reads `app.tree`. The options are one list,
`app/declare.py` `_OPTIONS`: `@operon(...)` and `Application(...)` take them as keywords and
refuse any other (`options_of`); the second list in `app/tree.py` is gone. `ServiceOp` refuses a
`schedule` listener: "a clock is on a JobOp".

**Left after 8b (8c).** `Application(services=, jobs=)`, `Service()` and `Job()` are still public.
Larger than "medium" once counted: the old form is written in 35 test files (a third of them
write a project's `main.py` as text), 19 examples, `operonx add` (it edits `APP =
Application(...)` lists) and `operonx init`'s template, the guides (`02-composition`,
`05-project-layout`, `07-evals`, `docs/guide/*`), the agents and kb packages and
`scripts/bench_doorless.py`; `Service(` in 35 test files, `Job(` in 23. About 45 uses of the
deprecated `on_session` / `on_close` in serve tests reach the serve layer only through
`Service()`, which `ServiceOp` refuses: removing `Service` removes those hooks and their tests
with it. A serve test that builds an application from specs made beforehand
(`Application("t", services=list(specs)).asgi()`) becomes `build_app(specs)` or an `@operon`.
Done as its own step, so the suite passes in each commit.

**Settled in 8c.** `@operon` with `ServiceOp` / `JobOp` is the only public declaration.
`Service()` became the private `declare._service` (it no longer registers), `Job` leaves
`operonx.app` and `operonx.app.jobs` (the base of `JobOp` and `Eval` stays at
`app/jobs/job.py`), and `Application(manifest)` takes only a manifest; the tree builds one
through `Application._of_tree`. The `on_session` / `on_close` hooks are gone from the serve
layer (`ServeSpec`, the runner, the playground, `describe()`); `ServiceOp` refuses them with
what to write instead. Every test, example, guide, `operonx init`'s template and `operonx
add` declare an `@operon`; `operonx migrate` renames `Service(` / `Job(` where every use is a
call and lists the hooks and `Job` used as a class.

### 10.3 Ports are `null` for the kinds with verbs

**What was built.** `BaseOp.static_ports()` returns `None` by default (`core/ops/base.py:600`), and
`operonx blocks --json` prints that as `ports: null` (`cli/blocks.py:45-51`). That is right for
classes whose ports are set per instance (`FuncOp`, `GraphOp`, `BranchOp`, `MapOp`). It is also
`null` today for the one-class-with-`verb=` blocks: `StoreOp`, `CacheOp`, `BlobOp`, `QueueOp`,
`SpeechOp`, `MemoryOp`, `SessionOp` (`sessions.py:183`), and for `AgentOp`, `LLMStepOp`,
`InterruptOp`. Step 8's `operonx know` reads a module-level `_ports(verb)` instead
(`know/__init__.py:99-102`), which exists in four modules (`providers/ops/blob.py:42`, `cache.py:44`,
`queue.py:46`, `speech.py:49`); `app/jobs/runs.py` has both (`:42`, `:98`). `StoreOp`, `MemoryOp` and
`SessionOp` have neither, so neither path shows their ports.

**What it costs.** The fact the registry exists to hold has two sources, and the JSON the studio
will read (step 10) has no ports for seven kinds.

**Proposal.** `static_ports(verb=None)` on `BaseOp`; a class with verbs answers per verb, and the
JSON gives `ports: {verb: {in, out}}` for it. The module-level `_ports` become that method;
`StoreOp`, `MemoryOp` and `SessionOp` gain it. `know/` and `cli/blocks.py` call the one method;
`_verb_ports` goes. `null` then means only "set per instance".

**Size** small. **When** before step 9 (8b): the cards are read by the agents that do step 9.

**Settled in 8b.** `BaseOp.static_ports(verb=None)`. `BlobOp`, `CacheOp`, `QueueOp`, `SpeechOp`
and `MemoryOp` answer per verb (`None` with no verb); their module-level `_ports` moved into the
method. `InterruptOp`, `AgentOp`, `AgentDoorOp`, `LLMStepOp` give fixed ports (an `AgentOp` with
`stream=True` has `event` in place of the result's outputs; an `LLMStepOp`'s template names are
inputs per block). `cli/blocks.py` `class_ports` is the one reader; the JSON gives
`ports: {verb: {in, out}}`; `know/` calls it and `_verb_ports` is gone. **Differs from the
proposal:** `StoreOp` and `SessionOp` stay `null`: an operation's inputs are its own function's
parameters, which is what `null` ("set per instance") means.

### 10.4 Lint reads source, not the IR

**What was built.** `lint/blocks.py` decides B1 to B10 from an index of the project's source; the
project is never imported, and a rule says nothing rather than guess (`lint/blocks.py:5-9`). The
step 6 report lists six rules as partial for that reason: B2, B3, B7, B8, B9, B10. The C rules are
split the same way: C1 and C2 build the application (`lint/build.py:1-13`, `Application.find`),
the others read one module's AST and stay dependency-free (`lint/rules.py:3`, `lint/shape.py`). The
IR, built by the same import C1 already does, has `block_kind`, the resource and the verb on every
node.

**What it costs.** A rule about kinds, resources, doors or hot blocks misses what only the built
graph knows (a kind set at run time, an op reached through a name), so "lint is clean" at step 9
says less than it seems.

**Proposal.** Keep the AST for what only source shows (B2's I/O calls, B4, B5, B6). Decide the facts
about nodes (B1, B3, B7, B8, B9, B10, and B2's kind half) from the IR, in the pass beside C1 in
`lint/build.py`, which already imports the project in its own environment. A rule then reads one
source of facts. Touches `lint/build.py` and `lint/blocks.py`; removes the index lookups those rules
use.

**Size** medium. **When** during step 9: the first project's report, read by hand, shows which of
the six miss something; those move to the IR, the others stay.

**Settled on 2026-12-15.** B1, B2's kind half, B3's blocks, B9 and B10 read the built graph, in the
pass beside C1 (`operonx lint --build`); B4 to B8 and the declaration halves of B1, B2 and B3 stay
on source, since they judge how something is written or sit in `resources.yaml`. Open: plain
`lint`, `check` and `migrate` do not build, so they no longer show the moved findings; step 9
decides whether `lint` builds by default.

### 10.5 `@X.reads` / `@X.writes` have two meanings

**What was built.** With `resource=` on the `Store`, the decorator makes an operation; without it,
it is the 1.x mark, kept with a warning (`stores.py:173-193`, the switch at `:176` and `:190`;
`:268-273`). The operation then picks its form at each call (`stores.py:234-241`): called with
positional arguments it assumes the first is a handle and calls the function; inside a graph it
makes a node; elsewhere it opens its own handle (`_run`, `:247`).

**What it costs.** The same decorator means two things, decided by an argument elsewhere. A call
with a stray positional argument is taken for a handle and fails inside the backend, not at the
call.

**Proposal.** One meaning: a `Store` with no `resource=` refuses `@X.reads` / `@X.writes`, with the
migrate hint (the projects are rewritten at step 9 anyway; §9.6 already calls it a change of
meaning). The handle is not passed by hand: `_run` keeps the open handle in a context variable of
its store, and an operation called inside another operation of the same store uses it. An
operation then takes keywords only, and a positional argument is refused. Touches `stores.py`;
removes the 1.x mark path and the positional guess.

**Size** small. **When** before step 9 (8b): the projects' store code changes once.

**Settled in 8b**, as proposed. A `Store` with no `resource=` refuses `@X.reads` / `@X.writes`
(naming `resource=` and `operonx migrate`); `_warn_1x` is gone. An operation takes keywords only.
The open handle is the store's context variable (`Store._open`, set by `Store._handle`, used by
`_run` and by `StoreOp`'s core): an operation called inside another of the same store, outside
a graph or inside a store node, runs on it, in its transaction; a write inside a read is refused.
A `Session`'s operations keep the live object as a positional argument: outside a run it is the
only way to give one (tests), and nothing is guessed.

### 10.6 `runs:` is filed under `store` and needs a folder

**What was built.** `RunsOp` reads `<record_dir>/<job>/<run id>/` (`app/jobs/runs.py:9`); its kind is
`store`, verb `read` (`:62-68`, `core/kinds.py:209-210`). `runs:` is a prefix the op parses (`:38-39`,
`:85-90`), not a category the resource hub knows, and `record_dir` is a required input (`:44-47`).

**What it costs.** Each graph that reads a record must be given the folder, which §6 row 4 says
should be a resource key; and the picture's `runs:` thread is a name, not a resource. The kind
(`store`, `read`) is right: a record is something kept and read back.

**Proposal.** The hub resolves `runs:<job>` to the project's job record folder (`[jobs] dir`), and
`record_dir` becomes an optional override. The kind stays. Touches `app/jobs/runs.py` and the hub's
category list. The write side and one runs store stay "later" (§6 rows 5, 6).

**Size** small. **When** before step 9 (8b): qc-snatcher's report step would otherwise be wired twice.

**Settled in 8b.** `runs` is a category (`providers/runs`, `RunsConfig(dir)`, in
`providers/registry` `CATEGORIES`). When a project settles its jobs (`declare.settle_jobs`), each
job and step gets `runs:<name>`, its record folder, in the process's hub (`register_records`),
unless `resources.yaml` declares it; outside a project it is declared there. `RunsOp` reads the
folder from the hub; `record_dir` is an optional override; a job whose folder is not known fails
`not_found`. `KindClass` has `category` (`RunsOp`: `runs`), so lint B3 reads its resource as
`runs:` and asks no resources file for it. A project with no resources file has no hub, so its
`runs:` reads need `record_dir` (or a hub) until step 9 shows whether that case exists.

### 10.7 `tool` and `auth` are kinds with no block

**What was built.** Both are in the registry with no class, so their status is `planned`
(`core/kinds.py:264-270`, `:325-333`; status at `:69-70`). `operonx know` says "planned"
(`know/__init__.py:83`, `:143`). `auth` holds the 1.x categories `keycloak` and `oauth2`, which the
rename map is built from (`core/registry/config_registry.py:18-20`).

**What it costs.** "28 kinds" is 26 blocks and 2 kinds still to build. Nothing else.

**Proposal.** Leave. The kind holds each resource category's name, and `auth` carries the rename the
hub uses for `keycloak:` and `oauth2:` resources. Removing them would drop that and add them back
later. The pages say "28 kinds, 26 built" where they count.

**Size** —. **When** leave: each gets its block when a project needs one (an MCP server, a
service's token).

### 10.8 Old names kept beside new ones

**What was built.** `operonx.Session` is the kind (`sessions.py:74`, exported at `__init__.py:83`).
`operonx.app.serve.Session` is not a second class: it is one of the transport's old names
(`Session`, `BoundedSession`, `WebSocketSession`, `current_session` …) that still resolve to the
connection names and warn once (`app/serve/protocol.py:36-49`). `RENAMED_CATEGORIES` and
`other_names()` (`core/registry/config_registry.py:18`, `:49`) let the hub and the guards find a
resource under its 1.x category (`core/registry/guards.py:62`, `resource_hub.py:333`, `:527`).
`Operon` is a deprecated subclass of `ExecOp` (`core/engine.py:2061`).

**What it costs.** Two names for each thing in the code the agents read, and a lookup on every
resource key that is renamed.

**Proposal.** The owner is the only user and wants the old names removed. The three projects
still start on them until they move at step 9; `operonx migrate` rewrites each. Once the three
run on the new names, one pull request deletes `_RENAMED` and its `__getattr__`, `Operon` and its
metaclass, and the hub's and the guards' `other_names` lookups. The map stays only in
`cli/migrate.py:318`, which needs it to rewrite. Removing `Operon` changes §9.1 (agreed: "stays
through 2.x"); the owner agreed to it on 2026-12-15.

**Size** small. **When** after step 9; trigger: the three projects' branches pass on the new names.
Before step 11.

**Settled (debt 8, branch `v2-step8c-debts`), before step 9 by the owner's choice: the
projects move once, onto the new names.** Gone: `Operon` (`ExecOp` is the engine; `Operon` /
`@operon` names only the project root); the transport's session names and their
`__getattr__`s; the 1.57 categories (`RENAMED_CATEGORIES`, `current_category`, `other_names`,
the hub's and the guards' lookups, the `keycloak:` / `oauth2:` registrations,
`hub.keycloak()` / `hub.oauth2()`, `_keycloak_provider`, the `*_plugin` modules); the 1.7.1
paths `operonx.core.manifest` / `operonx.core.serve`; the `operonx-run` / `-serve` / `-play`
scripts; langfuse's `parent_strategy`; an embedding `base_url` naming the endpoint (now
refused); the serve layer's tick binding for a scheduled service and `ServeSpec.session`.
The 1.57 category map lives in `cli/migrate.py` only (`RENAMED_CATEGORIES`); `lint/blocks.py`
reads it from there. `core/kinds.py` keeps `category_1x` as data (`operonx blocks --json`).
`operonx migrate` rewrites each rename and lists the rest with file and line.

### 10.9 Smaller defects found while writing the cards (step 8)

Each was checked in the code; all are in 8b. **All settled in 8b**: the `name` parameter is given
as a setting, `g.configure(name=...)(**params)`, in `app/jobs/job.py`, and in the two other places
that built a graph the same way (`app/doors.py`, `ir/extract.py`); `memory` is `built_on=("store",)`;
`DecisionOp` says `decide:`; the 22 `read_text()` and the 8 `write_text()` beside them have
`encoding="utf-8"`; `ServiceOp` refuses `schedule(...)` (§10.2).

- A job's graph with a parameter called `name` fails at build: `g(name=g.__name__, **params)`
  passes `name` twice (`app/jobs/job.py:107`).
- `memory` lists `embed` and `search` as built on (`core/kinds.py:243`), but `MemoryOp` refuses
  `embed:` and `vector:` and recalls by words only
  (`packages/operonx-agents/operonx_agents/memory/op.py:28-29`, `:94-95`). `built_on` says
  `store` until recall by meaning is built.
- `DecisionOp`'s docstring says a `decision:` resource (`providers/ops/decision.py:20`); the
  category is `decide` (`core/kinds.py:145-146`).
- `read_text()` without an encoding, which on Windows reads a UTF-8 file as cp1252: not three calls
  but 22: twenty in `cli/add.py` (`:223`, `:257` …), `core/loggings/events.py:18`,
  `lint/build.py:149`. Each gets `encoding="utf-8"`.

## 11. Stores, after the first two projects moved (step 9a)

**What step 9 showed.** qc-snatcher and mr-finance both run on 2.0, but neither could move its
stores: 10 functions on postgres and 53 on sqlite lost their `@STORE.reads` / `.writes` marks and
still open their own connections. A store that the project opens itself is not a store of the
library, so this is settled in the library before the third project moves. No project-side patch.

### 11.1 What is missing (checked in the code)

- The location is read once. `${VAR}` is filled when the resources file is first parsed, and the
  backend is cached in the hub and again in each `StoreOp` (`core/registry/resource_hub.py:563-614`,
  `providers/ops/store.py:139-147`). mr-finance gives each test its own file.
- A store cannot say what its tables are. A read connection is `query_only` and does not make the
  folder (`providers/stores/sqlite.py:37-49`), so the first read on a new file fails.
- The open handle is kept per `Store`, not per resource (`stores.py:241-265`): two stores on one
  sqlite file, one writing inside the other, open two connections and can lock each other.
- The handle is always synchronous, even for an `async def` operation (`stores.py:270-276`), and a
  sync `StoreOp` runs on the event loop.
- Only sqlite is built. postgres and clickhouse are names that raise "not built"
  (`providers/stores/factory.py:21-25`).

### 11.2 The design

One model for every backend: **the resource says where, the `Store` says what, the library opens.**

1. **Where.** A store's location lives only in the resources file: `store:main: {api_type: sqlite,
   path: ${MF_STATE:data/state.db}}`, `store:corpus: {api_type: postgres, dsn: ${PG_DSN}}`. A
   relative path is read from the resources file's folder. `Store`, `StoreOp` and an open handle
   look the backend up again when `ResourceHub.revision` changes, as `LLMOp` already does
   (`providers/ops/llm.py:691`); the per-op backend cache goes. A test points a store elsewhere by
   registering the resource again. The backend is built at the first handle, not at load, so a
   project whose tests never open the store needs no `PG_DSN`.
2. **What.** `Store(..., schema=<DDL text>)`: the one new name of this section (free on `Store`;
   checked by grep). The text must be safe to run twice (`create table if not exists`, `insert or
   ignore`). At the first handle a backend opens, under a lock and on a write connection, the
   library runs the `schema` of every `Store` declared on that resource, once per backend. A read
   on a new store then returns no rows. A store with no `schema` (qc's corpus, whose tables need DDL
   rights and are made by its own job) is not touched, and a read before the job fails with the
   backend's error. Refused alternatives: `on_startup=` (misses a file per test and the first
   read), a key in the resources file (eight stores share one resource).
3. **Handles.** A backend gives `handle(write)` and `ahandle(write)`; an `async def` operation gets
   the async one. The open handle is kept per *resource*, so stores on one file share one
   transaction. Refused, with a clear error: a write inside a read; a sync operation inside an
   async one or the reverse.
   - sqlite: one connection per outermost operation. A read opens `mode=ro` with `query_only`; a
     write starts `BEGIN IMMEDIATE`, commits on return and rolls back on a raise.
   - postgres: one pool per DSN and loop (the existing `_pg.get_pool`) and a sync pool. A read runs
     in a `READ ONLY` transaction, a write in `conn.transaction()`. The handle is a psycopg
     connection; pgvector needs no adapter.
   - A sync `StoreOp` runs in a worker thread by default, never on the loop.
4. **Failures** map to the nine types of §4: cannot connect is `transport`, a missing table is
   `not_found`, a unique violation is `conflict`, a lock wait past the timeout is `timeout`.
5. **The picture.** Threads stay computed from who calls an operation (`touched_by`,
   `ir/extract.py:665-671`). An operation may be called from any block; it opens its own handle
   when none is open. Lint B2 keeps saying when a transform does it.
6. **Removed.** The `clickhouse` store type (no project stores rows there; it stays a trace sink).
   `@op(reads=, writes=)` and lint C24, which §5 already removes (`core/ops/base.py:428-532`,
   `core/ops/transform/func_op.py:182-198`). The redis store backend is built when the call bot
   moves; `ahandle` yielding a shared client already fits it.

**Lint and migrate.** C21 also flags a database connection opened in the project's source
(`sqlite3.connect`, `psycopg.connect`, a pool). C22 also flags an operation that opens its own
connection. B3 refuses a resource whose `api_type` is not built, and checks `tables=` against what
`schema=` creates. `operonx migrate` rewrites a positional call of an operation into keywords and
lists every function that opens a connection.

### 11.3 Order of work

| # | Part | Proof |
|---|---|---|
| 1 | Handles per resource, sync and async, lookup follows the hub's revision, sync op off the loop | a hub swap reaches an op that already ran; two stores share one transaction; a write inside a read is refused |
| 2 | `schema=` and the first open | the first read on a new file is empty; two threads run the schema once; no schema and no file fails `transport` |
| 3 | postgres backend; clickhouse store type removed | unit tests with a fake pool; a live test, skipped without `PG_DSN` |
| 4 | Lint C21, C22, B3; migrate; `@op(reads=, writes=)` and C24 removed | fixtures per rule; the library's own suite shows no new failure |
| 5 | The store contract and card say all of the above | `operonx know store` |
| 6 | mr-finance: `store:main`, 8 stores with `schema=`, 53 marked operations taking `db`, the project's own `connect` / `ensure_schema` removed | its suite as on `main` (240 passed, the one old failure); readers and writers in `operonx extract` equal a count taken on `main` |
| 7 | qc-snatcher: `store:corpus`, 9 operations (`embedding_sql` only returns text), embedding done outside the write | its suite unchanged (2507 passed); C21 and C22 clean |

**Parts 1 to 5 built** (branch `v2-step9-fixes`, 2026-12-16), each with the proof its row names:
`tests/internal/providers/test_store_op.py` (parts 1, 2: a hub swap reaches an op that already ran,
two stores share one transaction, a write inside a read and a plain operation inside an async one
are refused, a plain node runs off the loop, the first read on a new file is empty, two threads run
the schema once, no schema and no file fails `transport`), `test_store_postgres.py` (part 3, a fake
pool; the live test runs with `PG_DSN`), `tests/internal/lint/test_stores.py`, `test_blocks.py`,
`tests/internal/cli/test_migrate_cli.py` (part 4), and the store card, recipe, guide and contract
(part 5). Where the code decided what this section does not:

- *The async path runs the schema in a thread.* A backend has one `prepare(schemas)`, sync; an async
  operation whose backend is not ready yet looks it up and runs the schemas in a worker thread
  (`asyncio.to_thread`), under the same lock. So one lock serves both paths and the loop never waits
  on DDL; postgres runs a schema on its sync pool even in an async-only project.
- *A store declared after the backend opened* runs its own `schema` at the next outermost handle
  (a counter moves when a `Store` with `schema=` is declared); "once per backend" is per schema text.
- *Pools.* `_pg.get_pool` was per DSN only: it takes `loop=` (the store's async pools, one per DSN
  and loop); pgvector and the doc store still call it without a loop. `_pg.get_sync_pool` is new.
- *The relative path* is read in `ResourceHub._load_config`, for the fields a config class names in
  `_file_fields` (`StoreConfig`: `path`); a resource registered in code keeps the path it is given.
- *sqlite's async handle* is the same `sqlite3` connection, opened (the wait for the write lock
  included) and committed in a worker thread. A write's `BEGIN IMMEDIATE` is sent at open, so an
  `executescript` inside a write commits it (Python's `sqlite3`): tables are `schema=`'s.
- *A plain `def` store node* gets `bound="cpu"` (a worker thread) by default; an explicit `bound=`
  is kept. The sync-in-async refusal holds for sqlite too, so an operation moves to postgres as it is.
- *B3 on an `api_type` that is not built* is an error, not a warning: the hub refuses the resource.
- *migrate* rewrites only the calls it can resolve by name (the operation's own module, `from x
  import op`, `module.op`); a starred or parenthesized argument is left as it is.

Not covered yet, found reading the two branches (for parts 6 and 7): mr-finance's ontology opens the
state file by path (`_ontology.household()`, `state_path()`) through `operonx-ontology`'s own sqlite
source, so it needs the store's resolved path (`hub.get_config("store:main").path`) or a store
resource of its own; `ledger.ready()` seeds and sorts rows once per file, which is a write operation
run at start, not `schema=`; a test that sets `MF_STATE` must register `store:main` again, since
`${MF_STATE}` is read once, when the resource is first parsed. qc-snatcher's `seed_under_lock` holds
an advisory lock on a sync connection while it awaits an async seed on another pool: in 2.0 that is
one `async def` write (the lock, the rows) with the embedding done before it, since a sync handle
cannot carry async calls; its DSN is written three times (`vector:`, `doc:`, `store:`), and the store's
pools are not the vector store's; `connect_timeout` goes in the DSN.

**A gate before part 6.** mr-finance grows old files with `ALTER` steps (`src/ledger/store.py:59-66`,
`src/inbox/store.py:28-43`). Before they are dropped, the columns of the owner's live `data/state.db`
are read (read-only, `PRAGMA table_info`). If the file already has every column, the steps go and
the columns move into `create table`. If not, the steps stay as one explicit write operation that
the project runs once, and are dropped after.

### 11.4 Found on the way, each its own decision

- B2 on transforms that read the clock, a uuid or a file (qc 16, mr-finance 12): the value becomes
  an input, or the read becomes its own block.
- B4 on mr-finance's three action routers (`src/ledger/graph.py:28`, `src/goals/graph.py:19`,
  `src/assistant/graph.py:114`) and B6 on sentiment_agent's switches (build parameters, §9.2).
- B7 on mr-finance's memory store, until the memory composite takes it.
- `packages/operonx-ontology` lacks the 8 commits of `feat/ontology-household-gaps`, so mr-finance
  still takes that package from its git branch. The branch is merged into v2 (one likely conflict,
  `CHANGELOG.md`) before 2.0 is released.

### 11.5 After both projects moved their stores

Both projects' stores now run on this design (mr-finance: 9 stores, 53 operations, its suite as on
`main`; qc-snatcher: 9 operations on postgres, its suite passes, the live database path unproven).
Moving them showed three more points.

1. **One operation, several stores.** mr-finance's ontology reads the tables of six stores in one
   read; an operation belongs to one store, so the picture misses five threads. Settled without a
   new name: marks stack.

   ```python
   @LEDGER.reads
   @INBOX.reads
   @PRICES.reads
   def household(db, use): ...
   ```

   The stores must share one resource and the marks one verb (all `reads` or all `writes`);
   anything else is refused where the function is defined, with the file and line. There is one
   handle and one transaction, as for a single mark. The picture and `touched_by` draw a thread to
   each store. Lint C22 reads the union of the stores' `tables=`. Refused alternative:
   `reads(also=[...])`, a new name for what stacking already says.
2. **Where a store is, without its secret.** qc-snatcher's messages name the host and has to read
   the DSN from the config to do it. A backend gives its location as text with no password
   (sqlite: the file's path; postgres: `host:port/database`), and `Store` hands it out. The name is
   chosen by grep: the one the hub or another resource already uses for this, else `where`.
3. **A host that refuses.** A postgres host that cannot be reached is reported only when the pool's
   whole `timeout` has passed; a direct connect failed at once. The first connection of a pool is
   made directly, so a refusal or an unknown host fails as `transport` at once, and only a silent
   host waits for the timeout.

**Built.**

- Point 1, as written. A second mark on an operation adds its store (`stores.py`, `Store._also`);
  the operation keeps one `_Operation` record (function, stores top mark first, verb, idempotent).
  Refused at the definition, with `file:line`: another resource, another verb, another
  `idempotent=`, the same store twice. Two things the point did not say: the IR's `operation` gives
  `stores` (a list) for the former `store`, and `StoreOp.stores` replaces `StoreOp.store`; and C22
  had no table check to widen, so the check is new: a table an operation's SQL names outside the
  union of its stores' `tables=` (a warning; a store with no literal `tables=` is not judged). B3
  counts an operation under each of its stores (its "has N operations", a second open query read)
  and warns once per function of SQL text it runs. `operonx migrate`, `operonx know store` and the
  IR's store list needed nothing: they read per function, and the store list names the node under
  each store. No count in the library totals operations across stores.
- Point 2, named `where`. The grep found no name for this: the hub's `endpoint_of` gives a
  `(host, port)` to probe, with no database and nothing for a file; the run stores' `describe()` is
  a phrase with the backend's kind ("Postgres corpus at host:port"). qc-snatcher already says
  `store_where` and `where` for it. A backend gives `where` (sqlite `SqliteStore.where`, postgres
  `PostgresStore.where`, by `psycopg.conninfo.conninfo_to_dict`: several hosts by commas, IPv6 in
  brackets, a DSN that does not parse refused without being shown), and `Store.where` hands it out
  from the hub's backend, without `_look_up`: nothing connects and no `schema=` runs.
- Point 3, as written, in the store's backend only (`PostgresStore`): when its pool is still shut,
  one connection is made directly (`psycopg.connect`, or `AsyncConnection.connect` for the async
  pool, `connect_timeout` the resource's `timeout` in whole seconds, 2 at least as libpq has it),
  closed, and then the pool opens. A refusal leaves the pool shut, so the next operation tries
  directly again. pgvector and the doc store share `_pg`'s pools and are not changed: a pool one of
  them opened first is not tried. Tested on fakes only.

**Open, the owner's choice (qc-snatcher).** The seed no longer holds a transaction while the model
embeds. The price: on a cold deploy every pod that finds the corpus stale embeds it, and only the
first one to take the lock writes. Results are the same; the embedding is paid once per pod. The
other way is a claim row with an expiry (one more table, made by `create_schema`), so one pod
embeds and the others wait. Proposal: keep it as it is until a cold deploy is measured.

## 12. The call bot moves (step 9b)

Surveyed read-only on `origin/staging` (1ff0375, operonx 1.56.0). The bot is one `Application`
with three services (`call` websocket, `call_summary` http, `admin` asgi) and two jobs (`qc`,
`backfill_call_logs`). It is the hot project: nothing in this section adds work per audio packet.

### 12.1 What it needs from the library

1. **A redis store backend.** The call log is a `store`, not a `cache`: the telco reads it later,
   it has two indexes, and it must not be dropped. `store:calls: {api_type: redis, dsn:
   redis://h:p,h:p, cluster: true}`. `dsn` and `timeout` are the fields postgres already has;
   `cluster` is the one new field (a cluster with one seed node is valid, so it cannot be read from
   the DSN). `ahandle` gives a `redis.asyncio` client kept per DSN and loop, as the postgres pools
   are; `handle` a sync client per process. There is no `schema=` (refused) and no transaction: the
   contract says a redis write is several commands, and is retried only when `idempotent=True`.
   `where` gives hosts and database, never the password. Failures: cannot connect and cluster down
   are `transport`, a command past its time is `timeout`, a refused login is `denied`. Lint C21
   flags a redis client made in the project. The retention time and the key layout stay in the
   operation, which is where a store's commands live.
2. **The file fallback is the project's graph, not a library feature.** A failed write takes its
   typed error edge to a `blob` put on `blob:call_logs` (the layout of today:
   `{agent}/{day}/call_{id}.jsonl`); the summary reads redis, then the blob for the ids it missed;
   the backfill job's items are a blob list. If a block after `END` cannot carry an error edge, that
   is a library defect and is fixed there.
3. **`http:` is the library's category.** The project registers its own `http` config class, and
   the registry refuses two classes for one category. STT moves to `speech:stt` (`api_type: kserve`,
   built); TTS to `http:tts` on the library's config. Both configs get `verify_ssl`, the one field
   the project has and the library lacks.
4. **`record_call` runs for every TTS frame** and nearly always returns at once. As a store node it
   would take a handle each time, so the test that says "nothing to record" stays a plain branch
   before the store node.
5. **`agent:` stays.** *(Owner, 2026-12-16.)* The telco passes `agent_type`, and the project builds
   the key `agent:<agent_type>` from it in the bot and in the console; a rename risks one missed
   place for no gain. The library registers no config class for `agent`, and a bot's definition is
   what the `agent` kind's category means, so the project keeps its class there. §9.11's `script:`
   is dropped.

### 12.2 How the library reaches the server

A `git bundle` of `0f905838..v2-step9-fixes`, copied in checked pieces, fetched into a new clone
`/home/thanglq/operonx-v2` (the existing `/home/thanglq/Operon` is left alone). Nothing is
published. The project's worktree installs it editable over the locked 1.56 and runs with
`uv run --no-sync`; `pyproject.toml` and `uv.lock` change only at release, because the image is
built from PyPI.

### 12.3 Order of work

| # | Where | Part | Proof |
|---|---|---|---|
| L1 | library | redis store backend, failure types, C21, card and contract | unit tests on a fake client; a live test skipped without `REDIS_DSN` |
| L2 | library | `verify_ssl` on the speech and http configs | unit tests |
| P0 | server | a worktree on a new branch from `origin/staging`; the suite's count and time on 1.56; `operonx migrate` and `lint` as reports | the numbers |
| P1 | server | the automatic rewrites; one root `@operon`; `current_session` to the connection name | the suite as P0 but the store tests; `serve --list` and `run --list` unchanged |
| P2 | server | `store:calls` and `blob:call_logs`; the three `CallStore` classes go | the summary's JSON identical; the fallback test goes through the error edge |
| P3 | server | `speech:stt`, `http:tts` | the STT and TTS tests |
| P5 | server | lint against the 1.56 baseline; parity on the four bots | 0 differences |
| M | server | load: 1.56 against 2.0 with `bench/ccu_real.py` on a local port, then the scheduler half of §10.1 | reply p50/p95, VAD lag, loop lag |

**Built.**

- L1, the redis backend (`providers/stores/redis.py`). The field is `cluster: bool`: free on
  `StoreConfig`, and the redis `cache:`, `queue:` and `doc:` types have no field for it (the first
  two only name `redis` as an `api_type`; `doc:` has `dsn`, as here). Unit tests on a fake client
  and on redis-py's clients built but never connected; the live test skips without `REDIS_DSN`.
  Where it differs from point 1:
  - No direct first connect, as postgres has: redis-py's own retries are turned off (`Retry(NoBackoff(),
    0)`; by default it retries a refused connect three times, with backoff), so a refused host fails
    at the first command, and a command is retried only by operonx's policy, which is what "retried
    only when `idempotent=True`" needs anyway.
  - The DSN is read by the library (redis-py's `from_url` reads one host): `redis[s]://`, several
    hosts by commas, `/db`, or the bot's bare `h:p,h:p`; a query is refused, and a cluster with a
    database other than 0, and several hosts without `cluster: true`.
  - `schema=` is refused when the backend first opens (`prepare`), not at the `Store`: the
    declaration does not know its backend. A read is not kept from writing (redis has no such mode).
    Replies are text (`decode_responses`), as the bot's are.
  - A loop's clients are closed by an async generator held open for the loop's life, which
    `loop.shutdown_asyncgens()` closes (`asyncio.run`, uvicorn, pytest-asyncio do);
    `close_clients()` does it by hand. The handle costs a loop lookup and a dict lookup.

  What the bot's `_store.py` does that the backend does not carry: the `asyncio.wait_for(...,
  timeout * 3)` around a pipeline (the backend's `timeout` is per connect and per reply; a deadline
  for the whole operation is the node's `timeout=`); choosing file or redis from the config
  (`backend: auto`), which becomes the graph's error edge (§12.1 point 2); the TTL from the config
  (`ttl_days`), which becomes the operation's own constant or parameter. `mget_nonatomic`, `ping`,
  `SET NX`, the cluster pipeline and `SMEMBERS` are the client's, on the handle.
- L2, as written. The name is `verify_ssl`, the field `auth:` (oauth2) already has; on `http:`
  and `speech:` it defaults to `true` (httpx's own, so nothing changes unless it is set), where
  `auth:`'s defaults to `false`. It reaches each `httpx.AsyncClient` the two backends make (the
  `kserve` and `openai` speech backends share one).

Everything on the server runs under `nice -n 19`, in the worktree, on a branch that is never pushed
to `staging`. Unit tests use a fake redis; the cluster and the shared speech hosts (staging and
production share them) are touched only as §12.4 allows.

### 12.4 The owner's answers (2026-12-16)

1. `agent:` stays (§12.1 point 5).
2. Tests may write to the redis cluster: under a test prefix, with a short TTL, and they remove
   what they wrote.
3. A bench may load the shared STT, TTS and LLM hosts: in steps (20, 40, then 100 calls at once, the owner's mark), off-peak, and
   stopped at the first sign of trouble on those hosts.
4. A release candidate on PyPI is agreed in principle; its exact version is confirmed with the
   owner when it is cut, since a published version cannot be taken back.

### 12.5 The first load comparison (2026-12-16, night)

`bench/ccu_real.py`, end to end (real STT, LLM and TTS), 4 workers, `--duration 120`, on the shared
server under `nice -n 19`, server on 10 pinned cores, one run per cell.

| calls | version | placed | errors | no reply | reply p50 / p95 / max (ms) | loop lag p95 / max (ms) | worker CPU |
|---|---|---|---|---|---|---|---|
| 20 | 1.56 | 100 | 0 | 0 | 824 / 913 / 1193 | | |
| 20 | 2.0 (P1) | 100 | 0 | 0 | 806 / 859 / 927 | | |
| 40 | 1.56 | 198 | 0 | 0 | 823 / 902 / 1121 | | |
| 40 | 2.0 (P1) | 198 | 0 | 0 | 827 / 920 / 1188 | | |
| 100 | 1.56 | 436 | 0 | 0 | 927 / 1250 / 1593 | 13 / 365 | 82% |
| 100 | 2.0 (P1, 70d8040) | 435 | 0 | 0 | 933 / 1308 / 1850 | 14 / 354 | 82% |
| 100 | 2.0 (P3, 75b5ae5) | 436 | 0 | 0 | 939 / 1333 / 1888 | 13 / 340 | 82% |

**Second and third passes (2026-12-17, 01:30 to 03:00), 100 calls, reply p95 in ms.**

| version | pass 1 | pass 2 | repeat | pass 3 | mean |
|---|---|---|---|---|---|
| 1.56 | 1250 | 1298 | 1324 | 1306 | about 1295 |
| 2.0 (P1) | 1308 | 1291 | 1328 | 1272 | about 1300 |
| 2.0 (P3) | 1333 | 1377 | 1290 | 1326 | about 1330 |

One version's own p95 moves 55 to 90 ms between runs, as much as the gap of the first pass: 2.0 is
not slower than 1.56 at 100 calls. Every run placed 428 to 440 calls, all greeted, no error, no
missed reply; worker CPU 80 to 82%. The later passes are not valid by the bench's own rule (the
client sent 76 to 181 ms late): the client is one Python process at about 86% of a core under
`nice -n 19`, and more cores do not help. A valid number needs the client at normal priority or
split in two, which is the owner's choice. The October reference (100 calls, 482 placed) was
0.92 / 1.18 / 1.44 s.

**The library's suite on Linux** (the server, c0b82951): 4588 passed, 1 failed
(`tests/internal/ir/test_example_ir.py::test_the_examples_print_the_saved_ir`). The 49 failures on
the Windows machine are all Windows-only.

## 13. The projects' flows on the 2.0 components (step 9c)

Step 9 made the three projects run on 2.0 and moved their I/O edges (stores, speech, http). Inside
the graphs they are still 1.x: almost every node is a generic transform, and the work a flow does
is hidden in them. This section is the target architecture, from three read-only surveys of the IR.

### 13.1 The rule for a block (the owner's: "do not split ops arbitrarily")

1. A block exists because it is one distinct thing among the kinds: a decision, a check, a call to
   an outside system, a store operation, a pure computation.
2. An op is split only where it mixes kinds, or where a part needs its own error edge, retry or
   timeout. A split that only adds a node is refused (`gate_digit_count`, `TTSOp`, the call bot's
   per-packet pair stay whole).
3. Plumbing is merged into its neighbour or dropped: pass-through, format-only, flag-then-branch,
   exit and failure-value ops.
4. A library block replaces custom code that does the same thing.
5. Every node ends with a specific kind. Lint B2, B4, B6, B7 are where to look, not the goal.
6. Nothing outside changes: routes, shapes, `agent_type`, keys, files, prompts, model calls.

One target shape per repeated pattern, the same in all three projects:

| Today | Target |
|---|---|
| a branch to a constant exit; a flag transform then a branch | a `@check` whose `Verdict` carries the result |
| an llm with parse / retry / failed-value glue | one input builder, the llm, one post-processor; the failure by `on_error` to the block that uses the result |
| a switch read from config at run time | a build parameter; a resource choice typed `Literal[...]` |
| a transform that reads or writes a store, a file, a record | the store / blob / runs block, then a pure transform |
| a transform that reads the clock, a uuid, a random number | `now` and `seed` given by the run (13.2 A) |
| one graph routing on `action` | one graph per route; a branch stays only where the data chooses |
| a Python `if` in a graph body | a build parameter |

### 13.2 What the library gains first (wave L, before any project)

Each is a gap all the surveys or one of them proved in the code; each gets tests in the library.

- **A. `now` and `seed` from the run.** The contract promises them and nothing is built. A block
  parameter named `now` or `seed` is filled by the run, once per run, and recorded in the trace, so
  a replay gives the same values. A block that needs the live clock (VAD lag, an interrupt) is not
  a transform: it is the session, speech or reply block it already belongs to.
- **B. Build parameters reach an entry.** `ServiceOp` / `JobOp` pass build parameters to their
  graph; lint C10 accepts an `if` on a build parameter, as B6 already does.
- **C. A check and a normal result in one graph.** A graph that holds ending checks may also give
  `result` from its normal path; when a check ended the graph its result wins; only `decided` stays
  reserved (`core/ops/transform/check.py:227-234`).
- **D. A store node's outputs and a handled failure's status.** A store operation that returns a
  dict gives named outputs, as a transform does (today one `value`,
  `providers/ops/store.py:128-144`). A run that ends in a handler answers that failure's HTTP
  status (`app/serve/runner.py:517`), so a `BadRequest` raised in an operation is still a 400.
- **E. Lists.** `blob` list takes a `delimiter` and returns `refs` and `prefixes` without reading
  file heads. `runs:<job>` gains `put`, `get`, `list` under the run's folder.
- **F. Wiring.** A reference inside a list or dict literal is wired; `embed` takes one `text` and
  gives one `embedding`.
- **G. Small ones.** kserve: a badly shaped embedding gives `None` and a warning, the transcript is
  kept. `@trigger(verb="schedule")`. Lint B10 stops flagging every per-segment node behind a
  transient reply. `@operon(uses=[...])` for middleware and an `asgi` app. Lint B2 accepts a read
  of a resource category declared static (`agent:` definitions), and sees file reads in helpers.
- **Verified, not built, by tests added in this wave:** one op as both the normal successor and the
  `on_error` handler of a block; one handler on several blocks; several nodes wired to `END`; a
  block after `END` finishing before the run ends; a map node stubbed in a replay.

**Built (wave L, branch `v2-step9-fixes`, 2026-12-17).** Each item its own commit and tests;
where the code decided what the item did not say:

- *A, built.* `operonx/core/run_values.py`; `tests/internal/core/test_run_values.py`. `now` is an
  aware `datetime` in UTC, `seed` an `int` in `[0, 2**32)`. Only a pure block gets them
  (`@transform`, `@check`, `@op`; not a door, not a store or session operation, which may read
  the clock themselves: mr-finance's `items(db, ..., now: float)` is a store read and is left
  alone), and only when the parameter is not wired where the block is used, so a caller's value
  wins (qc-snatcher's `seed_store(seed=seed)`, a bool, is wired and keeps its meaning). Left to
  the run with another annotation (`now: float`, `seed: bool`) it is refused where the block is
  used, naming the fix. The binding is made when the graph is built (the input is bound as a
  session's is, `ScratchRef`); `ExecOp` lists what its graph asks once, at build; a run whose
  graph asks for nothing pays one empty-tuple test at its start, and the dispatch path is
  unchanged. The values are made at the run's start, kept in its scratch (`$now`, `$seed`), on
  the trace (`metadata["now"]` ISO text, `metadata["seed"]`) and in the journal header (a new
  `given` column, added to an older file when it is opened), so resume and fork give the same; a
  run started inside a run takes its parent's. A replay gives them back with the existing
  `scratch=` (`{"$now": ..., "$seed": ...}`): no new option. Lint B2's clock and randomness
  findings say to take `now` / `seed`; a clock read (or draw) in a block that takes `now` (or
  `seed`) is its fallback outside a run and is not flagged.

- *B, built.* `tests/internal/app/test_entry_build_params.py`, C10's tests. As §2.2 has it, no new
  option: a service binds build parameters with `variants=` (one variant is one set; tested with
  `input=`), a job takes `graph=ExecOp(g, params={...})`. What was missing is that such an
  `ExecOp` dropped the project's settings: it now takes the project's trace consumers, op retry
  and journal for each it was not given (`ExecOp._take_project_settings`, a graph with a door
  takes no journal). Lint C10 passes an `if` (or `x if c else y`) whose test reads only the
  graph's own parameters and calls nothing; a runtime input there is a `Ref`, which already
  refuses a truth value at build.

- *C, built.* `check.py`, `GraphOp.run`, `ExecOp.run`; `tests/internal/core/ops/test_check.py`, and
  the card_number and hangup pairs in `test_v2_rewrites.py` (the same `result` and the same model
  calls on 3 and 13 inputs that take every path; card_number is 5 nodes and its exit). Only
  `decided` is refused as the graph's own output. The exit node that ended the graph marks itself
  (`__ended__`, its own cell); when the graph says `decided`, its `result` is read again from the
  ending check's `__result__`, so a block running beside the check that wrote `result` after it does
  not win. Cost: none on dispatch; one loop over the graph's exit nodes when a check ended it, in a
  graph that holds an ending check only.

- *D, built.* `providers/ops/store.py`, `app/serve/runner.py`; `test_store_op.py`,
  `test_doorless.py`. Named outputs follow the transform's stricter rule (`static_output_keys`):
  only when every `return` of the operation's own body is a dict literal with constant keys; any
  other gives `value` as before (in the three projects only qc-snatcher's `apply_schema` and
  `prune_orphans` qualify, and both are called directly, not as nodes). A refusal (an exception
  with a 4xx `http_status`) an `on_error` handler took is still said to the caller: a one-shot
  reply is withheld and the runner answers the refusal's status with the body an unhandled one
  gets, unless the graph's answer sets its own `$status` or a door already replied (the reply is
  not taken back). The rule is "a refusal the project raised is said", not "the handler is the
  last node": an outside system's status is never `http_status` (clients use `status_code`), so a
  handled outside 404 is not passed on. The §11.2 store mapping only reads an exception's type; a
  project's own exception passes through unchanged (its class, `http_status`, message), with
  failure type `internal`. Cost: none on dispatch; one pass over the run's error records at its end,
  on the served path only.

- *E, built.* `providers/blob/local.py`, `providers/ops/blob.py`, `app/jobs/runs.py`,
  `app/jobs/runner.py`; `test_blob_op.py`, `test_runs_op.py`. `list` takes `delimiter` and gives
  `refs` and `prefixes`, as S3's list does; `"/"` reads one folder with `os.scandir` and nothing
  below it. No list opens a file: a ref's `type` is by its key's name (`None` without an
  extension), and `get` still answers the bytes. The local backend's own `list(prefix)` keeps its
  shape (the call bot calls it directly); `listing(prefix, delimiter)` is the new call. `RunsOp`
  takes `verb=` (`read`, as before; `put`, `get`, `list` the run's files, kind `blob`, in
  `<record>/<job>/<run>/files/`, beside `run.json`). In an item (or `reduce`) of that job they
  use the job run it runs in (a context variable the job runner sets, `runner.RUN`); outside one
  `get` and `list` read the job's last run unless given `run_id=`, and a `put` with no run fails
  with `not_found`. A class whose ports differ by verb answers `static_ports()` with `None`, so
  `RunsOp` is drawn verb by verb; a kind that gives a class one verb shows that verb's ports, and
  a card shows a class whose verbs are another's plus the same inputs as `BlobOp's put, get, list
  + in record_dir, run_id`. Cost: none outside a job; one context variable set per job run.

- *F, built.* `core/ops/_params.py` (`pack`, `Packed`), `BaseOp.get_inputs`,
  `providers/ops/embedding.py`; `test_nested_refs.py` (was `test_nested_ref_rejection.py`),
  `test_embedding_op.py`. The refusal is gone: each reference in a list, tuple or dict literal
  becomes an input of its own, named by its place (`v[0]`, `v['k']`), so it is wired, ordered,
  scope-checked and drawn as any input; the op is handed the literal rebuilt with the values in
  place, never the parts. A graph given one keeps the literal filled in its own cell, so its
  blocks read it (and `PARENT["v"][1]`) as any input. Two references combined into one value are
  still refused, inside a literal too. `EmbeddingOp` takes `texts` or one `text` (both given is
  refused at build); `text` gives `embedding` and `embeddings` (a list of that one). `texts` is
  no longer marked required in the ports. Cost: none for an input without such a literal (the
  literal is a `SCRATCH` marker with no key, so it rides the existing marker test); the parts
  are skipped once per schema when the input cache is built.

- *G, built,* in five commits. kserve (`providers/speech/backends.py`): an embedding its shape
  does not hold (or no shape) is `None` with a warning, the transcript kept. `verb=` on a door
  (`@trigger(verb="schedule")`, also `@op(door=..., verb=...)`; refused on a transform): one of its
  kind's verbs, kept on the block (`FuncOp.verb`, set only when given) and in the IR node; it
  runs as any door. `verb=` was already the option name of every block with verbs, so no name is
  added. B10: a hot block of kind `reply` closes no hot edge (it is hot inside; what reaches it
  comes per turn), so the per-segment nodes before the call bot's `play` are not flagged; a node
  between two hot non-reply blocks still is. `@operon(uses=[...])`: a project option beside
  `middleware=`, root only, addresses looked up as a service's; the IR gains `system.uses` (a key
  added, `IR_VERSION` stays 2). B2: a config class declares its category static with
  `_static: ClassVar[bool] = True` beside `_category` (read from source, a module constant such as
  the call bot's `CATEGORY` followed); a hub read whose key names that category (`"agent:x"`,
  `f"agent:{n}"`, `f"{CATEGORY}:{n}"`) is not I/O. Helpers are followed when behind
  `@lru_cache`/`@cache` and when called as `module.helper()` on one of the project's own modules.
  Costs: none on dispatch (a door's verb is set at build; B2 and B10 are lint).

- *V, checked* (`tests/internal/core/test_v2_unknowns.py`, B6 in `test_blocks.py`). Two were
  wrong and are fixed: (1) an op both after a block and its `on_error` handler: the second edge
  of the pair was dropped with nothing said (the handler never ran on a failure, or never on a
  success); now refused at build, naming the form that works (`a.on_error(h)`, then
  `[a, h] >> next`). (2) One handler on several blocks waited for all of them to fail; the error
  edges into a handler are now one arrival, so it runs once, for the first to fail (the others'
  failures stay in `$errors`). Cost: none on dispatch; one dict test per failure routed. As they
  were: several nodes to `END` merge into the reply, a key two give becoming the list of both; a
  block after `END` finishes before `invoke` returns, its failure in `$errors` (type
  `internal`), the reply untouched; `map_(on_item_failed="fail")` fails the map naming the first
  failed item, with no `results`; a replay stubs a map by the ops inside it (its walk of `_ops`
  reaches them), a core set on the map node itself is not consulted, as on any graph; a build
  parameter three graph levels down reaches the bottom and sets its shape, B6 and C10 quiet.

Later waves, each its own plan: a `decide` ONNX backend (qc prefilter, the bot's denoise); the
`memory` composite taking mr-finance's memory store; `auth` and `http` over a list with a fallback
(Binance, the price feeds); a stream input port for the bot's audio (bench first).

### 13.3 qc-snatcher (229 nodes in the product tree: 118 transforms, 0 checks)

Main flows: `score_call`, `score_cases`, `sentiment_agent` with l1 to l4, `retrieve_corpus`, the six
small cases, ingest, preflight, reports. Left alone: the 33 workbench graphs (a dev tool, one route
per graph already) and `create_schema`.

| Flow | Nodes | Target |
|---|---|---|
| card_number | 8 → 6 | `card_read_suspected`:check → format → verify:llm → gated → mapping |
| phone_source | 9 → 5 | `phone_source_in_scope`:check → format → verify:llm → mapping |
| sentiment_customer | 6 → 5 | fmt → `customer_speaks`:check → verify:llm → mapping |
| disclosure | 15 → 11 | three llm steps, each behind its check (`not_owner_phone`, `was_disclosed`, `identity_unverified`) |
| hangup | 24 → 17 | flags → `hangup_in_scope`:check → silent or intentional, each llm behind its check |
| raba | 56 → 47 | `raba_in_scope`:check → first or third party; three detectors → decision → `raba_violated`:check → response |
| sentiment_agent root | 5 plumbing → 2 | l1 → branch join → l2 → branch join → l3, l4; no `is_decided` / `pick_decided` |
| l1 | 21 → 14 | checks in order: in scope, agent speaks, prefilter kept, not bot, not a kid |
| l2 | 23 → 28 | the searches hidden in `turn_neighbours_fn` become `map_` over a pair of `corpus_side` graphs |
| l3 | 29 → 24 | route check, then the ASR path or retrieval → decider (llm, or jev by build parameter) |
| l4 | 31 → 26 | `soften_failed` and `jev_failed` go: the handler takes the failure itself |
| retrieve_corpus | 17 → 13 | embed (one text) → two `corpus_side` → `pools_found`:check |
| score_call | 3 → 3 (+1) | `call` made pure (the item carries the parsed file); traces by a blob put after `END` |

All exits use one plain function `exit_result(...)` (the body of `exit_fn`), so every exit dict is
byte-identical. The six sentiment_agent switches, the enabled cases and `include_traces` are build
parameters read once from `models.yaml`. Expected: 187 nodes (transform 62, llm 37, check 29,
graph 29, branch 12, search 6, fetch 6, embed 3, decide 2, map 1); B6 17 → 0.

Order, one commit per step, the 90-call snapshot the proof of each: (0) the snapshot also hashes
each model node's rendered prompt; (1) build parameters; (2) the six cases, one commit each;
(3) sentiment_agent root and layers; (4) retrieval and the second-look map; (5) score_call. Model
node names stay, because the replay is keyed by them. Reports (E), prefilter (ONNX `decide`),
ingest and preflight are a second wave.

### 13.4 mr-finance (71 nodes: 47 transforms, 12 branches, 0 store nodes)

Every store thread today comes from a call hidden in a transform; `value.load()` is four
transactions per view. Target: one read per view, then a pure transform; one write per change,
carrying its own guards; one graph per route.

- **Ledger** (today one six-arm branch): `show_book_flow` (`ledger_rows`:read → `book`),
  `show_proof_flow` (`proofs_of`:read → blob get → `proof`), `remove_flow`, `setup_flow`,
  `check_flow` (`review`:read), `apply_flow` (`apply_changes`:write, which reviews on the write
  handle, so check and write are one transaction).
  *Corrected after the work:* the inbox is **not** one transaction. As on `main` it keeps the
  message first and reads it after, two steps; and a photo is kept only for a change that was
  accepted. An agent had changed both; they were put back, with tests.
- **Views**: `book_rows`:read [LEDGER, PRICES] → its transform, for overview, holdings, returns,
  lots; `flow_rows`; `allocation_rows` [+TARGETS]; `goal_rows` [+GOALS]; `put_targets`, `save`,
  `drop` as writes.
- **Ong, `answer_flow`** (9 → 13): `ong_context`:read [LEDGER, PRICES, MEMORY] → `ask` (renders
  the prompt only) → `model`:llm → `look_up`:read → branch `again`:llm → `settle_answer`:read →
  branch on a picture → blob puts → `keep_answer`:write [EXCHANGES, MEMORY]. `model`, `again` and
  `settle_answer` fail to `keep_failure`:write, then a check that raises the 400. Both
  `unanswered` and `told_again` go. `answer_stream_flow` has the same blocks, 8 replies → 6.
- **Inbox, import, memory, turns, feedback, words, set price**: one read or one write each, a blob
  block where a file is kept.
- **Left alone this pass**: `sync_binance_flow` and the price fetches (they need `auth` and `http`
  over a list); the memory store stays a `Store` until the `memory` composite can take it.
- Sign-in and the `Gate` middleware stay outside graphs and declare `uses=` (G).

Expected after: about 34 graphs and 82 nodes (store 39, transform 18, blob 7, branch 6, reply 6,
llm 4, map 1, check 1); B4 6 → 0; B2 11 → 3. More nodes than today, because 39 store calls that
were invisible are now blocks. Order: views; ledger; the small routes; Ong last. Proof of each: the
suite (240 passed, the one old failure), and no store loses a reader or writer in `operonx extract`.

### 13.5 The call bot (50 nodes in the call pipeline: 29 transforms)

**First, a defect of the move.** On 2.0 an llm reply that cannot be parsed raises after its retry;
`llm_classify` has no handler, so the turn stops and the caller hears nothing. On 1.56 it fell to
"fallback". `llm_classify.on_error(intent)`, with `merge_intent` taking `failed`. Fixed before
anything else, with a test.

**The audio path does not change.** Per packet there are two blocks today (`audio_in`, a transient
trigger, and `detect_speech`) and two in the target, same code and flags; `detect_speech` is only
declared as speech / vad. What shrinks is the work per speech segment and per turn:

| Rate | Today | Target |
|---|---|---|
| per packet (50/s) | 2 | 2 |
| per speech segment | about 12 | 5: `stt`, `noise_filter`, `claim_turn`, `needs_turn` + join |
| per turn | `agent_turn` (10), `commit_turn`, `choose_reply`, `final`, `synthesize` | `agent_turn` (7), `start_turn`, `final`, `synthesize` |
| per TTS frame | 3 | 2: `play` (with `terminal_events` merged in), `has_record` |

- `CALL = Session("call", fields=...)` replaces the per-call `SCRATCH` keys; `claim_turn`,
  `start_turn` and `final` are its operations. `claim_turn` merges `pick_transcript`,
  `decide_interrupt` and the fan-in of `merge_frames`.
- `stt` is the library's `SpeechOp` on `speech:stt`; `STTOp`, the `transcribe` subgraph,
  `prepare_stt_input` and `heard` go. The project scales PCM by 32767 and the library by 32768:
  float samples are passed, so the request stays the same.
- `TTSOp` stays one project block: splitting it per sentence would lose the interrupt check
  between sentences. `DenoiseClassifier` stays until the ONNX `decide` backend exists.
- `heartbeat` is a `@reply` that keeps its 3 s timer inside, and `bot_prompts` a
  `@trigger(verb="schedule")` with its timer inside: a dispatch per tick buys nothing here.
- Call log: `keep_call`:store write `.on_error(to_file)`:blob put, `to_file >> END`; the Python
  `if` on redis becomes the build parameter `redis`. Summary: `stored` fails to its own handler, merged with the normal path before `reply` (one op
  may not be both a block's successor and its handler), the file
  lookup a blob list (E). qc: one branch, `case_kind` goes. Backfill: `JobOp(preflight=[...])`.
- `CALL_LOG_TTL_DAYS` is read again, once, where the operations are defined, with a test on the
  write's `EX`.

Expected: call pipeline 50 → 34 nodes, transforms 29 → 8; C10 4 → 0; B2 22 → about 11 (0 with the
static-category rule of G). Order: the llm handler; the `CALL` session; the kinds and `stt`;
`claim_turn`, the joins and `start_turn`; `play`; the turn graph; the call log, summary and
backfill. Proof of each: the 407 tests, the offline parity replay on the four bots
(`tests/oracles/test_parity.py`), the egress and VAD oracles; and the 100-call end-to-end bench
before and after every step that touches the call pipeline.

### 13.6 What came out (2026-12-17)

All of it is local: nothing is pushed, released or merged.

| Project | Suite before -> after (my runs) | Nodes | Generic transforms | Lint |
|---|---|---|---|---|
| qc-snatcher | 2507 -> 2521 passed, 4 skipped, 3 xfailed | 232 -> 191 | 120 -> 66; check 0 -> 28; branch 35 -> 12 | B6 17 -> 0, C11 6 -> 0, B2 16 -> 14 |
| mr-finance | 239 passed, 2 failed -> 247 passed, 1 old failure (`test_tidy_page`) | 16 graphs / 71 -> 34 graphs / 87 | 47 -> 18; store 0 -> 41; blob 0 -> 11; map 0 -> 7; branch 12 -> 5 | B4 6 -> 0, B2 11 -> 3 |
| call bot (call pipeline) | 396 passed, 2 skipped -> 412 passed, 1 skipped | 50 -> 37 | 29 -> 10; per packet 2 -> 2; per segment about 12 -> 5; per TTS frame 3 -> 2 | C10 4 -> 0, B2 23 -> 7 |

mr-finance has more nodes than before because 41 store calls that were hidden in transforms are
now blocks. Its real data file was never opened; its size and time are the same after every run.

**Library**, at `a4e4bf72`: 4606 passed and 51 failed on Windows, which is the 49 failures that
only Windows has and two timing tests that pass alone. On Linux at `5aee95ec`: 4631 passed, 1
failed (`test_the_examples_print_the_saved_ir`), fixed after in `e26c3465`; the whole Linux suite
was not run again after that.

**Found and fixed on the way.** `MF_DATA` and `MF_STATE` put the data where `main` did, in all
four combinations; `MF_FILES` is removed. For that the library's `${VAR:default}` now reads a
default that holds references of its own; a value from the environment is never expanded again.

**The call bot under load, new head against 1.56 and against 2.0 before this section** (100
calls end to end, 4 workers, two runs each, alternating order):

| Version | Calls | Reply p50 / p95 / max, ms | Errors, no reply | Client late, ms |
|---|---|---|---|---|
| new head (942eda1, library 9f206751) | 437, 438 | 944 / 1249 / 1811 and 939 / 1339 / 1687 | 0, 0 | 115, 69 |
| 1.56 | 435, 435 | 971 / 1305 / 1728 and 980 / 1295 / 1576 | 0, 0 | 99, 123 |
| 2.0 before (75b5ae5, library c0b82951) | 432, 437 | 968 / 1326 / 1697 and 968 / 1299 / 1654 | 0, 0 | 35, 173 |

By the rule of 12.5 only one of these six runs is valid (client late under 50 ms), so this shows
no difference between the three; it does not prove a gain. The 20-call run of the new head is
valid: 826 / 887 / 1136 ms. Worker CPU is 80 to 82 % in every version. The new head's traces are
about 7 % bigger on disk (500 MB against 467 and 474 MB per run).

**Open, not accepted yet.**

- Call bot: a failed STT is now a recorded error, so that call's trace has status error; a trace
  holds one more `.npy` per utterance (the 7 % above); `play` waits the 500 ms tail before the
  next frame; a dry run of the backfill fails its preflight in file-only mode.
- The staging redis was not checked for the three test records of 12.3; the agent that wrote
  them reports deleting them.
- mr-finance: `apply_flow` reviews twice; a disk failure while writing Ong's picture gives 500.
- qc-snatcher: the stage file is still written by `finalize_row`; the live postgres path was
  not run.
- Second wave, not started: qc-snatcher l4, ingest, preflight, reports on `runs:`; mr-finance
  memory composite, `auth` and `http` for Binance and prices; call bot `DenoiseClassifier` on
  an ONNX `decide`, the stream input port.

## 14. The second wave (step 9d): what is left of 13, item by item

Read-only survey, 2026-12-17. Library at `v2-step9-fixes` (7afacf6a); qc-snatcher `operonx-v2`
(b433413); mr-finance `operonx-v2` (500014f; `data/` never opened); call bot local copy
`educa-reminder-agent-v2` `operonx-v2` (942eda1). The call bot's working tree had uncommitted
changes when read (`src/call/{graph,ops,_terminal}.py`, `src/call/vad/ops.py` and four test
files: the `stt` input and its trace, someone else's work in progress). Nothing below depends on
those lines. Paths are under each repository's root.

### 14.1 Verdicts at a glance

| # | Item | Library gains | Verdict |
|---|---|---|---|
| Q1 | qc: the stage file by `finalize_row` | none needed; one small rule for a check after `END` (L3) | **do now** |
| Q2 | qc: reports on `runs:` put | none | main `report`: **do now** (a read only). qc_eval / jev_eval reports: **do now, once the owner accepts** `report/` moving to `files/report/` |
| Q3 | qc: prefilter on an ONNX `decide` | verb `classify` and `api_type: onnx` on `decide:`; the `onnx:` category removed (L1) | **do now** |
| Q4a | qc: l4 | one op as both successor and handler (L2) | **do now** |
| Q4b | qc: ingest | none | **do after a measurement**: the live postgres path run once, and Q5's cold deploy |
| Q4c | qc: preflight | none | **do not do** |
| Q5 | qc: duplicate embedding at cold deploy | none | **measure, then the owner chooses** (options below) |
| M1 | mr-finance: memory on the `memory` composite | none now | **do not do** |
| M2 | mr-finance: `sync_binance_flow` on `auth` + `http` | `auth:` `api_type: hmac` (signs a request); `fake_http` for tests (L4) | **do now**, last in its wave |
| M3 | mr-finance: the price fetches | none | **do not do** |
| B1 | call bot: `DenoiseClassifier` on ONNX `decide` | (L1 would serve it) | **do not do** |
| B2 | call bot: the audio as a stream input | an edge `.stream()` (L5) | **do after a measurement** (profile, then a prototype bench) |
| B3 | call bot: the scheduler half of debt 10.1 | parked items skip an ended graph (L6) | **do now**, gated by a microbench |

### 14.2 qc-snatcher

**Q1. The stage file.** *Today.* `finalize_row` (`src/jobs/score/ops.py:31-78`) is the last node
of `score_call` (`src/jobs/score/graph.py:51-57`: `START >> call >> qc_flow >> row >> END`). It
pops `traces` from the first `Sentiment` entry, writes `<trace_root>/<trace_id>.json` with
`write_text` (envelope `request_id, workflow_name "qc_flow", session_id, cost_usd None, traces`;
`json.dumps(..., ensure_ascii=False, indent=2)`), logs an `OSError` and goes on, and returns the
three reply fields. `trace_root` and `session_id` are job inputs (`app/_score.py:91`); `trace_id`
comes with the item (`src/jobs/score/_calls.py:36`). The block exists only when the build
parameter `include_traces` is on (default off, `docs/MLE.md:94`).

*What the library already has.* Checked in this order, as asked:

- `SCRATCH` (`core/ops/_edges.py:447`): the side store the contract replaces by a session
  (`V2_BLOCK_CONTRACTS.md`, `session`, "From 1.57"); reading it in an op is lint. Refused.
- A session field: a `Session` holds state several blocks share during a run. Here one value goes
  from one pure block to one writer; a session would hide that edge. Refused.
- **The chain after `END` serves, as it is.** `END >> a >> b` is one chain, run in order once the
  run is over, however it ended (`core/ops/_edges.py:240-266`, `Scheduler._run_finals`,
  `core/ops/graph/task_scheduler.py:551-591`). Ops in it are not exits
  (`graph_op.py:_setup_endpoints`, `:773-780`), so their outputs never reach the reply; they may
  read any cell of the run and each other's outputs; a failure is "recorded as handled and
  logged, the run's status and answer stay what the run made" (`_drive_final`, `:164-181`).
  That is today's "a write error is only logged", without the try/except.

So no new feature for the value itself. One gap: the chain cannot stop quietly. A failed call
(`qc_flow` raised) still runs the chain, and the pure block that builds the file has nothing to
build: today that is silent, in the chain it would log an ERROR per failed call (traces on only).
L3 closes it.

*Target.*

```python
row = finalize_row(call_scoring=qc_flow["call_scoring"])            # transform: the 3 reply fields
START >> call >> qc_flow >> row >> END
if include_traces:                                                    # build parameter (C10 passes)
    stages = stage_file(call_scoring=qc_flow["call_scoring"],         # check: False when no block
                        trace_id=call["trace_id"], session_id=session_id)
    kept = BlobOp.of(resource="blob:stages", verb="put",
                     key=stages["key"], data=stages["data"])
    END >> stages >> kept
```

`stage_file` is a `@check -> Verdict` whose `result` carries `key` (`<trace_id>.json`) and `data`
(the same `json.dumps(...)` encoded UTF-8). `blob:stages: {api_type: local, root:
${PIPELINE_TRACER_LOCAL_DIR:traces}}`; `trace_root` leaves the job's inputs. Nodes 3 → 3 plus a
chain of 2 after `END` (B2 on `finalize_row` goes).

Two things to check while building: (1) a relative blob `root` is read from `resources.yaml`'s
folder (`providers/blob/config.py:28-30`), `./traces` today from the working directory: equal on
the pods if they start in the repository root, else give an absolute default. (2) `write_text`
on Windows writes `\r\n`; the blob writes bytes, so the file equals the Linux file on every
machine (only Windows test runs see a difference).

*Proof.* `tests/contract/test_score_job_output.py` (9 tests: block to file, input untouched, no
block no file, root made, unwritable root does not fail the call, no `call_scoring` fails, the
job's file byte for byte), rewritten for the chain; the snapshot (`tests/_snapshot.py`, 103
calls, `trace_files` pins `E_..._<id>.json`); a byte compare of all 103 stage files against
`b433413` on Linux. *Risk* low. **Do now.**

**Q2. Reports on `runs:`.** *Today.* main's `report` step (`src/jobs/report/ops.py:51-70`, graph
`:10-18`) writes no file: it reads `last_run(record_dir, "score")`, lists the input folder again
(`Calls(...).paths()`), reads the process-wide `USAGE_TOTAL` that `src/core/_bootstrap.py:152,
427-433` fills by patching the library's `OpenAISDKModel.generate`, and prints. The files are
written by the tooling jobs: `qc_eval` (`write_report` `src/jobs/qc_eval/ops.py:374-419`,
`_write_round` `:287-317`, `write_replay_report` `:514-579`) and `jev_eval` (four writers,
`src/jobs/jev_eval/ops.py:443-450, 621-630, 730-740, 903-911`), into another job's run folder:
`.runs/<score job>/<run>/report/...` (json, txt, csv, a copied `corpus.yaml`, an xlsx). Later runs
read earlier reports back by glob (`_previous`, `qc_eval/ops.py:231-235`).

*Library.* `RunsOp` (`app/jobs/runs.py`, wave L E): `read`, and `put` / `get` / `list` with
`run_id=` into any run of the job, under `<record>/<job>/<run>/files/`. Nothing to add.

*Target.*
- main `report`: `scored = RunsOp.of(resource="runs:score")` (store, read) → `summarize`
  (transform, takes `run`). 1 → 2 nodes; the thread score → report is drawn (plan §2.3). The
  input listing and `USAGE_TOTAL` stay in `summarize`: the record has no usage totals (checked:
  `JobRun` fields, `app/jobs/record.py:129-138`), and moving the project's cost formula into the
  library is its own plan (below, "found").
- each eval report: `scored` (`runs:<score job>`, read) → `report` (transform: every file as
  bytes in one dict; the xlsx through `BytesIO`) → `kept` (`map_` over the files, a
  `RunsOp` put with `run_id=`). `_previous` becomes a `RunsOp` `list` + `get`. 6 graphs, 1 → 4
  nodes each.

*Visible change.* The eval reports move from `<run>/report/...` to `<run>/files/report/...`;
READMEs (`src/jobs/qc_eval/README.md:93,105`, `src/jobs/jev_eval/README.md:13,87,132`) follow;
old runs' reports are not found by `_previous` unless it also reads the old place once. The
owner decides; v2 keeps no old forms, so the proposal is: move, and say so.

*Proof.* `tests/contract/test_main_front_door.py:185-204`; `tests/graphs/test_qc_eval.py`,
`tests/unit/test_jev_eval.py`, `test_scan_report_xlsx.py`; a recorded run's report folder made
before and after, compared file by file (xlsx by cell values). *Risk* low (dev tooling).
**main `report`: do now. The eval reports: do now once the owner accepts the folder.**

**Q3. The prefilter on an ONNX `decide`.** *Today.* `prefilter_turns`
(`src/cases/sentiment_agent/l1_gates/prefilter/graph.py:24-33`): `turns` → [`scores`, `rules`] →
`verdict`, 4 nodes, then the `prefilter_kept` check in l1. `scores` and `verdict` read
`config.PREFILTER_DIR` at run time and open their own `ort.InferenceSession` (`_model.py:93-110`,
`intra_op_num_threads=1`, CPU) on hashed n-gram counts (`idx` int64, `cnt` float32), outputs
`main` and `doc` per turn; thresholds from `prefilter.json` (`cut_main` by setting, `cut_doc`).
An empty turn list is answered without running the model.

*Library.* `DecisionOp` (`providers/ops/decision.py`) speaks System One only (`state`,
`questions` → `answers`). An `onnx:` category exists (`providers/onnx/*`,
`OnnxInferenceBackend`: MLP or attention over embeddings, sigmoid), registered in
`providers/registry/__init__.py:30-33`, used by no op, no test of its own, and by none of the
three projects (grep). It does not take named inputs or give named outputs. The contract already
says what is missing (`V2_BLOCK_CONTRACTS.md`, `decide`): backends **onnx** and http, "for a
classifier, `input`", out `label`, `score`, `scores`, and `meta` ("qc-snatcher's prefilter:
`main` and `doc`").

*Design (L1).* One verb more on the kind, one `api_type` more on the resource; no new class.

```yaml
decide:prefilter:
  api_type: onnx
  model_path: knowledge/sentiment_agent/built/prefilter/prefilter.onnx   # from resources.yaml's folder
  meta: knowledge/sentiment_agent/built/prefilter/prefilter.json         # numbers handed out as `meta`
  outputs: [main, doc]          # which outputs to run; default all
  activation: none              # or sigmoid
  threshold: null               # when set: label = score >= threshold
  threads: 1
```

```python
scores = DecisionOp.of(resource="decide:prefilter", verb="classify", input=turns["features"])
```

| | |
|---|---|
| Kind, verb | `decide`, new verb `classify` (`core/kinds.py` decide verbs `("decide", "classify")`). `static_ports(verb)`: `decide` as today; `classify` in `input` (a dict name → array, or one array for a one-input model), out `scores` (output name → list), `score` (the first output when it holds one value, else `None`), `label` (with `threshold`), `meta` |
| Backend | `DecisionType.ONNX`; the session made at warmup (a missing file fails the build, `not_found`), CPU, `intra_op` = `threads`, run in a worker thread (`bound="cpu"`). Each input is cast to the dtype the model declares. A batch whose first dimension is 0 gives empty lists without running the model |
| Refused | `verb="classify"` on a System One resource and the reverse, at warmup, naming the other verb |
| Failure | input names or shapes the model does not take: `invalid`; file missing: `not_found` |
| IR, picture | a `decide` node, verb `classify`, resource `decide:prefilter`; `meta` is a port |
| Lint | B3 knows `api_type: onnx` as built; `onnx:` keys are refused (the category is gone) |
| Removed | the `onnx:` category, `providers/onnx/` and its registration. `providers/_utils/onnx.py` stays (embed and rerank use it) |

*Target.* `turns` (transform: the agent turns and their features, `counts` + `padded` moved in:
one input builder) → [`scores` (decide, classify), `rules` (transform)] → `verdict` (transform;
thresholds from `scores["meta"]`, the setting a build parameter as now). 4 → 4 nodes; kinds
transform 4 → 3, decide 0 → 1; the run-time config read and the hidden session go.

*Proof.* `tests/unit/test_prefilter_model.py` (pins three sentences' scores: they must stay
equal to the float), `tests/graphs/test_prefilter.py`, `test_l1_gates_end_to_end.py`, the
snapshot (`routing_as_committed`: prefilter on "95"). *Risk* low (a batch job; same session
options). **Do now.**

**Q4a. l4.** *Today* (`src/cases/sentiment_agent/l4_verify/graph.py:58-189`), shipped build
(cards on, Jev off): 14 nodes (26 with retrieval's inside): `revive`, `primary_gate`, branch,
`retrieval`, `pools`, `rules`, `primary_llm`, `apply_primary`, `soften_gate`, branch,
`soften_llm`, `soften_failed`, `apply_soften`, `prune`. With Jev on 18 (30): `jev_request`,
`jev`, `jev_failed`, `jev_verdict`. `apply_soften` reads `config.SOFTEN_LLM_RESOURCE_KEY` at run
time (`ops.py:487`). §13.3 expected "31 → 26, `soften_failed` and `jev_failed` go": the 31 is
not what the branch builds, and the two handlers cannot go today, because wave L's fix V(1)
refuses an op that is both a block's successor and its handler (`graph_op.py:363-366`).

*Library (L2): one op as successor and handler.* `a >> h` with `a.on_error(h)` is taken: `h`
runs once, when `a` ends either way, the two edges counted as one arrival (as error edges into
one handler already are, V(2)); on success `h` reads `a`'s outputs and `error` is `None`, on
failure `a`'s outputs are `None` and `error` is set. Nothing on the dispatch path; one more case
where the arrival count is built. The V(1) refusal goes; `tests/internal/core/test_v2_unknowns.py`
gets the two runs (success, failure) in its place. No new name.

*Target.* `jev >> jev_verdict` and `jev.on_error(jev_verdict)`; `soften_llm >> apply_soften` and
`soften_llm.on_error(apply_soften)`. `jev_failed_fn` and `soften_failed_fn` go. The soften model
key is a build parameter given to `apply_soften` as a literal. Both branches stay (the data
chooses, rule 3 of 13.1 does not apply: their else arm is the merge, not an exit). Shipped 14 → 13
(26 → 25); with Jev 18 → 16 (30 → 28). Model node names unchanged (`primary_llm`, `rules`,
`soften_llm`, `jev`), so the replay keys hold.

*Proof.* The snapshot (outputs and every model node's prompt hash), `test_replay_equivalence.py`,
`tests/repo/test_graph_signature.py` (fixture changes only by the two handlers),
`test_soften_failure.py`, `test_jev_shadow.py`, `test_cards_primary.py`. *Risk* low. **Do now**
(after L2).

**Q4b. ingest.** *Today* (`src/jobs/ingest/graph.py:11-24`), 3 nodes, each mixing kinds:
`read_store` (hub config, a file hash, a store read, a classification), `seed_store` (a hidden
keep / seed / refuse branch, a file read, a hidden embedding through
`ResourceHub.get("embed:...").run` with prints and a clock, `seed_under_lock`), `verify` (hub,
a tokenizer file's sha, a store read, a raise).

*Library.* Everything needed is built: `BlobOp` get, `EmbeddingOp` (texts), the corpus store's
operations (`seeded_batches`, `seed_under_lock`, `check_seeded_rows`), checks with a result (C).

*Target.* `corpus` (blob get, `blob:knowledge`) → `plan` (transform: parse, sha, rows, texts) →
`seeded` (store read) → `needs_seed` (`@check -> Verdict`: keep and dry run end with their report,
refuse raises as today) → `embed` (`EmbeddingOp` on the retrieval embedding, a build parameter)
→ `seed` (store write `seed_under_lock`) → `written` (store read `check_seeded_rows`) →
`rows_match` (check). The embedder identity and `CORPUS.where` are build parameters read at load.
3 → 8 nodes. `create_schema` is left alone. Check while building: `_seed.embed` sends slices of 16
that the client cuts to 8, in order; `EmbeddingOp` must send the same 299 requests of 8 and not
more at once (Triton is shared with live retrieval).

*Proof.* `tests/unit/test_ingest_job.py` (37, fake postgres, the embedder replaced: now a fake
`embed:` resource), `test_store.py`, `test_schema_matches_partner_ddl.py`. *Risk* medium: this is
what each pod runs at start, and the live postgres path of the v2 store was never run (13.6).
**Do after a measurement:** one run of today's v2 ingest against a scratch postgres (the live
path), then Q5's timing; rebuild after both.

**Q4c. preflight.** 3 nodes (`src/jobs/preflight/graph.py:15-20`): print the routing, check the
hub's configs, open sockets (`ResourceHub.require_reachable`). It moves no data; it tests the
deploy. No kind is "is this resource up"; one made for this would have one user. **Do not do**;
its B2 findings stay in the baseline.

**Q5. The duplicate embedding at cold deploy.** *Today* `seed_store` embeds before it takes the
lock (`src/jobs/ingest/ops.py:62-67, 83-86`); `seed_under_lock` (`_store.py:171-219`) takes
`pg_advisory_xact_lock`, checks again and writes only if still stale. So every pod that finds the
corpus stale embeds it; one writes.

*Cost.* The corpus is 2,389 variant rows today (1,048 positives, 1,341 carve-outs, counted from
`corpus.yaml`): 299 Triton requests of 8 per pod (`embed:corpus-triton`, bge-m3,
`embed_batch_size 8`). No money (self-hosted); N pods send N × 299 requests at once to the
Triton that live retrieval also uses, and each pod's start waits for its own. Not measured.

| Option | Cost | Note |
|---|---|---|
| A. keep (today) | N × 299 requests; each pod's start waits its own embedding | nothing to build |
| B. a claim row with an expiry | one table made by `create_schema`; the losers poll `seeded_batches` | one pod embeds; a dead claimer delays the others by the expiry |
| C. seed once, before the pods | the deploy runs `ingest --seed` once; pods start with seed off and refuse a stale corpus | no code in the pods; a deploy step more |
| D. hold the lock while embedding | — | refused already: a transaction held across the model (`ops.py:62-67`) |

**Measure first**, on a cold staging deploy: seconds of embedding per pod, pods that embed, live
retrieval p95 during it. Proposal: A if a pod's embedding is under a minute and retrieval does
not move; else C if the deploy can run a step, else B. **The owner chooses.**

### 14.3 mr-finance

**M1. The memory store on the `memory` composite.** *Today.* `MEMORY` and `TURN_STORE`
(`src/assistant/memory.py:37-39`) on `store:main`, the library's own table
`operonx_agents_memory` written in the project's SQL: `items` (all owners, newest first, not
expired), `add` (same text of the same kind folded is that item, refreshed with the new expiry;
id `uuid4().hex[:12]`; confidence 1.0 told, 0.5 inferred), `change` (owner, kind, text),
`delete`. The memory store is also read inside six stacked reads (`ong_context`, `household`,
`ledger_rows`, `review`, `review_import`, `words`) and written inside `keep_answer` with
`EXCHANGES`, one transaction.

*Library.* `MemoryOp` (`packages/operonx-agents/operonx_agents/memory/op.py`): verbs recall,
keep, forget on `memory:<name> {on: store:<sqlite>}`. It does not fit:

| the project needs | the composite does |
|---|---|
| recall all owners at once | one owner per call (`owner` required) |
| the item back, with its id | `keep` gives `done` only |
| change an item's owner | `keep` with a key cannot |
| seven kinds from the ontology | four fixed kinds, others refused (`store.py` `KINDS`, `_checked`) |
| refresh sets the new expiry; 12-hex ids (they are in the prompt) | refresh keeps the expiry; 32-hex ids |
| one transaction with the exchange, and stacked reads with five stores | its own `SQLite` connection (`SQLiteMemoryStore`), outside the store's per-resource handle (§11.2) |

Making it fit is a rework: the composite as a `Store` whose operations the library writes (so it
stacks and shares the handle), kinds declared, owner optional, the item returned. Its gain here:
three route nodes (`show_memory_flow`, `forget_flow`, `save_memory_flow`) drawn as `memory`
instead of `store`, and about 50 lines of SQL. The composite exists to give an agent its memory
tools; Ong uses none (`docs/ONG_MEMORY_PLAN.md:22`: claude-code refuses `tools=`) and puts every
item in the prompt. **Do not do.** Found on the way, for the library's own list: the composite
opening its own sqlite connection beside a `Store` on the same file is the lock risk §11.1 names;
it is fixed when an agent project needs the composite.

**M2. `sync_binance_flow` on `auth` + `http`.** *Today.* One node: `sync`
(`src/connectors/ops.py:113`) calls `sync_with` (`:49-110`), which mixes five store reads, the
project's own urllib client (`src/connectors/binance.py`, `src/prices/sources.py:60-64`), HMAC
signing with keys from `os.environ` (`src/_shared/config.py:6-8`; `AGENTS.md:129-131` says keys
live in `resources.yaml` and no client is built in code), a price call inside the ontology read's
callback (`household(use=each)`), and four writes in four transactions. The calls: account
(GET), funding (POST), Simple Earn flexible and locked (GET, paged by 100), myTrades per held
coin × USDT/USDC/FDUSD (GET; `-1121` skipped), deposits and withdrawals (GET, one 89-day window),
klines for a price (public, GET). No retry. `fetch.catalogue()` (reads `data/prices.json`) is
passed to `_asset` and not used there (`:44-46`): a dead read.

*Library.* `HttpOp` and `Outside(..., resource="http:...").call(...)` (`stores.py:508-539`),
`map_`, store reads and writes, `now` from the run (A). `HttpConfig.auth` names an `auth:`
resource, but `HttpClient._auth` only adds `Authorization: Bearer` (`providers/http/client.py`);
`auth:` has `keycloak` and `oauth2` only; no HMAC anywhere (grep). Tests can fake a model
(`operonx.testing.fake_model`) but not an http resource.

*Design (L4).*

```yaml
auth:binance:
  api_type: hmac
  key: ${BINANCE_API_KEY:}
  secret: ${BINANCE_API_SECRET:}
  key_header: X-MBX-APIKEY        # the key sent as this header
  timestamp_param: timestamp      # ms since the epoch, added before signing
  params: {recvWindow: 10000}     # added before signing
  signature_param: signature      # sha256 over the query string as sent
http:binance:          {base_url: https://api.binance.com, auth: auth:binance}
http:binance_market:   {base_url: https://api.binance.com}       # public klines, unsigned
```

| | |
|---|---|
| Kind | `auth` (a resource, not a node, as the contract says: "rarely a node") |
| How | an `auth:` backend gives `apply(request) -> request`; keycloak and oauth2 add the bearer header (their `get_token()` stays for a model's `api_key: auth:x`), hmac builds the query string itself and appends the signature. `HttpClient` calls `apply` in place of `_auth()` |
| Failure | an empty key or secret fails `denied` before anything is sent |
| Picture, IR | the `http:binance` thread notes its `auth:`; no new node |
| Lint | B3 knows `api_type: hmac` |
| Tests | `operonx.testing.fake_http(key, answers)`: registers `http:<key>` with recorded answers by method and path, and keeps the requests sent (to assert the signing). The one new public name beside `fake_model` |

*Target.* The route's missing-key 400 stays where it is decided today, before any request: a
build parameter `has_key` (the `JobOp` is already declared only with a key,
`app/connectors.py:24`); without it the graph is one node that raises the same `BadRequest`.

| # | Block | Kind, verb |
|---|---|---|
| 1 | `state`: accounts, transactions, cursor and seen refs, proofs, assets | store read |
| 2 | `plan`: the account (its 400s), coins held, `now_ms` from `now` | transform |
| 3-6 | `spot`, `funding` (POST, `idempotent=True`: a read), `earn_flexible`, `earn_locked` | http |
| 7 | `balances`: the four merged, stablecoins as USD; raises if an Earn total is above the 100 rows read (paging becomes a loud failure, not a loop: a graph has no loop) | transform |
| 8 | first sync or not | branch (the data chooses; the first sync asks nothing more, as today) |
| 9 | `trades`: `map_` over coin × quote, inside: myTrades (`ok=[200, 400]`) → `trades_of` (`-1121` is none, any other code raises) | map (http + transform) |
| 10-11 | `deposits`, `withdrawals` | http |
| 12 | `events`: unseen events, alike-held split, the balance match, new assets, the (coin, day) pairs that need a price | transform |
| 13 | `prices`: `map_` over the pairs, inside: klines on `http:binance_market` → `price_of` (successor and handler, L2: a failure is no price, as today) | map (http + transform) |
| 14 | `checked`: the ontology's rules (`household(use=...)`) and `legs.guard` | store read |
| 15 | `kept`: assets, transactions, held, cursor | store write |

1 → 15 top-level nodes (19 with the two maps' inside). One behaviour changes and is the owner's
to accept: the four writes become one transaction (a failure no longer leaves a half sync). Two
smaller: GETs are retried by the library's default (`Retry()` on timeout, transport, 429), and
Earn paging beyond 100 positions fails loudly instead of reading on.

*Proof.* `tests/test_binance.py` (three syncs: rows written 2, 5, 0; a deleted row does not come
back; balances count Funding and Earn; the route; no key 400; the signing: header, `timestamp=`,
`&signature=`, GET and POST, `-1121`) on `fake_http` with the same recorded answers; a fixed
`now` and secret give the same signature as `binance._signed`. `tests/test_evidence.py:93-126`.
`operonx extract`: the ledger store keeps its readers and writers, `http:binance` appears. The
real data file is never opened. *Risk* medium: the family's ledger, written daily; the recorded
tests are strong. **Do now**, last in mr-finance's wave, after L2 and L4.

**M3. The price fetches.** *Today* `src/prices/sources.py` (six adapters: VNDirect, Vietcap, MSN
with a key fetched and cached a day, Binance klines paged by 1000, VCB and PNJ one request per
day), run by `fetch.run_job` (`src/prices/fetch.py:109`): per series, its sources tried in the
order `data/prices.json` gives, the first with points wins; a per-run memo and a 0.15 s pause in
a backfill. Called from two one-node graphs (`pull`, `backfill`).

*Why not.* The fallback is per series, its order data read at run time, across APIs whose
requests and parsing differ. The contract's `fallback=` (`V2_BLOCK_CONTRACTS.md` §1.4) is the same
call on another resource of the category, which does not cover it; a static graph would need a
"try these graphs in this order" block, a new library feature for one project. Daily-dated
sources make hundreds of requests per backfill, each a node run and a trace record. The thread
to the outside is already drawn (`@MARKETS.calls`). Gain small, risk to a working daily job
real. **Do not do.** (No `fallback=` on `HttpOp` either: no project would use it.)

### 14.4 The call bot

**B1. `DenoiseClassifier` on an ONNX `decide`.** *Today* `src/call/denoise/ops.py:21` is already a
resource-backed block of kind `decide` (`kind_default = "decide"`, `denoise:asp` resolved through
the hub, warmup at start), run once per speech segment after `stt`. Its model code
(`_model.py:46-116`) squeezes, standardizes, shapes by the model's input rank (ASP and an old
gipformer), feeds the natural length, applies a sigmoid and fails open (`1.0`) on any error.

With L1 it would become a pure `asp_input` (squeeze, standardize, shape) → `DecisionOp` classify on
`decide:asp` (`activation: sigmoid`, `threshold: 0.383291`) with a fail-open handler: one node more
per segment, or ASP's preparation as options of a library config. What a caller hears does not
change; the only gain is one project class fewer and the category named after its kind
(`denoise:` is not a kind's name, §1.5). On the production call path, against a bench run per
step (13.5). **Do not do.** Revisit if the bot gains a second classifier.

**B2. The audio as a stream input.** *Today* per packet (50 a second per call): `receive_audio`
(`src/call/ops.py:74`, a transient `@trigger`, yields one `chunk`) and `detect_speech`
(`vad_stream`, `src/call/vad/ops.py:20`), wired `audio_in["chunk"].sequential(max_pending=64)`
(`src/call/graph.py:138-140`). `vad_stream` is invoked about 1,800 times a call and yields about
three. Per packet the scheduler routes a yield, parks or dispatches, and the run keeps a trace
record of each invocation. At about 30 calls a worker the loop is the limit, operonx dispatch
about 18 % of it (`docs/CCU_CAPACITY_PLAN.md`, phase 9); going below 4 workers for 100 calls
needs about 25 % off the loop.

*Library.* Edges are `.sequential()`, `.parallel()`, `.collect()` (`core/states/ref.py:237-294`);
nothing hands a consumer the producer's items as a live iterator.

*Design (L5): an edge `.stream(max_pending=)`.* The smallest form: the door stays (it parses the
telco's messages, ends on a hangup, logs gaps); the edge changes.

```python
detect_speech = vad_stream(chunks=audio_in["chunk"].stream(max_pending=64))
# vad_stream: `async for chunk in chunks: ... yield {"frame": ...}`
```

| | |
|---|---|
| Meaning | the consumer starts once per producer context and gets an async iterator of the producer's items; it ends when the producer ends. Per item: a bounded queue put and get; no scheduler event, no dispatch, no trace record (the node's record counts the items) |
| Bound | `max_pending` as today: the producer waits for room (`on_full="wait"` only) |
| Refused | into a graph, a non-generator op, or with `.collect()` / `.parallel()` |
| Failure | the consumer's failure ends its stream and cancels the producer for that context. Today one bad packet loses one packet; with a stream the block must catch per item itself (it is one hot block, §1.8) |
| IR, picture | edge mode `stream`; drawn as a stream edge |
| Lint | B10: a `.stream()` edge is hot; nothing may sit on it |

Per packet: scheduler work 2 → 1 (the door's yield only); node count unchanged (37).

*Measurement first.* (1) Profile one worker at 25 to 30 calls, VAD in process mode: the loop's
share spent routing `audio_in`'s yields and running `detect_speech` per packet, trace records
included. (2) If that share is 8 % or more, prototype L5 on a library branch and run the
per-packet microbench, then the 20-call run (valid only with the client under 50 ms late, 12.5)
and the 100-call run on 4 workers. Go on only if the loop's CPU per packet falls by 10 % or more
and reply p95 is not worse. *Proof then.* The 412 tests, the parity replay on the four bots
(`tests/oracles/test_parity.py`), the VAD oracle (same segments), the egress oracle. *Risk* high:
the per-packet path of a bot serving production calls. **Do after a measurement.**

**B3. The scheduler half of debt 10.1.** *Today* `_route` skips a context a check ended
(`core/ops/graph/task_scheduler.py:1349-1357`); a parked item leaves `seq_queues` at the EOF
advance (`:1505-1515`) and in the cancel sweep (`:1715-1745`) without that test. The strict xfail
`tests/internal/core/ops/test_check.py:469-481` shows it. No project ends a graph with a check on
a sequential stream (grep: the call bot has no `@check`; the trigger of 10.1 is not met).

*Design (L6).* At both places, take the next parked context that is not under an ended prefix;
those skipped are unparked (`_unpark`) and give their slot back. When no check ended the graph,
`ended` is empty and the added test is one falsy list test per advance. The xfail becomes a test.

*Measurement as gate.* This advance runs once per audio packet on the call bot's sequential edge.
A microbench in the library: 100,000 items through a `.sequential()` edge into a no-op block,
5 runs before and after, medians within 2 %; then the call bot's suite and the parity replay on
the new library. *Risk* low. **Do now.** (If L5 ships, the call bot no longer uses this path per
packet.)

### 14.5 Library additions proposed (the whole list)

| # | Addition | New public name | Size | For |
|---|---|---|---|---|
| L1 | `decide`: verb `classify`, `api_type: onnx`; the `onnx:` category removed | verb value `classify` | small-medium | Q3 |
| L2 | one op as a block's successor and its handler | none | small | Q4a, M2 |
| L3 | in the chain after `END`, a check that says no stops the chain quietly (not a failure, not logged as an error) | none | small | Q1 |
| L4 | `auth:` `api_type: hmac`; `auth:` backends give `apply(request)`; `operonx.testing.fake_http` | `fake_http` | small | M2 |
| L5 | edge `.stream(max_pending=)` | `.stream()` | medium | B2, only after its measurement |
| L6 | parked items skip an ended graph | none | small | B3 |

Each with tests in the library, the contract and cards updated (`decide`, `auth`, `http`,
`check`), `operonx know` and `operonx blocks --json` showing the new verb.

### 14.6 Order of work

| Wave | Work | In parallel |
|---|---|---|
| L | L6 then L2 (one agent: both are scheduler code, microbench before and after each); L1; L3; L4 | three tracks: {L6, L2}, {L1}, {L3, L4} |
| M (no build) | qc: one live run of v2 ingest on a scratch postgres, and the cold-deploy timing (Q5). Call bot: the per-packet profile (B2 step 1) | beside wave L |
| P-qc | Q1 (after L3); Q3 (after L1); Q4a (after L2); Q2 main `report`; Q2 eval reports once the owner accepts the folder; Q4b after its measurement and the owner's Q5 choice. One commit per item, the snapshot the proof of each | beside P-mf |
| P-mf | M2 (after L2, L4) | beside P-qc |
| P-bot | B3's proof on the bot (suite, parity) with the new library; L5 and the bot's edge only if B2's numbers pass | after L |

### 14.7 Found on the way (not in this wave)

- qc-snatcher patches the library's `OpenAISDKModel.generate` to total tokens and cost
  (`src/core/_bootstrap.py:140-160, 400-440`, its own cache multipliers). The contract has the
  llm block record tokens and cost (§1.6); a job run's record totalling them would let the main
  `report` drop the global. Its own plan.
- §13.3's row "l4 31 → 26" does not match the branch (14 or 18 top-level by build parameter).
- `CLAUDE.md` in qc-snatcher still says "operonx 1.32" (`:7`, `:11`); `src/cases/sentiment_agent/CLAUDE.md`
  says the tests replay with the prefilter off, while the snapshot runs it on.
- `docs/ONG_MEMORY_PLAN.md:149` (mr-finance) still names `[stores.memory]` in `operonx.toml`.

### 14.8 Decided after review (2026-12-17)

| Item | Decision |
|---|---|
| L6, L2, L1, L3 | build now, on a branch `v2-step9d-wave2` in its own worktree, in that order |
| L4 (`hmac`, `fake_http`) | not built: its one user, M2, waits for the owner |
| L5 (`.stream()`) | not built before the measurement of B2 |
| Q1, Q3, Q4a, Q2 main `report` | build after the library, one commit each |
| Q2 eval reports | waits for the owner: the folder moves to `<run>/files/report/` |
| Q4b ingest, Q5 | wait for a scratch postgres and a cold deploy; the owner chooses in Q5 |
| M2 Binance sync | waits for the owner: four writes become one transaction, GETs are retried, and Earn above 100 positions would fail where today it reads on. The last is a loss and must be designed away first (a `map_` over a fixed number of pages) |
| M1, M3, Q4c, B1 | not done, for the reasons given above |
| B3 | its proof on the bot (suite, parity replay) once L6 is on the server |

## 15. Four workarounds out of the projects

Read-only survey, 2026-12-17. Library at `v2-step9-fixes` (d6b59b3c); qc-snatcher `operonx-v2`
(8e70727); mr-finance `operonx-v2` (b62c620; `data/` never opened, the app never run). Four
places where a project works around something the library lacks. For each: what is there today,
the library change that removes it, what the project looks like after, the proof, and a verdict.
Paths are under each repository's root.

### 15.1 Verdicts at a glance

| # | Workaround | Library change | New public name | Verdict |
|---|---|---|---|---|
| W1 | qc: `USAGE_TOTAL`, a patch on `OpenAISDKModel.generate` | the llm block counts every answer it was sent and prices cached tokens; a job run's record totals them | `cost_per_cached_token`, `cost_per_cache_write_token` (resource fields); `JobRun.usage`, `JobRun.cost_usd` | **do now**; one number may move, see below |
| W2 | mr-finance: `keep_files_beside_state` at app build | a resource may say `beside: <key>`: its relative file fields are read from that resource's file's folder | `beside:` (a resource key, as `rate_limit:` is) | **do now** |
| W3 | mr-finance: `if has_key is False:` in a graph body | the picture's unbound build gives a parameter a variant binds its default; no silent fall back to a variant; C10 refuses `is` on a parameter | none | **do now** |
| W4 | mr-finance: one app per test process | `operonx.testing.fresh_app(env=, resources=)` | `fresh_app` | **do now** |

### 15.2 W1. Token and cost totals (qc-snatcher)

**Today, in the project.** `src/core/_bootstrap.py:135-168` keeps a process-wide
`USAGE_TOTAL` (calls, prompt, completion, reasoning, cache read, cache write tokens, `cost_usd`)
and three multipliers chosen by the model's name (`"claude" in model`): cache read 0.1 (Claude) or
0.25 (anything else), cache write 1.25 (Claude). `_generate_with_usage_log` (`:382-444`), set as
`OpenAISDKModel.generate` (`:447`), reads each answer's usage in both shapes the gateways give
(flat `cache_read_input_tokens` / `cache_creation_input_tokens` / `reasoning_tokens`; nested
`prompt_tokens_details.cached_tokens` / `completion_tokens_details.reasoning_tokens`) and adds:

```
cost = (pt - cr)·in + cr·in·m_read + [Claude] cw·in·1.25 + ct·out
                                    [else]   (ct + rt)·out        (0 unless both prices are set)
```

`summary` (`src/jobs/report/ops.py:16-47`) imports the global and prints calls, tokens in/out,
cache read/write with the hit rate, total cost and cost per ok file. The same patch also carries
three other things: a client deadline with retries (`:321-379`), a fresh token per call
(`:245-288`), and a wait when Databricks refuses the network (`:291-361`). Prices sit on the three
`llm:` resources (`resources.yaml:26-73`: `cost_per_input_token`, `cost_per_output_token`).

**Today, in the library.** What the contract (§1.6: "for Models also tokens and cost") gets in
fact:

- `LLMOp` gives `usage` and `cost_usd` per run of the block (`providers/ops/llm.py:1287-1298`,
  ports `:340-341`).
- `_normalize_usage` (`:1416-1438`) reads only the nested `cached_tokens` and
  `reasoning_tokens` and a flat `cache_write_tokens`; the gateways' flat
  `cache_read_input_tokens`, `cache_creation_input_tokens` and `reasoning_tokens` are dropped.
- `_cost_usd` (`:767-792`) prices `prompt·in + completion·out`: cached tokens at the full input
  rate (its docstring says so), no cache writes, no reasoning billed apart. Prices come only from
  `LLMConfig.cost_per_input_token` / `cost_per_output_token` (`providers/llms/config.py:76-77`).
- Only the last answer of a block is counted: a semantic re-ask (`_structured_generate`,
  `:1035-1091`) keeps `last_result`; a refused primary before a fallback (`:864-877`) and an
  empty answer retried by `_call_with_retry` (`:956-995`) are lost; a block that fails after
  its re-asks records nothing. The patch counts every answer.
- `base.cache_metrics` (`providers/llms/base.py:243-265`) is used by nothing (one comment names
  it).
- The traced totals exist twice already: `run_cost(trace)` (`app/evals/traceview.py:472-492`,
  used by evals and judges) and the run store's summary (`telemetry/runs/model.py:396-410`). A
  job's record (`app/jobs/record.py`: `ItemResult`, `JobRun`, `RunRecord`) keeps no usage; the
  runner (`app/jobs/runner.py:229-266`) has each item's trace in hand and drops it after judging
  (`:435`).

**Design.**

1. *Every answer counts.* `LLMOp` keeps one tally per run of the block. Every answer that comes
   back through `LLMOp._send` (`:998`) is added, with the price of the resource that gave it
   (a fallback's own price); the stream's last frame and a batch answer are added the same way.
   The block's `usage` output is that tally, with one key more, `requests` (answers counted);
   `cost_usd` is its sum. A block that fails after spending (re-asks exhausted, every fallback
   refused) still records what it spent: its trace row keeps `{usage, cost_usd}` as its
   outputs. Nothing changes on a call with one answer.
2. *One reading of usage.* `_normalize_usage` reads both shapes: `cached_tokens` from
   `prompt_tokens_details.cached_tokens`, else the flat `cache_read_input_tokens`;
   `cache_write_tokens` from the flat `cache_write_tokens` (the library's Anthropic client),
   else `cache_creation_input_tokens`; `reasoning_tokens` nested, else flat. `cache_metrics`
   goes.
3. *Prices.* Two resource fields beside the two there are, named after the usage keys they
   price:

   ```yaml
   llm:db-claude-4-6-sonnet:
     cost_per_input_token: 0.000003
     cost_per_output_token: 0.000015
     cost_per_cached_token: 0.0000003        # a cache read
     cost_per_cache_write_token: 0.00000375  # a cache write
   ```

   Unset, each is the input rate (today's pricing). What a backend's numbers count is a fact
   of its client class, not of the resource: two class attributes on `BaseLLM`,
   `prompt_has_cache_writes` (default `False`; `True` for the library's own Anthropic client,
   which adds the writes into `prompt_tokens`, `anthropic.py:330`) and `completion_has_reasoning`
   (default `True`; `False` for `DatabricksGemini`, whose `completion_tokens` leaves the thinking
   out, as qc found). The formula:

   ```
   uncached = max(0, prompt − cached − (written if prompt_has_cache_writes else 0))
   cost = uncached·in + cached·cached_rate + written·write_rate
        + (completion + (0 if completion_has_reasoning else reasoning))·out
   ```

   `None` when neither input nor output price is set, as today. Computing it never fails a call.
4. *The job record totals them.* `run_cost(trace)` moves to `app/jobs/record.py` (the evals
   import it from there; jobs must not import evals) and gives `{"usage": {...}, "cost_usd": ...}`:
   the sum of every traced `usage` dict, keys as above. The runner takes it in `_attempt` where it
   takes the trace, and adds the earlier attempts' when a job retries an item. `ItemResult` gains
   `usage` and `cost_usd` (written in `items.jsonl`, left out when empty, as `verdict` is);
   `run.json` gets the run's totals at `finish`; `JobRun` gains `usage` and `cost_usd`, recounted
   from `items.jsonl` on `load` as the counts are. A skipped item (resume) adds nothing: the totals
   are this run's spending. `RunsOp` read gives them on `run`; nothing to add there. The eval's
   verdict line takes the same two keys (`tokens_in` / `tokens_out` go:
   `app/evals/job.py:683`, `judges.py:290, 317`, `publish.py:112-113` follow). The run store's
   own columns are not touched.

| | |
|---|---|
| IR, picture, lint | nothing new: usage is a run's fact, not the graph's. `operonx know` and the `llm` card name the two price fields and `requests` |
| Failure types | none new |
| Refused | a negative price (`ValueError` at load, naming the field) |
| Removed | `base.cache_metrics`; `tokens_in` / `tokens_out` in eval verdicts |

**The project's formula on resource configuration.** The `claude` test on the model name goes:
each resource says its own rates.

| resource | qc today | after |
|---|---|---|
| `llm:db-claude-4-6-sonnet` (`db-anthropic`) | read 0.1 × in, write 1.25 × in, thinking inside `ct` | `cost_per_cached_token: 0.0000003`, `cost_per_cache_write_token: 0.00000375`; `DatabricksAnthropic.prompt_has_cache_writes = False` (qc's assumption, see below) |
| `llm:db-gemini-3-flash`, `-high` (`db-gemini`) | read 0.25 × in, writes not priced, `rt` priced apart | `cost_per_cached_token: 0.00000001875`; write rate unset (Gemini reports no writes, so 0 tokens); `DatabricksGemini.completion_has_reasoning = False` |

With these, the library's formula is qc's term for term: Gemini has no writes, so `uncached = pt −
cr` and `(ct + rt)·out`; Claude has `uncached = pt − cr`, `cw·write_rate`, `ct·out`. Floats differ
only in the order of one product (`cr·(in·0.1)` against `(cr·in)·0.1`), far below the four
decimals printed.

**One number may move.** qc's Claude formula charges a write at 1.25 × in on top of `pt − cr`. That
is right only if the gateway's `prompt_tokens` leaves the writes out. If it counts them in, qc has
been over-counting each write by 1 × in. One recorded Sonnet answer with a cache write (cents)
settles it while building: it sets `DatabricksAnthropic.prompt_has_cache_writes`; if `True`, the
printed cost falls by that amount and the owner is told. Tokens in/out and calls are equal either
way.

**What goes in the project.** `_bootstrap.py:135-168` (the global, the multipliers,
`_get_nested`) and `:382-447` (`_generate_with_usage_log`, `last_usage`, the per-call
`HUSH_USAGE_LOG` line; the trace holds each call's usage now), and `HUSH_USAGE_LOG` in
`app/settings.py:7`, `tests/_env.py:34`, `tests/contract/test_settings.py:69`. The deadline, the
token refresh and the refused-network wait are not this item: the first two the library already
has (resource `timeout:` and `retry:`, `LLMOp._send`), the third has no library form. Moving them
is its own small item with its own proof (the deadline is `asyncio.wait_for` over all tries today,
the resource's `timeout` is per request). Until then the patch keeps only those.

`summary` after (`src/jobs/report/ops.py`), the same lines from the record:

```python
u, cost = run.usage, run.cost_usd or 0.0
in_tok, cache_r = u.get("prompt_tokens", 0), u.get("cached_tokens", 0)
lines += [
    f"LLM Calls         : {u.get('requests', 0):,}",
    f"LLM Tokens in/out : {in_tok:,} / {u.get('completion_tokens', 0):,}",
    f"Cache read/write  : {cache_r:,} / {u.get('cache_write_tokens', 0):,}"
    f"  (hit={(cache_r / in_tok * 100) if in_tok else 0.0:.1f}%)",
    f"Total Cost        : ${cost:.4f}  (avg ${cost / ok if ok else 0.0:.5f}/file)",
]
```

The `try/except (ImportError, KeyError)` goes. One visible change, a fix: `operonx run report`
in a process of its own printed zeros (the global was empty); it now prints the score run's
totals.

**Proof.** Library: `_normalize_usage` on the three shapes (flat gateway Claude, nested Gemini,
flat reasoning); the formula against qc's own as the oracle over a grid of
(pt, cr, cw, ct, rt) for the two configurations; `fake_model` scripts: a re-ask (2 requests), a
refused primary then a fallback (2, each at its own price), an empty answer retried, a block
failing after its re-asks (its spending still on the trace); a job of three items gives
`run.json` totals equal to the sum, and `JobRun.load` recounts them; a retried item adds both
attempts; `RunsOp` read gives them. qc: `tests/contract/test_main_front_door.py:195` (the report test) gains
an `ItemResult` with usage and asserts the five printed lines; then a live batch of five calls run
once on `8e70727` and once after: the summary lines equal (cost as said above). *Size* medium:
library about 150 lines and tests, qc about 110 lines fewer. *Risk* low: it annotates, it never
fails a call; the eval verdict line changes keys.

**Verdict: do now.** The patch is the project doing the llm block's job, by name heuristics and
a global that is empty in any other process; the contract already says the block records it.

### 15.3 W2. A folder beside another resource's file (mr-finance)

**Today, in the project.** `resources.yaml:18-36`: `store:main` is
`${MF_STATE:${MF_DATA:data}/state.db}`; `blob:proofs` and `blob:ong_images` are
`${MF_DATA:data}/proofs` and `.../ong/images`, which is wrong when `MF_STATE` is set.
`src/_shared/paths.py:29-41` `keep_files_beside_state` re-registers both blobs on the folder of
`store:main` (it builds the store instance to read `.where`). It runs in the `@operon` body
(`app/main.py:52`), in `scripts/export_ong.py:35`, and in `tests/conftest.py:28` after each test
moves `store:main`. `session.key` is read beside the state file by `app/auth.py:116`
(`state_file().with_name(...)`), which asks the hub for `store:main`'s path: that is already
declarative and stays. The four-row table is pinned by `tests/test_stores.py:31-78` (`WHERE`).

**Today, in the library.** `ResourceHub._from_its_folder` (`core/registry/resource_hub.py:431-443`)
reads a relative file field (a class's `_file_fields`: blob `root`, store `path`, decide
`model_path` / `meta`) from `resources.yaml`'s folder. The hub already takes one key that is not
the provider's: `rate_limit:` is popped and enforced by the hub (`:370-378`). `register` bumps
`ResourceHub.revision` (`:690`), and `BlobOp` takes its backend again when the revision moved
(`providers/ops/blob.py:172-178`).

**Design.** One hub-level key, `beside:`, on any resource whose class has file fields:

```yaml
blob:proofs:
  api_type: local
  beside: store:main     # a relative root is read from the folder of store:main's file
  root: proofs
```

- At load the hub pops `beside` (as `rate_limit`), loads the named resource's config, takes its
  first file field that is set (a store's `path`) and reads this resource's relative file fields
  from that file's folder. An absolute field is kept as it is. The name says it: the folder the
  other file is in.
- The hub remembers who is beside whom. `register` or `remove` of `store:main` drops the cached
  config and instance of each resource loaded beside it, so they load again on the next `get`;
  the revision already moves, so a warmed `BlobOp` takes the new backend. A resource registered
  by hand carries no `beside` and is never dropped this way.
- Nothing opens the other resource: only its config is read (today the project builds the store
  instance to ask where it is).

| | |
|---|---|
| Refused at load (`KeyError`, naming the key and why) | `beside` naming a key not declared; itself; a resource that is itself `beside` another (one hop, as aliases); a target with no file field set (a postgres store); `beside` on a class with no file fields |
| IR, picture | `extract_resources` already lists scalar fields: the detail shows `beside: store:main`. The picture may draw the blob in the store's zone; nothing required |
| Lint | B3 knows `beside` as a hub key on every category |
| Removed | nothing in the library; in the project, the function and its four callers |

**The project after.**

```yaml
blob:proofs:     {api_type: local, beside: store:main, root: proofs}
blob:ong_images: {api_type: local, beside: store:main, root: ong/images}
```

`keep_files_beside_state` and `FILES` go from `src/_shared/paths.py` (`state_file` and `DATA`
stay); its calls go from `app/main.py:26, 52`, `scripts/export_ong.py:24, 35`,
`tests/conftest.py:24, 28` and `tests/test_stores.py`; the comments in `resources.yaml:26-29`,
`AGENTS.md:26`, `README.md:80` follow. The `@operon` body then does nothing but declare (which W4
needs). The table holds as the yaml now says it: neither set, `data/state.db`, files in `data/`;
`MF_DATA`, `d/`; `MF_STATE`, `s/` (its file's folder); both, `s/`.

**Proof.** Library: `beside` reads from the target's folder; the target registered again moves
the blob, and a warmed `BlobOp` puts into the new folder; an absolute root ignores it; each
refusal. Project: `tests/test_stores.py` `WHERE` (four cases, with the `keep_files_beside_state`
line removed and every assert unchanged), the proof and Ong picture tests, the whole suite; all on
`tmp_path`, never `data/state.db`. *Size* small (about 40 lines and tests). *Risk* low.

**Verdict: do now.** The function is the right behaviour in the wrong place: a side effect of
building the app, needed again by every test and script, and the declared roots are false when
`MF_STATE` is set (the IR shows them false too).

### 15.4 W3. A Python `if` on a build parameter in the unbound build (mr-finance)

**Today, in the project.** `src/connectors/graph.py:66-71`:
`def sync_binance_flow(account_id=None, has_key=True, account="", earn_pages=5)` and
`if has_key is False:` (one node that raises the 400) `else:` the keyed graph. The route binds
`has_key` by `variants={"binance": built()}` and the job by
`ExecOp(sync_binance_flow, params={..., **built()})` (`app/connectors.py:25-45`).

**Today, in the library.**

- A `Ref` refuses a truth value (`core/states/ref.py:700-714`): `if not has_key` raises
  `TypeError` when `has_key` is a `Ref`. `has_key is False` never raises and is never true of a
  `Ref`, so the unbound build takes the `else`.
- The picture builds a door with variants once, unbound: `build_entry` passes `PARENT[p]` for
  every parameter not bound (`ir/extract.py:1044-1045`), and `_specs_with_variants`
  (`:1838-1898`) gives the unbound spec `bind={}`. When that build raises, `extract_project`
  (`:1907-1924`) silently draws the first variant instead.
- How the others get a value: qc's `include_traces`, `prefilter_setting`, `cards`… are bound by
  the job, which hands over a built graph (`score_call(...)` with `config.build_params()`), drawn
  as built (`:1005-1010`). The call bot's `redis` (`src/call/filing.py:55`,
  `src/summary/graph.py:40`: `if redis:`) is bound by `variants={"main": {"redis": ...}}`: its
  unbound build raises on the `Ref` and the picture is the first variant, that is, whatever
  `REDIS` is on the machine that draws. mr-finance wrote `is False` to escape exactly that.
- Lint C10 passes an `if` whose test reads only parameters (`lint/rules.py:505-525`), so it
  passes `has_key is False` too.

**Design.** The graph already says what the picture should use: the parameter's default. In the
unbound build of a door with variants, a parameter some variant binds is a build parameter; it
takes the graph function's default when it has one. Every other parameter stays a runtime input
(`PARENT[p]`), as today (`account_id=None` stays an input).

- `_specs_with_variants` fills the unbound spec's `bind` with
  `{p: default for p in the union of the variants' bound names if p has a default}`; no new
  field, `build_entry` is unchanged.
- The fall back to the first variant goes. A bound parameter with no default used in an `if`
  fails extraction with an `ExtractError` that names the graph, the parameter and the fix ("give
  it a default: the value the picture shows").
- C10 refuses an `if` whose test compares a parameter with `is` / `is not`: "never true of a
  runtime input; write `if not has_key` and give the parameter the default the picture shows".
- A parameter a variant binds and the body tests at run time (a route switch drawn as its
  condition, the reason the unbound build exists) keeps working when it has no default. No
  project has one today.

| | |
|---|---|
| IR, picture | the door is one graph, built with the defaults; `variants` listed as today. mr-finance's picture is unchanged (the keyed graph) |
| Failure | `ExtractError` as above, in place of a silent machine-dependent picture |
| Refused | C10: `is` / `is not` on a parameter in a graph's `if` |
| Removed | the fall back in `extract_project` |

**How it fits `operonx extract` listing two builds of one function.** The job's `ExecOp` build and
the route's variant build are builds of one `@graph` function with values bound. With the picture
built from the defaults, the function has one drawing whichever entry names it; the job's values
and the route's variants are listed as its builds, not drawn as a second graph. That is what the
agent fixing the duplicate names needs: one graph per function, its builds beside it.

**The project after.** `src/connectors/graph.py:69`: `if not has_key:` and the comment goes; the
signature stays (`has_key=True` is already the default). The call bot, not asked to change, is
affected: its picture becomes the `redis=False` default (no store node) instead of the drawing
machine's `REDIS`. The owner picks its default (`True` if the picture should show the store).

**Proof.** Library: a door with two variants and `if not flag:` draws the default's branch; with
no default, `ExtractError` naming it; a route switch with no default still drawn as a condition;
C10 on `is False`. mr-finance: the IR of `sync_binance_flow` before and after equal (nodes and
edges); `tests/test_binance.py` route tests and the no-key 400; `operonx lint` C10 quiet. Call
bot: its IR, with the default chosen. *Size* small (about 30 lines and tests). *Risk* low; one
visible change on the call bot's picture.

**Verdict: do now.** `is False` works only because a `Ref` is never `False`; the library itself
pushes a graph into it (C10 allows the `if`, the picture refuses it, the fall back hides it).

### 15.5 W4. A fresh app in a test (mr-finance)

**Today, in the project.** `app/connectors.py:24-31` `built()` reads `auth:binance` when the app
is built, for the route's `variants` and the job's schedule (`:44`). The app is built once per
process; `tests/conftest.py:38-44` empties the key at session start, so the route always has
none. The keyed route cannot be called: `tests/test_binance.py:241-249` checks the variant's
values, then runs the graph by `ExecOp` with `has_key=True` (`sync`, `:97-105`), not the route.
The no-key route is tested over HTTP (`:252-258`).

**Today, in the library.** `_Operon._application` (`app/tree.py:322-326`) builds once and keeps
it in `_app`; `load_declared` (`app/declare.py:646-...`) takes that object and settles the toml
onto it (and writes `obj.manifest` each time). `Application.find` (`app/application.py:108-120`)
goes through both. No public way to build again. `operonx/testing.py` has `fake_model` and
`fake_http`, each swapping one resource in the installed hub for a `with` block and putting it
back (`:56-74`, `:136-158`).

**Design.**

```python
from operonx.testing import fresh_app

with fresh_app(resources={"auth:binance": {"key": "key", "secret": "secret"}}) as app:
    client = TestClient(app.asgi())
```

`fresh_app(start=".", *, env=None, resources=None)`, a context manager:

- `env`: variables set for the block (`None` unsets one), put back after.
- `resources`: `{key: {field: value}}`, each a declared resource's config with those fields,
  validated (`model_validate`, not `model_copy`), registered in this process for the block and
  put back after, by the same swap `fake_model` and `fake_http` do (one private helper for the
  three).
- yields an `Application` built anew from the `[project] app` of the nearest `operonx.toml`:
  `tree._build(op)` again, then the same settling `Application.find` does. `load_declared` is
  split so the settling takes an `Application` (the cached path and this one share it). The
  cached `_app` is not touched: `Application.find` after the block gives the same object as before.
- the revision moves on entry and exit, so warmed blocks take the block's resources and then the
  old ones, as with `fake_model`.

| | |
|---|---|
| Refused | called inside an `@operon` build (`TypeError`); a `resources` key not declared (`KeyError`, naming it); a field its config does not have (the config's validation error); a toml with no `[project] app` (`ManifestError`) |
| Not covered (said in the docstring) | module constants read at import are not read again; building runs the `@operon` body again, so a side effect there runs twice (after W2 mr-finance has none); nothing is started (schedules, listeners) |
| IR, picture, lint | nothing |

**The project after.** `test_the_route_runs_the_sync_as_built_and_answers_every_field` posts
`/api/binance/sync` on `fresh_app(resources={"auth:binance": {...}})` inside `answering(api)` and
asserts the same reply fields the `ExecOp` run gave; it can also assert the job has its schedule
with a key. `keyed()` (`:75-83`) goes, `sync()` stays for the graph-level tests. The conftest
comment "the app, built once a process" goes.

**Proof.** Library: an `@operon` whose build reads a resource field gives the route variant A in
`fresh_app` and B outside; `Application.find` returns the same object before and after; env and
resources restored on exit, also when the block raises; refusals. mr-finance: the keyed route
over HTTP equals the `ExecOp` reply (`account_id`, `batch`, `added`, `events`, `held`,
`skipped`), the no-key route still 400, the whole suite. *Size* small (about 60 lines and tests).
*Risk* low: a testing helper; the one change on a real path is the split of `load_declared`.

**Verdict: do now.** The route with a key is the path production takes and no test runs it; the
helper is general (any project whose build reads its configuration) and costs little.

### 15.6 Order of work

| Wave | Work | In parallel |
|---|---|---|
| L | W2 (hub), W3 (extract, C10), W4 (testing, `load_declared` split) | three tracks; W4 after W2 is merged (a fresh build then has no side effect in mr-finance) |
| L | W1 (llm block, record, evals) | a fourth track; one recorded Sonnet answer with a cache write first |
| P-mf | W2, W3, W4 in mr-finance, one commit each | |
| P-qc | W1's report; the patch keeps only the deadline, token and network wait until their own item | |
| P-bot | W3: the owner picks `redis`'s default | |

## 16. What sections 14 and 15 came out as (2026-12-17)

All of it is local: nothing is pushed, released or merged. The library is at `d58cd815` on
`v2-step9-fixes`, here and in the server clone.

### 16.1 Built in the library

| Item | Commit | What |
|---|---|---|
| L6 | 78ff1ab5 | an item parked on a sequential edge does not start after a check ended the graph |
| L2 | 1bb7b43d | one op may be a block's successor and its `on_error` handler; its parameters need defaults |
| L1 | 69c6a052 | `decide` verb `classify`, `api_type: onnx`; the `onnx:` category is gone |
| L3 | 3e15beef | a check after `END` that says no stops the chain quietly |
| L4 | ce02ce5b | `auth:` `api_type: hmac`, `apply(request)`, `operonx.testing.fake_http` |
| L7 | d6b59b3c | `RunsOp` verb `runs` (`limit`, `before`, `having`, `status`) |
| L8 | d63750ce | the chain after `END` reads the run's ops; a yes `Verdict`'s dict result is named outputs. A read op that never ran gives the reader's default |
| — | 3135e7fe | a job's `preflight=` may be a function of the run's inputs |
| — | 048d25f7 | an `HttpOp` warmed before `fake_http` takes the fake |
| — | 1bff7c35 | `lint --build` builds a job given an `ExecOp`; one record per graph function in the IR |
| — | 82fa4e62 | lint B2 resolves a call as Python would |
| W4 | 3385c1e5 | `operonx.testing.fresh_app(start, env=, resources=)` |
| W2 | c390dcba | `beside: <resource>` on a resource |
| W3 | 46df99a7 | the picture of a door with variants takes the parameters' defaults; C10 refuses `is` on a parameter |
| — | 917b1758 | `@check` takes what `@op` takes (`exclude=` and the rest) |
| W1 | 7f6c5558, d58cd815 | the llm block counts every answer; cached and cache-write prices; `usage`, `cost_usd` and `by_kind` on a run's record |

The microbench of L6 and L2 (100,000 items over a sequential edge, 7 runs each): within 1 %.
Not built: L5 (`.stream()`), which waits for the measurement of B2.

### 16.2 The projects

| Project | Done | Suite (my runs, the final library) |
|---|---|---|
| qc-snatcher | Q2 main `report` (2 nodes) and the six eval reports (now under `<run>/files/report/`); Q3 prefilter on `decide:prefilter`; Q4a l4 (14 -> 13, with Jev 18 -> 16); Q1 the stage file in the chain after `END`; W1 the usage patch and `USAGE_TOTAL` gone, prices in `resources.yaml` | 2524 passed, 4 skipped, 3 xfailed |
| mr-finance | Ong's picture that cannot be kept beside its exchange answers 200 as on `main`; M2 the Binance sync (1 -> 17 nodes, one transaction, keys in `resources.yaml`); `keep_files_beside_state` gone (W2); `if not has_key` (W3); the keyed route tested over HTTP (W4) | 251 passed, 1 old failure (`test_tidy_page`); the real data file unchanged |
| call bot | the four behaviours of 13.6 settled (a failed STT handled by `unheard`, the samples out of the trace, the tail no longer holds the next frame, a dry-run backfill in file-only mode); pipeline 37 -> 39 nodes | 417 passed, 1 skipped; parity replay 4 passed |

Library: 4858 passed, 49 failed on Windows, the same 49 as at step 8. The staging redis was
checked read-only: none of the three test records is there.

### 16.3 An incident

While the Binance sync was rebuilt, one test run sent requests to the real `api.binance.com`,
signed with the dummy key and secret of the test. Binance refused them; no real key was read or
sent. The cause was the library (048d25f7 above). The project's tests now point both Binance
resources at a closed local port and blank the key.

### 16.4 Still open

- The Binance sync ran against the real Binance from the owner's server, on a scratch state
  file: two syncs, every request 200 at the first attempt, the signing accepted on GET and
  POST. Not met live: the code -1121, a retry.
- Not run against the real thing: the live postgres path of qc-snatcher, the
  call bot's trace size after the samples left the trace (needs a load run).
- Settled after (09a804fa, mr-finance 008930e): a timeout while connecting is `transport`, so
  that coin has no price as before; two Earn pages by default, 2 more signed GETs per sync.
  The server clone is still at `d58cd815`; the call bot does not branch on these types.
- The bench runs wrote nothing to the ClickHouse traces database (checked read-only: no row
  with an id `ccu-...` or the environment `bench` in `runs`, `nodes`, `op_rollups`, `scores`,
  `experiment_items`). Their requests to the shared STT, TTS and LLM hosts carry no mark.
- W1: whether the gateway's `prompt_tokens` counts cache writes is not settled by any recording;
  qc-snatcher's formula is kept. The rest of the `generate` patch (deadline, token refresh, the
  wait when Databricks refuses) stays, its own item.
- `apply_flow` in mr-finance reviews twice, and both are needed (14.x: the first chooses the
  pictures to keep before the write).
- Not done, by decision: Q4b ingest and Q5 (wait for a scratch postgres and a cold deploy), Q4c,
  M1, M3, B1; B2 waits for its profile.
- The projects read the library by a local path and the library still says `1.57.0`: both end
  at the release.

### 16.5 Later the same day: the four items of 16.4 that were "not done, by decision"

The owner asked for them after all. Library at `00ac7b77` (4867 passed, the same 49 Windows
failures); nothing pushed.

| Item | What was done | Checked |
|---|---|---|
| qc-snatcher preflight (Q4c) | reachability is the jobs' own `preflight=`; the config check and the routing print stay. A service that is down stops the job before the routing prints; the probe waits 2 s, not 3 | 2523 passed |
| mr-finance price fetches (M3) | the six sources call through the library's http client, one `http:` resource per host; the loop over sources stays in code. For it the library follows redirects (not across hosts when the resource has `auth:`) and `Outside.call` raises the failure | 259 passed, 1 old failure |
| mr-finance memory (M1) | section 17: `Memory` is a store the library writes; the project's SQL is gone, its table and rows unchanged | same run |
| call bot noise gate (B1) | `asp_input` (a check) -> `DecisionOp` classify on `decide:asp` -> `noise_filter` as successor and handler; the sigmoid runs in float64 so the scores equal the old ones. 3 more nodes per speech segment | 429 passed, 1 skipped; parity 4 passed |

**The call bot under load again** (head 5d8a655, library 631173e5, against 1.56 and 942eda1; 20
and 100 calls, 0 errors and 0 no reply in all eight runs): at 20 calls, both valid, reply
832/899/980 ms against 841/889/1179 for 1.56. At 100 calls p95 is 1256 to 1320 ms against 1268
to 1282 (1.56) and 1225 to 1258 (942eda1), worker CPU 80 to 82 % for all; one of the six
100-call runs is valid by the client rule. The three extra nodes per segment do not show. The
trace is back to 1.56's size: 459 to 468 MB per run against 468 (1.56) and 492 to 501 (942eda1).

Still open from this: a wrong kind on `Memory.keep` fails `internal`, not `invalid`; the agents
package's MCP tests hang on Windows and were not judged; mr-finance's GETs to the price hosts
are now retried up to 3 times.

## 17. The memory composite as a store

**Why.** M1 (14.3) found that the `memory` composite does not fit the one project that keeps a
memory, and that it opens its own sqlite connection beside a `Store` on the same file, the lock
risk of 11.1. This section makes the composite a store the library writes: its rows behind the
machinery of 11.2 (the same per-resource handle, the same transaction, marks that stack), its
options declared. Then mr-finance moves onto it.

### 17.1 What exists (checked in the code, `v2-step9-fixes`)

| where | what | the fault |
|---|---|---|
| `operonx_agents/memory/op.py:55-112` | `MemoryConfig`: the `memory:<name>` resource, `on: store:<name>`; `create_memory` builds `SQLiteMemoryStore(store.path)` from the store's config; `register()` is the `operonx.resources` entry point (`pyproject.toml:62`) | a second place says where; sqlite only, by `path` |
| `memory/store.py:247-386` | `SQLiteMemoryStore`: its own connection, through `_storage.SQLite` (one shared connection per file, `_storage.py:44-80`) | outside the store's per-resource handle: a `Store` writing the same file holds `BEGIN IMMEDIATE` on another connection, and the two lock each other (11.1). Cannot join a transaction or stack |
| `memory/store.py:46`, `tools.py:26,65` | `KINDS = (preference, goal, fact, constraint)`; only the tool `remember` refuses another kind, and its description names the four even when `kinds=` says others | kinds are not the memory's |
| `memory/store.py:280-297` | `add`: the same kind and folded text of one owner, still active, is that item refreshed (`updated`, `confidence` max); the expiry is kept; id `uuid4().hex` | the expiry rule and the id form are fixed |
| `memory/op.py:133-174, 221-249` | `MemoryOp`, verbs `recall` / `keep` / `forget`; `owner` required on each; `keep` gives `done` | no recall over all owners, no item back, no change of owner (`update` is scoped to the owner, `store.py:337`) |
| `memory/store.py:86-128, 140-153, 156-227` | the `MemoryStore` protocol (`add`, `get`, `items`, `update`, `delete`, `clear`, `purge`), `search`, `InMemoryMemoryStore` | a second storage model beside `Store` |
| `operonx/core/kinds.py:252-261` | kind `memory`, `resource_category="memory"`, `built_on=("store",)` | |
| `operonx/lint/blocks.py:1066-1110` | B7: a `store` named like a memory is told to become `memory:<name>, on: store:<name>` | points at the form that goes |
| `operonx/ir/extract.py:641` | a node's `operation` is written for kinds `store` and `session` | |
| mr-finance `src/assistant/memory.py:37-95` | `MEMORY` on `store:main`, the library's table in the project's SQL: `items` (all owners), `add` (12-hex id, refresh sets the new expiry, confidence 1 told / 0.5 inferred), `change` (owner, kind, text), `delete`; read in nine stacked reads, written in `keep_answer` with `EXCHANGES` | the composite's data written by hand |

No agent project uses `memory_tools`, `MemoryOp` or the `memory:` resource (grep over the
projects in `Work/`): the library's own tests and cards are the only users.

### 17.2 The model

**A memory is a `Store` whose operations the library writes.** The resource says where (a
`store:` resource, sqlite or postgres), the declaration says what (its kinds, its id form, its
refresh rule), the library opens and writes the SQL.

```python
# src/assistant/memory.py
from operonx_agents.memory import Memory

MEMORY = Memory("memory", "What Ong remembers about the people; never the money.",
                resource="store:main",
                kinds=("alias", "habit", "preference", "plan", "constraint", "voice", "context"),
                id_length=12,            # the ids already in the prompt keep their form
                refresh_expires=True)    # the same thing told again takes the new expiry
```

| option | default (today's) | means |
|---|---|---|
| `resource=` | required | the `store:` resource it stands on |
| `kinds=` | `KINDS` (`preference`, `goal`, `fact`, `constraint`) | the kinds an item may have; `keep` refuses another |
| `id_length=` | 32 | an item's id is the first `id_length` hex digits of a uuid4 (8 to 32) |
| `refresh_expires=` | `False` | an item kept again (same owner, kind, folded text, active) is refreshed: `updated` and `confidence` (the larger) always; its `expires` too when true, else kept |
| `codec=` | none | as today: the text sealed at rest, with the item's id in `place` |

`Memory` is a subclass of `Store` that the library owns (the project subclasses nothing):
`kind="store"` in `_DECLARED`, `tables=("operonx_agents_memory",)`, and `schema=` its DDL, the
table and index of today (`store.py:230-243`), written so that both backends take it
(`double precision` in place of `real`: sqlite reads it with the same affinity; a postgres
`real` would cut a timestamp to 24 bits). An existing table is not touched (`create table if not
exists`): **the table's shape does not change and no row is rewritten.**

Names: `Memory`, `id_length`, `refresh_expires` are free (grep over `operonx`, `packages`);
`kinds=` is `memory_tools`' existing name. Nothing else is new.

### 17.3 Operations

Three operations, the kind's verbs, written by the library on each `Memory`. Each is a plain
`def` on the sync handle, so it runs inside a plain stacked operation on the same handle (the
handle refuses a sync operation inside an async one, 11.3). As every store operation: called
with keywords; in a `@graph` a node; elsewhere it runs on the handle open for the resource, else
on one of its own (a write in one transaction).

| operation | verb (store verb) | in | out |
|---|---|---|---|
| `MEMORY.recall` | `recall` (read) | `owner=None`, `query=None`, `key=None`, `limit=10` | `items` |
| `MEMORY.keep` | `keep` (write, not idempotent) | `item`, `owner=None`, `key=None` | `item` |
| `MEMORY.forget` | `forget` (write, idempotent) | `key`, `owner=None` | `done` |

- **`owner` is a scope.** Given, the operation sees only that owner's items (as today). `None`
  is every owner: `recall()` lists the whole memory, `keep(key=...)` and `forget(key=...)` find
  the item by its id alone. The agent tools always pass the run's owner (17.5).
- **recall**: the active items (no `expires`, or one in the future), newest first; with `key`
  that one item; with `query` those sharing folded words with it, the most shared first (as
  `search` today). `limit=None` gives all. An item is `MemoryItem.to_dict()`: `id`, `owner`,
  `kind`, `text`, `source`, `confidence`, `created`, `updated`, `expires`.
- **keep**, no `key`: a new item, `{kind, text}` and optionally `owner`, `source`, `confidence`
  (1.0), `expires`. Its owner is `item["owner"]`, else `owner`; none is refused. The same kind and
  folded text already kept for that owner and active is that item, refreshed (17.2). **It gives
  the item back, with its id.** With `key`: the item of that id (in `owner`'s scope) changed: any
  of `text`, `kind`, `owner` (**the owner can change**), `source`, `confidence`, `expires` given
  in `item`; `updated` is now. It gives the item, or `None` when no item has that id.
- **forget**: deletes the item of that id (in `owner`'s scope); `done` says it was there.
- A kind outside `kinds=`, an empty kind or text: `ValueError` (failure type `invalid`).
- **Backends.** The SQL is the library's, sent with `?` on a `sqlite3.Connection` and `%s` on a
  psycopg connection; rows are read by position (sqlite's `Row` and psycopg's tuple both). Any
  other handle (a redis store) is refused at the first operation: "a memory stands on a sqlite or
  postgres store". The duplicate check and the insert are one transaction (the write's handle).

**Node.** In a graph, `MEMORY.recall(owner=who)` is a `MemoryOp`: a `StoreOp` whose kind is
`memory` and whose verb is `recall` / `keep` / `forget`; resource the store's, `stores` the
memory. Its policies are a store operation's (11.2): `keep` is never retried; `recall` may take
`retry=` and `cache=`. It runs in a worker thread. The ports come from the operation; the class
keeps `static_ports(verb)` for `operonx blocks --json`.

**Stacking.** A project operation that reads the memory's rows with other stores marks it as it
marks any store: `@MEMORY.reads @LEDGER.reads def household(db, use)`. Inside it,
`MEMORY.recall(...)` runs on that handle; in a write, `MEMORY.keep(...)` is in that transaction.

**Store hook.** The one change in `operonx/stores.py`: `Store._operation` takes the node's maker
(`node=`), `StoreOp` by default, so `Memory` gives `MemoryOp` for its own three operations. The
handles, the schema run, `_also` and `touched_by` are not changed.

### 17.4 What is removed (no deprecation)

- `MemoryConfig`, `create_memory`, `register`, the `memory:` resource category and its
  `operonx.resources` entry point: a memory names its `store:` resource itself.
- `MemoryStore` (the protocol), `SQLiteMemoryStore`, `InMemoryMemoryStore`, `search`, and the
  `get` / `items` / `update` / `delete` / `clear` / `purge` methods: the three operations replace
  them. `clear` and `purge` had no caller; an expired item is not read and stays in the table.
- `MemoryOp.of(resource="memory:...", verb=...)` and `MemoryOp(resource=...)`: the node is made
  by the operation.
- `keep`'s output `done` (it gives `item`).
- `operonx_agents/_storage.SQLite` stays: the sessions and state stores use it.

### 17.5 The agent tools

`memory_tools(memory, *, owner, kinds=None, max_chars=200, check=None, expires=None,
confirm=False, limit=15)`: the first argument is the `Memory` (was a `MemoryStore`); `kinds=None`
means the memory's kinds, and a `kinds=` that names one the memory does not have is refused when
the tools are made. The tools call the operations in a worker thread (`asyncio.to_thread`, the
run's context copied), always with `owner=owner(ctx)`, so a model still cannot reach another
owner's items.

**What a model and a person see does not change**: the tools' names (`recall`, `remember`,
`forget`), arguments, results (`{id, kind, text}`, `"forgotten"`), approvals, verification, and
errors are as today; the description of `remember` is built from the kinds, and with the default
four it is today's text word for word. **What an author changes:** the memory is declared
(`Memory("assistant", resource="store:main")`) and passed in place of
`SQLiteMemoryStore(path)` / `InMemoryMemoryStore()`; a test gives it a sqlite store on a
temporary file. The ids of new items are 32 hex digits, as today.

### 17.6 IR, lint, cards, contract

- **IR.** A memory node has `kind` `MemoryOp`, `block_kind` `memory`, `verb` `recall` / `keep` /
  `forget`, `resource` the store's, and its `operation` (`stores: ["memory"]`, the verb, the
  table), as a store node: `extract.py:641` takes `memory` beside `store` and `session`. Its
  threads come from the operation's marks (`touched_by`), so the memory is a reader or writer
  target like any store. The stores list gives a memory `kind: "memory"` (from
  `Store.block_kind`, `"store"` for any other, `declared()`), so the picture draws it as a memory
  on its resource.
- **Kinds.** `memory`: `resource_category="store"`, `built_on=("store",)`. A composite whose
  resource is the one it is built on takes no `on:`: lint B8 skips it (else every `store:`
  resource would be asked for `on:`).
- **Lint.** `Memory(` is read as a store declaration (B3: its resource is declared; its marked
  operations counted). B7 tells a `store` named like a memory to be declared
  `Memory(name, resource="store:<name>")` (`operonx_agents.memory`), and never flags a `Memory`.
- **Cards and contract.** `operonx/know/cards/memory.md` (config: only `store:main`; example:
  `Memory` and its nodes), the agent card's memory line, `V2_BLOCK_CONTRACTS.md` `memory` (resource,
  in, out, declared, from 1.57) and §1.5's composite rule (a composite declared in code on its
  base resource names that resource), the package README/CHANGELOG.

### 17.7 Tests (library)

`packages/operonx-agents/tests/test_memory.py` (the operations and the tools, on a real sqlite
file) and `test_memory_op.py` (the node), beside them `tests/internal/providers/test_store_op.py`
for the hook:

| proof | |
|---|---|
| keep gives the item with its id; the same text twice is one item, refreshed; the expiry kept by default, renewed with `refresh_expires=True` | |
| `id_length=12` gives 12-hex ids; ids already in the table (any length) are read | |
| a kind outside `kinds=` is refused; the default four pass | |
| recall over every owner and over one; `key`; `query` ranking; `limit=None`; an expired item is not given | |
| keep with `key` changes the owner; forget in another owner's scope does nothing | |
| a `Memory` and a `Store` on one file: a write of both in one operation is one transaction (a raise keeps neither), and a stacked read sees both | |
| a read on a new file is empty (the schema ran) | |
| the SQL on a postgres-like handle uses `%s`; a handle that is neither is refused | |
| a table made by the old DDL (`real` columns, rows with 12-hex ids) is read and written as it is | |
| in a graph: kind `memory`, verb, ports, IR `operation`; keep not retried | |
| the tools: names, arguments, descriptions as today with the default kinds; owner scoping; `kinds=` outside the memory refused | |
| the agent block test (`test_agent_block.py`) on `Memory` | |
| lint: B7 on a memory-named `Store`, not on `Memory`; B8 not on a `store:` resource | |

### 17.8 mr-finance after

- `src/assistant/memory.py`: `MEMORY = Memory(...)` as in 17.2; the SQL of `items`, `add`,
  `change`, `delete` goes. Left: `_item` (the library's item as the page and the prompt read it:
  `about`, `said`, `refers_to`), plain helpers over the operations (no SQL, no mark), `profile`,
  and `TURN_STORE` (its own table, its own SQL; not a memory).
- The nine stacked operations keep `@memory.MEMORY.reads` and call `MEMORY.recall(limit=None)`
  inside, on the same handle; `keep_answer` keeps `@EXCHANGES.writes @MEMORY.writes` and calls
  `MEMORY.forget` / `MEMORY.keep` inside: one transaction with the exchange, as today.
- The three routes become `memory` blocks:

| route | nodes |
|---|---|
| `show_memory_flow` | `MEMORY.recall(limit=None)` (memory · recall) → `shown` (the items as the page reads them, the seven types from the ontology, `left_out`) |
| `forget_flow` | `MEMORY.forget(key=id)` (memory · forget) → `forgotten` (400 "Ong không nhớ điều này" when nothing was there) |
| `save_memory_flow` | `judged` (store read: the ontology's `remember` rules, 400 when they refuse; the item to keep and its expiry from `now`) → `MEMORY.keep(...)` (memory · keep) → `saved` (400 when the id names no item) |

- Unchanged outside: the routes, their bodies and answers, the 12-hex ids, the table and every
  row, the ontology's SQL on the table (`src/_ontology/memory/types.yaml:26`), the prompt.
- Proof: `tests/test_memory.py`, `test_marks.py`, `test_exchanges.py`, then the whole suite (252
  passed, the one old failure); a test that the declared kinds are the ontology's `MemoryType`
  ids; the real data file untouched.

### 17.9 Built (library, branch `v2-step9f-memory`)

As written, with these differences found in the code:

- `touched_by` did not follow `MEMORY.recall(...)`: a call read off a `Store` object was not a
  module, a class or a function. It now follows the attributes read off a store that are its
  operations, so a project helper that calls the memory draws its thread.
- A `keep` of a kind outside `kinds=` raises `ValueError`, which `failure_type` reads as
  `internal`, not `invalid` as 17.3 says: only the parser's and validator's own errors are
  `invalid`, and making every `ValueError` one is wider than this section. Left as it is.
- The tests: `packages/operonx-agents/tests/test_memory.py` (the operations, the options, one
  transaction with a `Store`, a stacked read, the old table's rows, the codec, the postgres
  paramstyle, the tools), `test_memory_op.py` (the node, the IR, the picture's `kind`),
  `test_agent_block.py` (Ong on `Memory`), lint `test_blocks.py` (B7, B8). The card's example runs
  in `tests/internal/know/test_know_cards.py`.
- The docs: `CHANGELOG.md`, the agents guide (`operonx_agents/guide/01-agents.md`), the memory
  card, the contract; the examples of a bare `on:` key (`docs/contracts/ir.md`,
  `V2_BLOCKS_PLAN.md`, `tests/internal/ir/test_extract.py`) are a `notify` now.
- mr-finance (17.8, `ba15ae2` on `operonx-v2`): as written. `MEMORY = Memory(...)` with the
  seven kinds, `id_length=12`, `refresh_expires=True`; its SQL is gone (`memory.py` 60 lines
  fewer); `items`, `add`, `delete` are plain helpers over the operations; the nine stacked
  operations and `keep_answer` unchanged but for the calls. The routes: `show_memory_flow`
  store · read (1 node) → memory · recall, transform; `forget_flow` store · write → memory ·
  forget, transform; `save_memory_flow` store · write → store · read (`judged_item`, the
  ontology's rules), memory · keep, transform. A row written by the old SQL (12-hex id) is read,
  refreshed and forgotten as it is (a test). Its suite: 259 passed (257 and two new), the one
  old failure; the real data file unchanged.

## 18. The rebuild measurement (part of step 11; the owner's, 2026-12-17)

Step 11 measures 30 changes to projects that exist (`V2_BLOCKS_PLAN.md`, "How it is measured").
This adds a second measurement, of building from nothing: the same requirements document given to
two fresh agents, one on 1.x and one on 2.0, to see whether 2.0 with its knowledge (`operonx know`)
makes the work cheaper. If it does not, the work stops there, the cause is found and fixed, and
the run starts again from the beginning in new sessions.

### 18.1 The arms

| Arm | Library | Knowledge given | Runs |
|---|---|---|---|
| A | operonx 1.57 (the release) | its guide and `AGENTS.md` template | every round |
| B | operonx 2.0 (the branch) | the map, the cards and recipes through `operonx know` | every round |
| C | none: plain Python | nothing | once per requirements document, as a cross-check |

Same model (Sonnet), same requirements document, same grader. Each arm is a new session in its
own folder outside `Work/`, holding only the document, the given assets and its library. An arm
does not read the other arms, the existing projects or this plan; its transcript is checked for
that after the run, and a run that did is thrown away.

### 18.2 The projects, in this order

| # | Project | Why | What it tells |
|---|---|---|---|
| 1 | qc-snatcher | large; the cards and several library features were written while moving it | the ceiling: if 2.0 does not win here, on the work it was shaped for, stop and fix before anything else |
| 2 | qc-analyze (about 1,600 lines, on `hush` today, never used to write a card) | unseen | the honest number, the one the release is decided on |

The document is written from the project's 1.x behaviour and holds no code: what goes in, what
comes out, the outside services, the rules for failures (retry, timeout, a model answer that
cannot be parsed, a store that is down), and the given assets (prompts, knowledge files, recorded
model answers). Arm C is only fair if the grader checks those failure rules.

### 18.3 Milestones and the stop rule

The document is cut into 4 to 6 milestones, each with its own hidden grader (black-box tests the
agents never see, run by the harness on what the agent built). After each milestone, for A and B:
input tokens, output tokens, turns, wall time, grader tests passed.

- **Stop** at the first milestone where B is not clearly ahead of A: B's cumulative input tokens
  above 80 % of A's, or B's grader result below A's. Read both transcripts for where B spent
  (what it looked up, what it read instead of the cards, where it went wrong and came back),
  change the cards, recipes or library, and start again from milestone 1, new sessions, both arms.
- **Pass** for a project: every milestone done, B's input tokens at most half of A's, B's grader
  result not below A's (the bar of `V2_BLOCKS_PLAN.md`).
- Every round is recorded here: the numbers per milestone, the cause found, what was changed.

**The bars above are the least, not the aim (the owner, 2026-12-17: "not that 80 % is fine;
optimise it to the last hair").** The aim is the lowest cost B can reach. So every round, also
one that passes, ends with a breakdown of where B's tokens went, read from its transcript:
reading knowledge (the map, cards, recipes, by name), reading library source or site-packages
(each such read is a gap in the knowledge), reading its own files again, writing code, running
tests, and the turns spent on a mistake before it was put right (with the mistake). Each kind of
waste gets a fix (a card line, a recipe, an error message that names the fix, a library
default, a scaffold) and the round is run again in new sessions. The rounds end when a round
finds no waste worth a fix, or two rounds in a row gain under 5 %; the owner decides then.

### 18.4 The kit (built before the first run, kept outside this repository)

This repository is public and the kits hold the projects' prompts, knowledge files and recorded
answers, so they live in a local repository of their own, `Work/operonx-rebuild-bench/`, never
pushed. `<project>/`: the requirements document, the assets, the milestones, the hidden
grader, and the harness that starts an arm in a new headless session, feeds it one milestone at
a time, runs the grader and writes the numbers. The harness reads token counts from the
session's own usage report, not from an estimate. Arm B gets the library as a built wheel, so
it sees what a user of 2.0 sees and nothing of the source tree.

### 18.5 The model ladder (the owner, 2026-12-17)

The owner may move day-to-day work to simpler models once operonx is structured well enough, and
keep the strong model for what needs it. So the measurement also answers: how much does the
result change with the model?

- **When:** not during the tuning rounds (they run on Sonnet, to keep a round cheap). Once B has
  stopped improving on a project, the same document is run once per model: Haiku, Sonnet, Opus,
  for B; and for A on Haiku and Opus too, so the two libraries can be compared at each rung.
- **Numbers, per milestone and model:** grader tests passed, input and output tokens, turns, wall
  time, cost, and the analyzer's breakdown.
- **What is read from it:**
  1. the gap between the weakest and the strongest model, on 2.0 and on 1.x: the claim to test is
     that 2.0's structure and knowledge make that gap smaller;
  2. per milestone, the cheapest model that passes. Each milestone is tagged with the kind of
     work it is (a store and its operations, a model call with a fallback, a job over a list, an
     error rule, a report, wiring several of them), so the table reads by kind of work;
  3. where a weaker model fails: each failure is read like waste in 18.3. A fix that lets the
     weaker model pass (a recipe, a clearer error, a scaffold) counts as much as saved tokens.
- **The router is not built here.** A router that sends a piece of work to the cheapest model
  able to do it needs exactly table 2 and a way to tell the kind of work beforehand. This
  section collects the table; the router is its own plan, after 2.0, with the owner.

### 18.6 Rounds

None yet.

### 18.7 What round r2 changed in the library

Round r2 (qc-snatcher, milestone 1) found B reading the library's source 22 times and
writing workarounds for gaps in the library. Each gap was fixed in the library, by design:

- **P1, one walk of an error's causes.** `TRANSIENT` now reads an error through its
  `__cause__` chain the way `failure_type` does, with one shared walk (`policy._chain`),
  also used for the retried mark and `Retry-After`. An `EmbeddingError` raised from a 503
  is retried; one wrapping an error an inner layer already retried is not retried again.
- **P2, embedders honour the resource.** vllm, tei, openai and azure read `timeout:`,
  `retry:` and `embed_batch_size` as triton does (`RemoteEmbedder`): each batch under the
  declared retry, `TRANSIENT` only; the openai client's own retries are off (`max_retries=0`).
  Default: `timeout: 30` per request, 3 attempts, the whole list in one request.
- **P3, `${VAR}` numbers.** A substituted `retry:` value is read as its `Retry` field's
  type; a value that is not fails as `ResourceConfigError` (a `KeyError`, failure type
  `invalid`) naming the resource and the field, one `field: why (got value)` line each.
- **P4, a command-line program.** No new kind: an `operonx.toml` with `[project] name` and
  no `app` is a command-line program. `operonx check` runs lint and the tests and says there
  is nothing to build or serve. A root `.py` ending in `if __name__ == "__main__":` is its
  entry file: the root may hold it (C16) and it may print (C8). A store at an option's path
  stays `hub.register(StoreConfig(path=...), persist=False)`; settings and numbers come from
  `${VAR}` in `resources.yaml`, never `os.environ` in code.
- **P5, a store replaced as a whole.** `@STORE.writes(replace=True)` empties the store's
  `tables=` in the write's own transaction (sqlite `BEGIN IMMEDIATE`, postgres
  `conn.transaction()`) before the function writes the new rows: all or nothing, readers
  see the old rows until the commit. It is idempotent; redis, with no transaction, refuses it.
- **P6, a reference read from the code.** `operonx know <Name>` answers any public name
  (`operonx`, `operonx.app`, `operonx.providers.ops`, `operonx.stores`, `operonx.testing`,
  `StoreConfig`; `Store.writes` for a member) with its signature, first docstring line and
  a line per parameter; `operonx know resource <category>[:<api_type>]` lists every
  resources.yaml field with type, default and one line. Read when asked, so it cannot go
  stale; each answer at most 450 tokens; a card of the same name wins, with only the
  parameters it does not name added. The map's first line: ask, do not read the source.

The embed card and the failure, store and command-line recipes show these forms.

### 18.8 Rounds so far, and the next fix: generated code

Milestone 1 (store), Sonnet, input tokens (input + cache read + cache write), 16 tests each:

| round | A (1.57) | B (2.0) | B/A | what it showed |
|---|---|---|---|---|
| r1 | 0.31M | 0.51M | 162 % | void: neither arm used the library (plain sqlite3/urllib). The kit now says A and B must build on operonx and checks it |
| r2 | 3.69M | 3.79M | 103 % | no saving: B read library source 22 times. Causes and fixes in 18.7 |
| r3 | 3.54M | 1.07M | 30 % | after 18.7 and the kit's fixes (a helper that runs the fake services, more shell forms allowed): 1 source read |
| r4 | 1.98M | 0.63M | 32 % | after 18.9's knowledge fixes: 20 calls, 1 source read; M2 and M3 below |

Still wasted by B in r3: two recovery episodes (about 0.42M: a refused `export` form, a trial run),
seven knowledge reads carried through every later call (about 0.32M), and it is still above plain
Python (0.3-0.5M in r1). Writing code is not the cost: B's whole output was 10k tokens; the cost is
the number of model calls, each of which reads the whole context again.

How the work goes on: trial and error by rounds. Each round ends with the breakdown, ideas are
collected freely, the ones that the numbers support are built, and the next round starts from
milestone 1 in new sessions. A fix that does not show in the next round is taken out again.

The next fix to try after r3's milestones are through (owner's idea): **generate, do not rewrite.**
The agent writes a short configuration and a script that ships with the library writes the code that
follows a template, so that the repeated parts cost one call and come out right the first time:

- the project's frame (`operonx.toml`, `resources.yaml`, the entry file of a command-line program, tests folder);
- a resource (embedding, llm, http, store) with its `retry:` and `timeout:`;
- a store class with its reads and writes, from a list of tables and columns;
- a graph that wires ops the library already defines, from a list of steps;
- a job over a list, with concurrency and resume.

A custom op gets only its shell (signature and ports); its body is the agent's. Before building:
see what `operonx init` and its templates already cover, and take from r3's M2-M6 which parts
repeat most. Measured by round r4: fewer model calls at no lower pass rate.

**Round r4 (2026-12-17), M1 to M3.** Input tokens and grader tests; it stopped at M3 (B passed fewer):

| M | A (1.57) | B (2.0) | B/A, cumulative |
|---|---|---|---|
| 1 store | 1.98M, 16/16 | 0.63M, 16/16 | 32 % |
| 2 model call | 3.47M, 26/26 | 2.27M, 26/26 | 53 % |
| 3 wiring | 0.88M, 71/71 | 2.00M, 68/71 | 77 %, stop |

M3 by phase (calls / input; the plan's phases, a call under the first that fits):

| phase | A M3 | B M3 |
|---|---|---|
| orient, requirements, own code, reading outputs | 10 / 0.23M | 13 / 0.58M |
| knowledge | 0 | 6 / 0.25M |
| library source | 1 / 0.04M | 1 / 0.04M |
| write | 5 / 0.23M | 6 / 0.29M |
| run | 5 / 0.27M | 3 / 0.20M |
| fix after a run | 0 | 6 / 0.40M |
| lint, finish | 2 / 0.11M | 3 / 0.24M |
| all; context first-last | 23 / 0.88M; 8k-57k | 38 / 2.00M; 8k-80k |

Why. Both wrote as much (A +294 lines in 3 files, 13 edits; B +313 lines in 3 files, 26 edits). A's
1.57 code is seven coarse `@op` stages passing one `state` dict, the model called from plain helpers:
M3 added three stages in that mould and its first run was right. B's graph is 40 typed blocks, and its
wiring mistakes showed only when the batch ran (18 calls, 1.17M from the first run to the end): a yes
`Verdict` whose result was a dict built at run time (a raw "not found in schema"; B split two checks
into a check and a transform each), an `on_error` handler read through a declared cell, as the
unordered-read message offered (it builds, but when soften fails nothing after it runs: still latent in
B's code), `python` for `.venv/Scripts/python`, a refused heredoc and loop, the fault option the
milestone misnamed. `operonx check` builds no graph of a command-line program, so nothing caught them
earlier. The 3 failures are BRD readings, not the library: the evidence turns taken in the scanner's
order (6.3) and the severity table read as "severity and category" (5.8, two tests); A read both right,
the BRD now says them plainly. So 2.0 is not more code here; it is more blocks to wire, checked late.

M2's waste (B, 2.27M), largest first: 13 knowledge reads carried through the rest (0.51M; needed: the
llm, job and command-line pages, branch, check, failure, a resource; the map and `--list` only to find
them; `LLMOp` and a second `check` repeat a page; `Validators` four times, the source once, for "a
missing `violation` is unparsed", which no page said); the whole BRD read (0.45M, the milestone names
under half); per-model usage for the run record (3 calls, a job records usage by kind only: B read
`app/jobs/record.py` and threaded usage through every block by hand); 3 refused shell forms (0.17M:
the analyzer's 6-turn episode counts the fault runs after it, whose output says "Error").

Changed for r5: the library names the handler edge for a handler's value (b848bed4), a yes result
holding keys the check does not name says how to name them (c3d4c5e6), a block of a kind with a resource
never logs "Slow op" (da6942e6); one task page, `operonx know run a case through model stages`, for the
whole shape (gates, a stage that ends or goes on with a value, a required key, re-ask, fallback, a
failure only recorded, also in a branch), the check, failure and llm pages answer the questions above
(00521101); the kit: the two BRD sentences, the milestone's fault option, a fault's call id cut to its
start, heredocs, loops and `$(...)` named as refused, B's `AGENTS.md` (task pages first, own code read
once, one input before the batch). Expected: B M1 0.55M, M2 1.5M, M3 1.0M at 71/71, about 50 % of A.
Designed, not built: `operonx check` builds a command-line program's graphs; usage by model in a job's
record beside `by_kind`; a handled failure logged in one line, not a traceback; the fake's decider and
primary fingerprints holding the context, so a wrongly filled prompt gets the 404 the milestone promises.
The generator (18.9) would have taken the wiring mistakes, not the BRD readings or the usage threading;
it waits for r5 to show what wiring still costs after the fixes above.

Built since, before r5: `operonx check` and `lint --build` build a command-line program's graphs (its
entry file imported, never run, and `src/`), each wiring error one line at `path:line` with the fix; M3's
two are refused when the graph builds: a yes `Verdict` whose result is built at run time, a cell only an
`on_error` handler writes read where the handled block's failure never reaches (80489425). A job's record
keeps `by_model` beside `by_kind` (572720ce); a handled failure logs one line, not a traceback (10dfa114).

**Round r5 (2026-12-17), M1 to M6, all tests passed in both arms.** B clean from M1; A's M1-M3 are
r4's, its M4-M6 run in r5 from its r4 snapshot. Input tokens:

| M | A (1.57) | B (2.0) | B/A |
|---|---|---|---|
| 1 store | 1.98M | 0.71M | 36 % |
| 2 model call | 3.47M | 1.06M | 31 % |
| 3 wiring | 0.88M | 0.76M | 87 % |
| 4 error rules | 0.98M | 1.33M | 135 % |
| 5 job | 0.45M | 0.60M | 133 % |
| 6 report | 0.36M | 0.11M | 29 % |
| all | 8.15M | 4.58M | 56 % |

M4 and M5 by phase (calls / input):

| phase | A M4 | B M4 | A M5 | B M5 |
|---|---|---|---|---|
| orient, requirements, own code | 4 / 0.14M | 5 / 0.22M | 5 / 0.11M | 5 / 0.10M |
| knowledge | 1 / 0.01M | 4 / 0.16M | 1 / 0.01M | 4 / 0.08M |
| library source | 0 | 4 / 0.21M | 4 / 0.12M | 5 / 0.13M |
| write | 0 | 0 | 2 / 0.07M | 1 / 0.02M |
| run, test | 12 / 0.62M | 11 / 0.51M | 2 / 0.06M | 5 / 0.14M |
| fix after a run | 3 / 0.15M | 3 / 0.17M | 0 | 2 / 0.06M |
| lint, finish | 1 / 0.06M | 1 / 0.06M | 2 / 0.08M | 2 / 0.07M |
| all; context first-last | 21 / 0.98M; 8k-61k | 28 / 1.33M; 8k-64k | 16 / 0.45M; 8k-39k | 24 / 0.60M; 8k-34k |

Why B was dearer in M4 and M5, largest first:

1. **The embedding service's usage, not counted by the library (about 0.75M).** BRD 11.3 wants it in
   `_run.json`; the embedders dropped the usage the server sent and a job's record had none. M4 calls
   10-18 (0.5M, work M5 asked for, found in the whole BRD): `know JobOp` twice, `know EmbeddingOp`,
   `record.py`, `embedding.py`, `vllm.py`; M5 calls 6-15 (0.27M): a free-text `know` that found
   nothing, the job page, the embed card, five source reads, then a patch of vllm's
   `EmbeddingResponse.embeddings` that counts each reply. A counted it cheaply in its own wrapper.
   A library gap: fixed (6eec1cac).
2. **The whole BRD read in the first call, beside `AGENTS.md`** (M4 0.19M carried, about 0.14M more
   than BRD 9 and 10; M1-M3 and M6 the same; only M5 read sections). The habit was in `AGENTS.md`,
   read in the same call: too late. Both arms pay it; the kit now says to read `AGENTS.md` first.
3. **`with_fake.py --help` printed only its usage line** (M4: 2 calls and 3k tokens of the kit's
   source carried, about 0.1M; M1 about 0.08M). A kit bug; both arms paid it.
4. **A failed item's error read `embed:   text_count: 1`**, the recorded traceback's last line (a
   context line of the op error); B rewrote the error text in its own code. Fixed (1deafbe6).
5. Any agent pays: the fault matrix runs (11-12 calls in both arms), the own code read once (6-8k
   tokens), one refused shell form (`echo >`, both arms).

`operonx check`: in M1-M3 and M5 every check FAILed on the kit's own `print` in
`assets/fake_services.py` (noise; the kit now marks it `allow[C8]`); in M3 the build caught one
wiring error before a run; in M4 B never ran it; nothing caught the patch of a library class.

M1, B 0.71M against plain Python's 0.31M (r1, 10 calls: read, probe, write one file and a test, run
it). B's 21 calls: the providers extra not installed (3 calls: `know resource embed:vllm` refused,
an import probe, `uv add`, the resource page again, about 0.1M); `know --list` and two pages that
repeat a card (`Store`, `EmbeddingOp`), about 0.06M; `stored_version()["value"]`, a direct call
read as a graph's output (2 calls, 0.08M); the kit's help (2 calls); five manual fault runs where
plain Python wrote one pytest file. Library and knowledge can remove about 0.2M; the rest is
manual verification and multi-file layout, any agent's.

Changed for r6: the error's own line with its cause (1deafbe6); an embed block's `usage` (the
service's `prompt_tokens`, `requests`) in `by_kind["embed"]` and `by_model`, kept by a failed block
too (6eec1cac); `operonx know` with words no title holds finds the page whose `also` words hold them,
the job, embed, store and command-line pages answer r5's questions (d6930b40); the kit: `AGENTS.md`
first, BRD by sections, `with_fake.py --help`, no false lint FAIL. Expected: B M1 0.5M, M2 0.95M, M3
0.65M, M4 0.75M, M5 0.35M, M6 0.1M, about 3.3M, 40 % of A. Designed, not built: a lint rule that
refuses assigning to an operonx class's attribute (a patch of the library), naming `operonx know`;
a job item's failure under `on_error="skip"` logged in one line, its traceback in the trace only.

### 18.9 Generate, do not rewrite: the design (built: 18.10)

**Round r3, milestone 2** (a model call: gates, kid check, scanner, retry and re-ask). B 3.83M, A 3.79M
(101 %), 54 calls, 26/26 each. Where B's tokens went, read from its transcript (a call's own context
plus what it adds to every later call):

| cause | tokens | the question, and why `operonx know` did not settle it |
|---|---|---|
| the SDK's own retries | 0.67M | a 503 sent 3 times per declared attempt: the llm clients kept the openai SDK's `max_retries=2` (embedders were fixed in P2). B read the provider source 4 times and patched `openai.AsyncOpenAI.__init__` (the `import openai` the harness caught). A library bug, fixed |
| the job's API and its result | 0.55M + 0.6M | `operonx know JobOp` answered `JobOp(name, *, steps=None, **kwargs)`: 5 source reads; then 9 calls on an item's key field, a `None` output reaching a check as Python's "missing positional argument", and a check `result` wrapped twice |
| probing LLMOp | 0.45M | three probe scripts: what a `messages` call returns, how to go on after a failed call. `operonx know llm` showed none of `max_retries` (the re-ask), `retry_hint`, `fallback`, `parser`, the `prompt={"system", "user"}` form or `usage`; B rebuilt the re-ask from two LLMOps (85 lines) |
| knowledge carried | 0.9M | 15k tokens of pages (map, cli, llm, job, failure, branch twice, check, transform, session, declare, two resources, `--list` twice) through 45 calls; about half not needed for the task |
| the whole BRD | 0.62M | 11.5k tokens through 53 calls; the milestone names under half of it |
| `with_fake.py -- .venv/Scripts/python` | 0.16M | a kit bug: on Python 3.11 the relative program was not found (also 0.23M in M1) |

Both arms by phase (model calls / input tokens; a call is put under the first of: library source,
knowledge, writing, running, reading):

| phase | A M1 | B M1 | A M2 | B M2 |
|---|---|---|---|---|
| orient, requirements, own code | 8 / 0.36M | 3 / 0.05M | 7 / 0.45M | 3 / 0.11M |
| knowledge (guide, `operonx know`) | 3 / 0.13M | 6 / 0.18M | 3 / 0.15M | 4 / 0.13M |
| library source | 11 / 0.66M | 0 | 11 / 0.67M | 11 / 0.74M |
| write | 4 / 0.32M | 2 / 0.08M | 7 / 0.36M | 10 / 0.62M |
| run and test | 16 / 1.51M | 10 / 0.44M | 19 / 1.25M | 14 / 1.09M |
| fix after a run | 4 / 0.44M | 3 / 0.15M | 7 / 0.62M | 8 / 0.71M |
| lint, finish | 1 / 0.12M | 3 / 0.15M | 3 / 0.30M | 4 / 0.43M |
| all; context at the first and last call | 47 / 3.54M; 8k-116k | 27 / 1.07M; 8k-52k | 57 / 3.79M; 8k-99k | 54 / 3.83M; 8k-107k |

In M1 the cards answered B's questions (the store, the embedding resource, its retry: what r2 fixed),
so B read no source, wrote once and kept its context at half of A's. In M2 B's questions (the model
call's retry, re-ask and answer form, the job's API and result, going on after a failure) were not
on the pages it read, and one was a library bug: B read the source as often as A (11 calls each) and
debugged as long. The milestone is also larger (26 tests, a fault matrix), so the context passes
100k and each extra call costs twice what it did in M1. Plain Python did M1 in 10 calls, 0.31M (r1);
a plain M2 would take about 20-25 calls, 0.8-1.3M. Of B's 3.83M, about 2M is what the library and
its knowledge can remove, about 0.5M habits and the kit, and about 1.2M what any agent pays.

What remained wasted in r3's M1 (1.07M): the same kit bug and a refused `export` line (0.23M), the
providers extra missing behind "no resource category 'embed'" (0.08M), the BRD (0.29M carried, a fifth
of it needed), and knowledge
pages it did not need (llm, declare the project, three resource lookups: about 0.1M).

Changed for r4: the llm clients retry nothing themselves; a block whose input got no value names it
and the fix; `operonx know <kind>` adds its block class's options; a class handing `**kwargs` to a base
shows the base's parameters (`JobOp` -> `Job`); a missing extra names its install; the llm card and
the llm, job, check, failure and command-line recipes answer each question above on the page B read;
the kit's `with_fake.py` starts the venv's python, and B's `AGENTS.md` says to read a long document by
its sections. Expected from these alone: B's M1 about 0.5M (15 % of A), M2 about 1.3M (35 %).

**What generation would take over.** What is there today:

- `operonx init` makes a service project (templates hello, chat, agent: `app/`, a root `@operon`,
  `src/_shared/config.py` reading the environment). It has no command-line program, no store and no
  resource with `retry:` or `timeout:`, and its `AGENTS.md` still speaks 1.x ("ops", "no Python `if`",
  "config.py is the only file that reads the environment", against P4).
- `operonx add route|job|llm|page` writes only into such a project (it refuses one without a root
  `@operon`) and in 1.x forms (`@op`, `ask["error"]`, a resource without retry).

Neither covers what B wrote. B's r3 code (M1 and M2), 911 lines:

| part | lines | templated |
|---|---|---|
| `operonx.toml`, `resources.yaml` (4 resources, each `timeout:` and `retry:` from `${QC_*}`), `.env.example` | 65 | all |
| the entry file: imports, argparse for 3 commands, `bootstrap()` and the store option, running a graph or a job and turning its failure into an exit status | 145 of 292 | half; the rest reads the corpus file, lists the input, writes the run record |
| the store: declaration, schema, a write that replaces all, two reads | 25 of 62 | the shells and the SQL that follows from the columns |
| 5 graphs wiring EmbeddingOp, store operations, LLMOp, checks | 45 | all: wiring |
| 10 transforms and checks, 25 helpers | 25 of 330 | the signatures, docstrings and outputs; the bodies are the project's |
| library features rebuilt by hand (the SDK patch, the re-ask, the `{place}` filler) | 123 | none: removed by this round's knowledge fixes |

About 300 lines (a third), some 12k of B's 48k output tokens, follow a template. Output is not the cost; calls
are. Of B's 81 calls, 24 went to the templated parts: 9 to read their pages (map, cli, store, declare
the project, resources, JobOp, the job recipe) and 15 to write and correct them (resources twice,
`.env.example` after lint, the command wiring, the job's key and result shape, the providers extra).

**The command: `operonx gen`**, reading `gen.yaml` at the project root (neither name exists today).
One spec and one command, not a series of `operonx add` calls: each `add` is a call of its own and
does not see the others, a spec is written once (one Write), run once (one Bash), and changed the same
way. `operonx add` is rewritten on the same generator (it adds a section to `gen.yaml` and runs it);
its 1.x forms go.

```yaml file=gen.yaml
project: qcscore
program: qc.py                       # a command-line program; `app: main` makes a service instead
env: QC                              # ${QC_...} names; each has its default here
retry: {max_attempts: QC_MAX_ATTEMPTS=3, initial: QC_RETRY_BASE_SECONDS=1, backoff: 2, jitter: false}
resources:
  store:main: {api_type: sqlite, path: data/store.db, option: --store}
  embed:bge: {api_type: vllm, url: QC_EMBED_URL|QC_MODEL_URL=http://127.0.0.1:8765, model: bge-m3, timeout: QC_EMBED_TIMEOUT_SECONDS=30}
  llm:flash: {api_type: vllm, url: QC_MODEL_URL, model: flash, timeout: QC_MODEL_TIMEOUT_SECONDS=60}
stores:
  corpus:
    resource: store:main
    tables:
      entries: {id: text, side: text, content: text, severity: text, description: text, vector: json}
      meta: {key: text key, value: text}
    writes: {rebuild: {replace: true, rows: entries}}
    reads: {side_entries: {from: entries, where: [side]}, version: {custom: true}}
graphs:
  ingest:
    in: [entries, corpus_version]
    steps:
      - texts: {transform: contents, entries: entries}          # custom: a shell in steps.py
      - emb: {embed: bge, texts: texts.texts}
      - w: {store: corpus.rebuild, entries: entries, vectors: emb.embeddings, version: corpus_version}
  score_call:
    in: [doc, stem, templates]
    steps:
      - prep: {transform: prepare, doc: doc, stem: stem, templates: templates}
      - gate: {check: gates, call_id: prep.call_id, gate: prep.gate}
      - kid: {llm: flash, prompt: prep.kid_prompt, transcript: prep.transcript,
              fields: ["result: dict"], parser: json, reask: 1, if: prep.small}
      - kg: {check: kid_gate, call_id: prep.call_id, kid: kid.result}
      - scanner: {llm: flash, prompt: prep.scanner_prompt, transcript: prep.transcript,
                  fields: ["result: dict"], parser: json, reask: 1}
      - sg: {check: scan_gate, call_id: prep.call_id, scan: scanner.result}
commands:
  ingest: {args: [--corpus=assets/knowledge/corpus.yaml, --check], graph: ingest, exit: {failed: 2}}
  score:
    args: [--input!, --output!, --corpus=assets/knowledge/corpus.yaml, --concurrency=4, --resume]
    job: {graph: score_call, items: hooks.score_items, key: stem, concurrency: --concurrency, resume: --resume}
    after: hooks.score_record
```

What it writes:

- `operonx.toml`, `resources.yaml` (each resource with `timeout:` and the shared `retry:`, every
  number as `${QC_X:default}`), `.env.example` (every name), `tests/conftest.py` with fake resources.
- The entry file: argparse from `commands:`, `bootstrap()`, the store registered at its option, each
  command running its graph (`ExecOp(..., errors="raise")`) or its job (`JobOp(...).run_sync(resume=...)`)
  with the exit statuses of `exit:`; what is the project's own (`hooks.score_items`, the record) is
  called by name.
- `src/<project>/store.py`: the `Store` with `tables=` and `schema=` from the columns; a write per
  `writes:` (`replace: true` is `@X.writes(replace=True)`, inserting the rows column by column); a read
  per `reads:` with its `select` from `from:` and `where:`; `custom: true` gets a shell.
- `src/<project>/graphs.py`: each graph from its steps, in their order: a library block with its options
  (`reask: 1` is `max_retries=1, retry_hint=False`; `fallback:`, `fields:`, `parser:`), a store
  operation, a custom transform or check by name, `if:` as a branch with its join, `on_error:` as a
  handler wired to the next step.
- `src/<project>/steps.py` and `hooks.py`, the project's own: a shell for each custom transform, check
  or hook not there yet: the signature from its ports, a one-line docstring, a body returning its
  outputs empty, so `operonx check` passes before a body is written.

**Generated and hand-written code side by side.** The generator owns whole files (`operonx.toml`,
`resources.yaml`, `.env.example`, the entry file, `store.py`, `graphs.py`), each starting with
`# generated by operonx gen from gen.yaml (<hash>): change the spec, not this file`, and rewrites them
whole. A file whose hash no longer matches was edited by hand: `operonx gen` refuses to overwrite it
and says to move the change into the spec or into an owned file, and lint names it. The project's own
code is only in `steps.py` and `hooks.py`, to which `gen` adds shells for new names and never changes
what is there (as `operonx add` does today). Generated code calls owned code by name; no edited regions
are merged.

**Lint-clean.** A test runs `operonx gen` on sample specs (this one, a service, a job over a queue),
then `operonx lint`, `ruff check`, `ruff format --check` and the graphs' build on what it wrote. The
output is deterministic (fixed order, sorted keys), so a second run changes nothing, and
`operonx check` runs `operonx gen --check` (the spec and the files agree).

**Knowledge.** One recipe, `operonx know gen` (the spec's fields, one example, under 450 tokens); the
map's "Start from the task" names it first; the cli, store and job recipes shrink to what the spec
does not say (the bodies).

**Expected saving.** M1: the spec, `operonx gen`, then the two custom reads and the corpus loading:
from 27 calls to about 15 (about 0.3M instead of 0.5M after this round's fixes). M2: the spec grows by
one graph and a command; the rest is prompts, gates and answer reading: from about 30 calls to about
22 (about 0.9M instead of 1.3M). Measured in round r4 or r5, after the knowledge fixes have been
measured alone: fewer calls at no lower pass rate, or it is taken out (18.8).

### 18.10 Generate, do not rewrite: what was built (branch `v2-gen`)

**The governing idea (the owner, 2026-12-17).** The spec is the map between the requirement and the
project; context is served by node, never in bulk. The library does only the deterministic part and
calls no model; an agent writes the map. Three roles:

1. `operonx gen --outline <file>` cuts the requirement into items with stable ids, one line each with
   its size in tokens: a heading's number (`4.2`), else a slug of its first words; the document's own
   title (its one `#` heading, first, unnumbered) is item `0`; any file also answers a line range
   (`L120-140`) and another file's item (`other.md:4.2`). An item whose own text passes 200 tokens is
   also cut into pieces, so a finer pointer exists: each paragraph, list item and table row is
   `<id>.p<n>` (`5.8.p3`), listed under its item with its lines and size; a piece's excerpt comes
   with its section's heading. **A requirement with no heading** (a ticket,
   an e-mail, plain text) is cut at blank lines into blocks of about 40 lines, each item `L<a>-<b>`;
   the spec points at line ranges, and coverage is counted line by line (a block whose every
   non-blank line some range covers is covered; else the uncovered lines are named).
2. **The mapper session** (once, a strong model) reads the requirement and `operonx gen --explain`
   only, and writes `gen.yaml` with `req:` pointers. No code.
3. **Node sessions** (fresh, a weaker model allowed) each read ONE packet, fill one node and run that
   node's test. A node that keeps failing goes to a stronger model: the router is future work, not
   built; the packet and `operonx gen --status --json` carry what it needs (the node's kind, its
   packet size, attempts, the last failure's line).

**The spec, `gen.yaml`** (its whole vocabulary is `operonx gen --explain`, 600 tokens, made from the
same table, `operonx/gen/schema.py`, as the checker):

```yaml file=gen.yaml
project: casescore
program: cases.py                                   # or `app: main`: a service
requirements: {file: REQUIREMENTS.md, ignore: [0, 13, 14]}
retry: {max_attempts: "${CASE_MAX_ATTEMPTS:3}", initial: 1, backoff: 2, jitter: false}
resources:
  store:main: {api_type: sqlite, path: data/store.db, option: --store, req: [4]}
  llm:fast: {api_type: vllm, base_url: "${CASE_MODEL_URL:http://127.0.0.1:8765}/v1", api_key: "${CASE_API_KEY:}", model: fast, req: [3.1]}
stores:
  examples: {resource: store:main, tables: {meta: {key: text key, value: text}}, req: [4.1],
             reads: {version: {custom: true, returns: str, req: [4.3]}}}
graphs:
  screen_case:
    in: {doc: dict, prompt: prompt}
    out: {result: dict}
    steps:
      - prep: {transform: prepare, in: {doc: doc}, out: {transcript: str, small: bool}, req: [5.1, 5.3]}
      - screen: {llm: fast, prompt: prompt, in: {transcript: prep.transcript}, if: prep.small,
                 fields: ["result.skip as skip: str"], parser: xml, reask: 1, req: [8.2]}
      - failed: {transform: screen_failed, handles: screen, out: {error: str}, req: [9.4]}
      - finish: {check: finish, in: {skip: screen.skip, error: failed.error}, out: {result: dict}, req: [5.5]}
commands:
  score: {args: {--input: path!, --concurrency: int=4, --resume: flag}, job: score, after: score_record, exit: {failed: 2}}
```

Step kinds: `transform`, `check` (yes/no and why; a no ends the graph with `result` unless
`ends: false`), `llm` (prompt, `fields`, `parser`, `reask`, `fallback`, `temperature`), `embed`,
`decide`, `http`, `store` (a store operation), `graph` (another graph of the spec). Any step: `in`
(`step.port`, a graph input, `=text`), `if` / `unless`, `handles: <step>` (its `failed`), `finally:
true` (after END), `default` when skipped. Jobs (`items` hook, `key`, `concurrency` n or `--opt`,
`resume`, a shared-`inputs` hook), commands (`args` as `type[(choices)][!][=default]`, `graph` |
`job` | `do`, `before`, `inputs`, `after`, `exit`, `modes` keyed by a flag), services (`http: "POST
/p"`, `graph`).

**The checks** (each problem one line, `gen.yaml:LINE: what is wrong; the fix`; nothing is written
while there is one): every field known (the nearest named), names are Python names (a YAML `yes`
read as true is named so), each `req:` resolves (`did you mean 2.1?`), each step reads only what ran
before it, a handler's output only by the step after the one it handles, connected types fit (`n
wants int, gets str from a.m; declare a.m as int where it is made, or convert it in a transform
between`), one function one signature, a graph's `out` given by its last step, each resource
**parsed by its config class** as resources.yaml will hold it (a vllm embedder with no
`dimensions`, a decision resource with no `model`: found here, not at the first run). Reported,
not refused: the requirement items no node points at, and the custom nodes with no `req:`.

**Generated and owned.** Generated, rewritten whole, first line `# generated by operonx gen from
gen.yaml (<hash of the body>): change the spec, not this file`: `operonx.toml`, `resources.yaml`
(the shared retry on each model, embedder, classifier and API), `.env.example`, the entry file
(argparse, `bootstrap()`, the store option, a graph run or a `JobOp`, exit statuses) or
`app/main.py` (`@operon` with its `JobOp`s and `ServiceOp`s), `src/<pkg>/store.py`,
`src/<pkg>/graphs.py`, and the dummy run: `tests/<pkg>/conftest.py` (every model, embedder,
classifier and API faked, answers made from each llm step's `fields`; each store under a temporary
folder), `test_commands.py`, `test_graphs.py`. A generated file edited by hand is refused and named
(`operonx gen`, `operonx gen --check`, and so `operonx check`, whose first line is now `gen` when
the project has a `gen.yaml`). Owned, never rewritten, a typed stub appended for each new name:
`src/<pkg>/steps.py` (transforms, checks, handlers), `hooks.py` (command and job hooks),
`queries.py` (custom store operations), and one test per node, `tests/<pkg>/test_<node>.py`. A stub
returns a dummy of its declared type, so `operonx check` passes before any body is written. A name
the spec drops is named, not deleted.

**Human forms, no second runtime.** What is generated is the code a person would write with the
library: `@graph` with `>>`, `LLMOp.of(...)`, `if_(...).build()` and `.join`, `op.on_error(h)`,
`Store` with `@X.reads` / `@X.writes(replace=True)`, `JobOp(...).run_sync(resume=...)`. Nothing reads
`gen.yaml` at run time. It is written as `ruff format` leaves it (no formatter is run; the samples
test runs `ruff check --isolated` and `ruff format --isolated --check` on it), and a second run
changes nothing.

**Packets and status.** `operonx gen` writes `.operonx/work/<node>.md` for each owned node;
`operonx gen --packet NAME` prints one: the exact file and function to edit, its signature with
where each input comes from and who reads each output, how to run it alone with its neighbours'
typed dummy values, the requirement's exact text (its `req:` items, nothing else), the rules of its
kind in a few lines, and the definition of done (`uv run operonx gen --test NAME` prints `NAME:
ok`: the node's test, then every graph built). `operonx gen --status [--json]`: each node `stub`,
`filled`, `failing` or `checked` (a recorded pass on this very body), its kind, packet size,
attempts and last failure, and the next node. The AGENTS.md `operonx init` writes and the recipe
`operonx know start a project from a spec` (first under the map's "Start from the task") say it in
four lines: read the requirement once (`--outline`, `--explain`); write `gen.yaml` with `req:`; then
work only from packets; after each node `--test`, `operonx check` and the command.

**Limits, and the escape hatch.** Steps run in list order: no parallel fan-out and no loop (a graph
written by hand, called from owned code). A ref is one level, `step.port`. One llm resource's dummy
answer serves every step on it, XML fields then a JSON object. Store SQL is sqlite or postgres, the
reads `from`/`where`/`order`/`one`; anything else is `custom: true` (its body in `queries.py`). No
queue, search, cache, blob, memory or agent step yet; an app's job has no shared inputs. What the
spec cannot say lives in owned code: a custom store operation, a hook (`do:` the whole command), a
transform.

**`operonx init` and `operonx add`.** `operonx add` is gone (it wrote `@op`, `ask["error"]` and
resources without retry). `operonx init [DIR] [--app]` writes a starter `gen.yaml` (one command or
one service, one graph, one stub), `pyproject.toml`, `.gitignore`, `README.md`, `CLAUDE.md`, the
AGENTS.md above, then runs `operonx gen`: `operonx check` passes on it at once. The 1.x templates
(hello, chat, agent; `--template`, `--http`, `--web`, `--deploy`) are gone.

**Measured on the slice** (the neutral fixture `tests/internal/gen/specs/casescore`: the six
milestones' structure, 158 lines of spec, about 2.0k tokens):

| | |
|---|---|
| generated (8 files) | 581 lines: entry file 139, graphs 168, store 62, resources 50, tests 149 |
| owned stubs (steps, hooks, queries) | 219 lines for 26 nodes, plus 285 lines of node tests |
| packets, the fixture requirement | 26: 248 to 528 tokens, median 363 |
| packets, the real requirement (49 items, 70 pieces, 6.6k tokens) | the same spec: 297 to 1,719, median 747, 12 over 800 (hooks carrying their command's whole sections, two steps pointing at all of 5.8); with each hook's own `req:` and pieces (`2.p8`, `5.8.p1`): 297 to 786, median 503, none over 800 |
| the mapper's input | the requirement 6.6k + its outline 1.0k (with the pieces) + `--explain` 0.6k = 8.2k tokens, read once |
| checks | the three samples (a program, a service with no-heading requirements, the smallest) each pass `operonx check` (gen, lint, the dummy tests, every graph built), `ruff check` and `ruff format --check` |

Found on the way and fixed in the library: a branch whose arm has an `on_error` handler wired to
the step after the join closed a cycle when that step gave the joined name (the join took it as the
arm's last giver); `fake_embed`, `fake_decide` and an `api_type: fake` embedder for the dummy run.

**Decided (the coordinator, inside the owner's direction, 2026-12-17), and built.** (1) Any node
takes its own `req:`; a hook too, as `inputs: {hook: x, req: [...], stage: M2}`; with none it takes
its command's or its job's. (2) `operonx gen` warns for each packet over 800 tokens, naming the
node, its size and the largest item it points at, with the fix "point to a finer item or split the
node"; `--outline` gives the finer items (the pieces above). (3) The router stays as designed, not
built. (4) Requirements often come in stages: any node or command may say `stage: M2` (a free
label; a step takes its graph's, a hook its command's or job's, a custom store operation its
store's); `--status --json` shows it and `operonx gen --status --stage M2` lists that stage's nodes
and its next. (5) `bench/token_ab` is removed: its arm A was `operonx init`'s 1.x service template.

### 18.12 Where it stands, the owner's rules, and the order of what is tried next (2026-12-18)

Input tokens for the whole slice (six milestones, Sonnet, 148 tests):

| round | way | input | tests | note |
|---|---|---|---|---|
| r4+r5 | A, operonx 1.57 | 8.15M | 148/148 | M1-M3 from r4 (before the requirement was made clearer), M4-M6 from a snapshot |
| r5 | B, operonx 2, one session per milestone | 4.58M | 148/148 | the best B so far: 56 % of A; dearer than A in M4 and M5 |
| r6 | B, same, after more fixes | 3.92M | 100/148 | void: a card's example gave two result shapes, a milestone file missed a section |
| g1 | G, map then one session per node | 11.87M | 145/148 | map 2.97M, 37 node sessions 3.21M, accept 5.68M |

Plain Python did milestone 1 in 0.31M (r1); B's best there is 0.63-0.71M. So operonx 2 beats 1.57 but
not plain Python on a small program written once; and the map as first built is worse than both.
What g1 showed: a node filled from a packet of about 500 tokens passed its test at the first try,
37 times out of 37; it was dear only because the coding tool charges about 8k of its own prompt on
every call (8 calls a node). The map and the acceptance are where it failed.

The owner's rules for all of this:

- **Nothing knows the project beforehand.** No card, template, sample project or cached content may
  carry a measured project's content (step names, prompts, schemas, business rules). Templates and
  sample projects are allowed when they are general for many kinds of AI work (scoring by model
  stages, retrieval over a store, a batch job with resume, an agent with tools, a service with a
  queue). The test: it serves at least two of the projects at hand and was written without opening
  any project's requirement. Every fix so far came from qc-snatcher's transcripts, so the number
  that counts is taken on qc-analyze, which no round has touched; before that run the knowledge is
  read through for anything that carries qc-snatcher's mark.
- **Use makes it better, and smaller.** The model does not remember between sessions, so skill is
  kept outside it, distilled: each session leaves a few lines of where it stumbled (a question
  `know` could not answer, a source file read, an error and its fix), never its content. A lesson
  becomes the cheapest thing that works, in this order: a change in the library (an error message,
  a default, a lint rule: no context at all), a line on the one-page sheet, a general template, and
  only last a card to look up. The sheet has a fixed size; lines stay by how often they are used.
  Skill is measured: look-ups, source reads and fix turns per project must fall from one project
  to the next.
- **Learn the library at once.** A one-page sheet, about 2-2.5k tokens, generated from the code and
  placed in the project's AGENTS.md, so it costs no call: every block kind and resource in one typed
  line, the few rules that cause mistakes, one complete small example. Cards stay for detail.
- **Stop at once.** The harness writes every call to a shared database while a session runs
  (`rebuild-runs/bench.db`) and kills a session that passes arm A's figure for the same work
  (`--warn-at 0.5 --kill-at 1.0`, a context alarm, budgets per phase). No round runs to its end
  when it is already behind.
- **The weekly limit.** One round at a time, only the arm being changed, the first one or two
  milestones before a whole round; A is not rerun until the confirming round. Analysis after a
  round is done by script. Agents get one narrow task each; Opus for the hard ones.
- Both figures are reported from now on: input tokens (a cached token counted as a new one) and cost.

The order of what is tried, each measured on milestones 1-2 first:

1. The one-page sheet in AGENTS.md (above).
2. Few calls, large calls: plan, write every file in one turn, read in parallel, run once; and
   `operonx req <id>`: one item of the requirement, so the whole of it is never carried.
3. A scenario runner in the library: one command runs the fault matrix on fake services and prints
   only what failed.
4. Standard stages by configuration, no code (a model stage with re-ask, fallback, parser,
   validators); and general sample projects by kind.
5. Coarser ops: the knowledge advises 8-12 blocks for a linear flow, not 40.
6. The map again, cut differently: sessions by stage, not by node; a node filled by one completion
   with no tool loop (the harness applies it and runs its test; a session only when it fails).
7. The learning loop as a command of the library (the second rule above).
8. Weaker models (18.5) on node filling.

### 18.13 Rounds r6 to r17, and the layout by flow (the owner, 2026-12-18)

**Rounds since 18.12** (arm B, Sonnet, input tokens; A's numbers are the old ones, A is only a mark: the
owner, 2026-12-18, "optimise B against itself").

| round | what changed | result |
|---|---|---|
| r7 | after the r6 fixes | M1 0.87M, M2 0.84M |
| r8 | the sheet in AGENTS.md, NOTES.md | M1 0.79M, M2 0.70M, M3 stopped at 0.94M |
| r9 | advice "small files" | M1 1.17M at call 35, stopped; advice removed |
| r10 | `operonx check --hook` | M1 1.58M, stopped: the hook's message had no reason and named layout rules; the agent rewrote resources.yaml about 15 times |
| r11, r12 | the hook says the reason, lint of the edited file only | M1 0.72M (old hook), 0.42M (new); M2 1.02M |
| r13, r15 | the fake's 404 says where the request leaves the recording; `operonx map` | M3 0.92M (71/71) and 1.05M: no gain from the map at M3 |
| r16 | the same kit, M3 to M6 in one go | M3 0.64M, M4 0.78M, M5 0.35M, M6 0.19M, all tests |
| r17 | cases in one pytest file, `check --read-hook`, sheet rule 10, the hook stops repeating | M2 0.61M (17 calls) |

Best whole run of B: 3.40M (r12 M1-M2 + r16 M3-M6), 148/148; A 8.15M. B below A at every milestone, the
ratio 21, 30, 73, 79, 77, 52 %. One run each; M3 of B varied from 0.64M to 1.05M with one kit.

**Where B's 3.40M goes** (a thing in the context is paid again by every later call): the coding tool's fixed
prompt 24 %, the requirement 27 %, AGENTS.md with the sheet 17 %, the model's own writing 11 %, its own code
read back 10 %, the rest 11 %. Look-ups of the library are near zero.

**What the code looks like** (r16): right (148/148) and built on the library, but one file of 724 lines,
sqlite opened directly twice, five broad `except`. The grader measures behaviour only. The owner: code must
follow a structure, lean and clean; effectiveness decides.

**The layout by flow, tried and measured** (the owner, 2026-12-18: code must follow a structure).
The library already had the layout: the entry at the root, `src/<flow>.py` (one file per flow, its
blocks then its graph), `src/<flow>/` for a large flow, `src/_shared/` for what flows share, checked by
lint C13, C15, C16, C20. Arm B wrote one file only because its guide never said so. Added: lint C24 (a
file of the project's own code holds at most 250 lines).

Writing by the layout during the sessions costs more:

| round | what | M1 | M2 | M3 |
|---|---|---|---|---|
| best, one file | r12, r17, r16 | 0.42M | 0.61M | 0.64M (0.92M, 1.05M in other runs), 71/71 |
| r18 | the layout in the guide, flows laid out coarse at M1 | 0.90M | 0.91M | 1.43M, stopped; 69/71 |
| r19 | M3 again from r18:2: read only what is edited, one graph per flow, resources first | | | 1.63M, stopped, not graded |

Why: the model writes about 45 % more at M3 (27.6k and 25.4k output tokens against about 18k: imports
and wiring between files), the context ends at 81k instead of 57k, and it reads the neighbour files
whole all the same. The extra tokens are cache reads: M1 cost $0.38 against $0.23, M2 $0.47 against
$0.41. r19 is partly confounded: the rule "one graph per flow", new in that round, made the agent merge
files r18 had split. Guidance alone did not bring the cost down.

**So: write in one file, lay it out by a command.** `operonx split [DIR] [--dry-run]` (commit c966cfc4)
reads the entry's source and moves each definition by what uses it: a graph to `src/<graph>.py` with
what it alone reaches, the stores and what they use to `src/_shared/stores.py`, what two graphs or more
use to `src/_shared/common.py`, the commands stay in the entry. Source text is copied by line range
(comments kept), imports are cut to what each file uses, the original is kept in `.operonx/split/`, the
build is checked before and after and the original restored when it differs. No model call. On r16's
724-line program: six files, and the hidden grader gives 148/148 again. Not done yet: a flow that is one
large graph is not split by stage (`src/score_call.py` 390 lines, `qc.py` 294, both past C24); files are
named after graphs, not after the business; a name nothing uses stays in the entry and is reported.

**Other changes of this day** (all on `v2-gen`): `check --hook` gives an error's reason, speaks of the
edited file only, and says the same problems once with advice on the third time, then in one line;
`check --read-hook` (a PreToolUse hook on Read: a file over 16,000 characters is not read whole; set by
the harness, not yet written by `operonx init`); `operonx map`; the sheet's rule 10 (an unparsed or
rejected model answer, what `validators=` is). In the kit: the fake's 404 says where the request leaves
the nearest recording; several cases go in one pytest file; `cd` named among the refused forms.

**Kept**: tag `b-best-20261218` on the library (c966cfc4) and on the bench repository (7e0c0f4), whose
`qc-snatcher/best/` holds the best program as written (`one-file/`) and after the split (`split/`).
Arm B's guide is back to the measured-best form; the layout guidance is in the bench history (6fdba2f,
91f909c).

**Waste found by scanning 415 calls of arm B** (r7 to r16, 15.4M): runs of four calls or more that probe
without an edit 22 %, a file over 16k characters read whole 11 %, look-ups of the library 7.5 %, one
file edited in six calls or more 7 %, runs that hit the fake's 404 6 %, commands the harness refused
5 %. After the fixes, M2 (r17) showed none of them.

**Next, in this order** (no measurement round without the owner's word: the day cost about $60 of the
weekly limit):
1. `operonx split`: a large graph's file split by stage; file names from the business, not the graph.
2. `operonx init` writes the read hook; `operonx gen` and `init` move to the layout by flow and the
   layout by kind (`graphs.py`, `steps.py`, `hooks.py`) is removed.
3. One whole run of B, M1 to M6, with every fix (the best run is stitched from r12 and r16; M2 with the
   fixes was measured once).
4. The fault matrix as a command of the library; the requirement read by slices (27 % of B's tokens).
5. The final number on qc-analyze; weaker models (18.5).
