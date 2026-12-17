# operonx 2: blocks, and the knowledge over them

**Status (2026-12-14):** approved by the owner on 2026-12-14, then revised the same day after a first
review round against the code and the three projects; what the review changed is marked *(review 1)*,
and two agreed rules it changed (B6, and "no free query") were agreed again as `V2_SYSTEM_PLAN.md`
§9.2 and §9.3. Nothing is
built. The four pictures are mocks (`docs/v2/figs.html` is their source; they still label the `graph`
kind `flow`). In the prose below, "flow" means a `@graph`.

**Above the blocks** (agreed 2026-12-14, `V2_SYSTEM_PLAN.md` §2): the project is one tree of ops,
`Operon` › zone › `ServiceOp` / `JobOp` › `ExecOp` › `GraphOp` › block. `ExecOp` is what `Operon(graph)`
is in 1.57, and an entry builds it from its `graph=`; `>>` is used only inside a `@graph`; the kind of a graph inside a graph is `graph`, where this page first said `flow`. **The
order of work and the open points are in `V2_SYSTEM_PLAN.md` §8 and §9, and only there.**

**The ask.** Working on an operonx project costs too many tokens: the model reads the same standard
knowledge again in every conversation, and a flow's picture does not show what the project really does.
The owner wants (1) ops sorted into well-defined blocks, as in a system design diagram, instead of free
code, and (2) knowledge organised over those blocks, so a small model (Sonnet; Haiku for simple jobs)
looks up what it needs, and a strong model is needed only at the hard steps.

This plan covers the **standard** part: the library's blocks and the knowledge about them. What one
project learns over time is a later plan (see "Not in this plan").

## What we found (read on 2026-12-14)

Three projects use operonx: mr-finance, qc-snatcher and the call bot (educa-reminder-agent).

| finding | evidence |
|---|---|
| The standard guide is what costs tokens, not the studio's prompt | The studio appends about 1k tokens. `AGENTS.md` tells the model to read `.operonx/guide/`: 19 pages, 223,853 bytes in mr-finance (about 56k tokens at bytes ÷ 4), the same in every project |
| The library has no machine-readable list of its blocks | The closest is the `OpType` literal (`core/configs/op_config.py:5`): 22 entries, 7 with no class; child records in traces use types that are not in it |
| "Storage" is three unrelated things | config storage, the `Store`/`Outside` marks (no behaviour), `MediaStore`; the store marks were added in three layers |
| Projects hand-write what a block should do | HTTP calls, SQL, Redis, files, STT/TTS/VAD, ONNX: all in bare ops. The call bot wrote its own speech ops and a 378-line Redis store |
| Much of a flow is glue | qc-snatcher's scoring flow: about 38 llm nodes, 38 `parsed` nodes, 36 `exit` constants. The call flow: about 10 of 26 nodes are routers, empty arms and merges |
| A picture hides the real work | mr-finance: 9 of 16 flows are a REST controller drawn as an `if` fan; 5 are START → op → END. The call bot reads shared per-call state inside op bodies (9 nodes with a `SCRATCH` reference and at least 3 reads inside bodies, in the local copy) |
| One op does several jobs | mr-finance `ask`, `look`, `answer`, `receive`, `sync`; the call bot's `play_frame`, `end_call`, `start_call` |

Limits of this reading: token figures are file sizes ÷ 4, not a measured session. The call bot was read
from a local copy of 2026-12-02; the server's is two days newer and is read again at step 9 of `V2_SYSTEM_PLAN.md` §8.

## Decisions

### 1. A closed set of kinds

![the block map](v2/blocks.png)

28 kinds. The 8 groups in the table are headings for the reader, not part of the model (review 3). A node of a flow is exactly one kind. A kind is a lowercase noun, and its resource
category has the same name (today: op type `rerank` beside category `reranking`, `vector-search` beside
`vector_store`). Three categories keep a clearer word than their kind: `search` uses `vector:`, `fetch`
uses `doc:`, `guardrail` uses `guard:`.

**Two things are kept apart: the role and the place.** A kind is the *role* a block plays in the flow.
Where its data lives is a *resource* and its backend. An agent's memory kept in a database is not an
overlap: `memory` is the role, the database is the place.

**Three tiers** (`primitive`, `plain`, `composite`).

- A **primitive** kind touches the world through one resource: `store`, `cache`, `blob`, `queue`,
  `search`, `fetch`, `http`, `tool`, `llm`, `embed`, `rerank`, `decide`, `speech`, `ocr`.
- Eight kinds are **plain**, because they name no resource of their own: `trigger`, `reply`,
  `branch`, `map`, `graph`, `human`, `check`, `transform` (a `trigger` on a queue names that queue's).
- A **composite** kind has a meaning of its own and is built on other kinds. It declares which:
  `memory` (on `store`, with `embed` and `search` when it recalls by meaning), `session` (on the run, or
  a `cache`), `agent` (on `llm`, its tools and a `memory`), `notify` (on `http` or `queue`), `guardrail`
  (on `check`, `decide` or `llm`), `auth` (on `http`).
- In `resources.yaml` a composite names what it stands on, for example `notify:ops` on
  `http:slack`; a memory is declared in code on its `store:` (`V2_SYSTEM_PLAN.md` §17). The picture draws the database once and a thread from the memory to it. The knowledge
  graph has a `built on` edge between kinds.
- **Use the most specific kind.** A primitive used for a role that has a composite (a `store` block
  that is really an agent's memory) is a lint warning (B7).

| group | kind | verbs | resource | today |
|---|---|---|---|---|
| Doors | `trigger` | http, websocket, webhook, schedule, queue | — | Listener + `ingress` op; timers hidden in ops |
| | `reply` | whole, stream | — | `egress` op; `EmitOp` |
| | `notify` | send | `notify:*` | hand-written HTTP in ops |
| Models | `llm` | complete, stream | `llm:*` | `LLMOp`; parsing and the failure path are separate nodes |
| | `embed` | embed | `embed:*` | `EmbeddingOp` |
| | `rerank` | rerank | `rerank:*` | `RerankOp` |
| | `decide` | decide | `decide:*` | `DecisionOp`; ONNX classifiers hand-written |
| | `speech` | stt, tts, vad | `speech:*` | hand-written (the call bot) |
| | `ocr` | read | `ocr:*` | hand-written |
| | `agent` | run | composite: `llm:*`, its tools, a `memory:*` | `AgentOp` (operonx-agents) |
| Retrieval | `search` | search, upsert, delete | `vector:*` | `VectorSearchOp`, `VectorUpsertOp`, `VectorDeleteOp` |
| | `fetch` | by ids | `doc:*` | `DocFetchOp` |
| Data | `store` | read, write (named operations, §1b) | `store:*` | a mark around hand-written SQL |
| | `cache` | get, set, drop | `cache:*` | none (only `@op(cache=)` memo) |
| | `blob` | put, get, list, drop | `blob:*` | `LocalMediaStore`, else hand-written |
| | `queue` | publish, consume | `queue:*` | none (RunQueue queues runs, not data) |
| | `memory` | recall, keep, forget | composite: `memory:*` on a `store:*` | operonx-agents memory |
| | `session` | get, set, named operations | composite: the run, or a `cache:*` | the `SCRATCH` side store, read inside ops |
| Outside | `http` | call | `http:*` | hand-written; `Outside` is a mark only |
| | `tool` | call | `tool:*` (an outside tool server, MCP) | operonx-agents tools |
| Control | `branch` | route | — | `BranchOp`/`if_`; joins are separate glue nodes |
| | `map` | each | — | generators and `Ref.parallel`, no op |
| | `graph` | run | — | `@graph` |
| | `human` | ask, approve | — | `InterruptOp` |
| Guard | `check` | — (it answers yes, no or fail) | — | bare ops; `validators=` inside `LLMOp` |
| | `guardrail` | — (it answers pass or fail) | `guard:*` | resource guards |
| | `auth` | — (it answers allow or deny) | `auth:*` | keycloak / oauth2 token providers |
| Pure | `transform` | — | none, by rule | `FuncOp` "code" (which may do anything) |

Not nodes, set on a block or its resource: `retry`, `timeout`, `fallback`, rate limit, guard, and the
memo `cache=` (`V2_BLOCK_CONTRACTS.md` §1.4).

**Adding a kind** is a library change with its card, lint support and a case in the measured set. A
project cannot add one. A project adds *blocks* of a kind (its own `store`, its own `check`), and
backends for a resource.

### 1a. Kinds that could be confused

One question settles each pair. This table is part of the map a model always has.

| pair | the question |
|---|---|
| `session` / `cache` / `store` / `memory` | How long does it live? One run: session. May be lost, has a ttl: cache. The project's truth: store. What an agent recalls across runs: memory |
| `search` / `fetch` / `store` | By likeness, by id, or the project's own rows? |
| `check` / `decide` / `llm` | A fixed rule, a trained model, or a model that writes? |
| `check` / `guardrail` | A rule on data, or a safety rule on text (which may use a model)? |
| `reply` / `notify` / `http` / `queue` | Answer the caller; tell someone outside, one way; call and use the result; hand work to another flow |
| `trigger` (queue) / `queue` consume | Does it start a run, or take a message inside one? |
| `tool` / `http` | Does an agent choose to call it, or does the flow always call it? |
| `blob` / `store` | Bytes (a file) or rows (a record)? |
| `graph` / `agent` | Is the path fixed, or does the model pick each step? |
| `transform` / `check` | Does it change the data, or only say yes or no? |

### 1b. The agent and the store (decided)

![an agent, shut and open](v2/agent.png)

**The agent is a shut composite.** In a flow it is one box; opened, it shows what it thinks with, what
it may call and what it remembers with.

- Its tools are ordinary blocks and flows of the project, picked from a declared list. This is what
  `AGENT_TOOLS_AS_OPS_PLAN` built in 1.18; v2 keeps it and closes it: a tool is a block of a known kind,
  a flow, or a `tool` (an outside MCP server). An agent calls nothing that is not on its list.
- A block used as a tool keeps its own kind. A ledger read is a `store` read whether a flow calls it
  or an agent does; "tool" is how the agent reaches it, not what it is.
- The loop inside (llm, tool, llm…) is not drawn as a flow, because the model picks the path. Each call
  is a node run in the trace, under the agent. When the path should be fixed, write a flow, not an agent.

**A store has named operations; a flow has no SQL.**

- A store is declared once, in the feature's `store.py`, with its tables and its operations. Each
  operation has a name, typed parameters, what it returns, and whether it reads or writes. The SQL (or
  the Redis or ClickHouse call) lives only there.
- A node is `store · <store>.<operation>`, for example `ledger.change`. There is no free `query` verb.
  A new question to the data is a new named operation, not SQL in a flow. *(review 1)* One exception,
  agreed: a store may declare one `query` operation that takes a typed query its backend checks, never
  SQL text (mr-finance's assistant asks its ontology this way).
- A view that needs several reads and some logic is a graph of store reads and transforms, not one
  operation (mr-finance's `book` makes 7 reads, reads the clock and runs a review).
- Why: a small model picks an operation from a short list instead of writing SQL; the picture shows
  which tables every node reads and writes; an operation is tested once.
- Cost: mr-finance already keeps its SQL in `store.py` per feature, but its ops call several store
  functions each and mix them with rules, so they are split into graphs; that is the largest rewrite.
  qc-snatcher (psycopg in jobs) and the call bot (its own Redis store) need their stores written.

### 2. Three hard rules (agreed)

1. **One kind per op; all I/O through a typed block.** A `transform` has no database, network, file,
   subprocess or clock. Lint fails it (it looks for `sqlite3`, `psycopg`, `httpx`, `urllib`, `requests`,
   `redis`, `open(`, `subprocess`, `hub.get` in a transform's body and the helpers it calls). An I/O block
   names a declared resource. This reverses `OP_TAXONOMY_REFACTOR_PLAN`, which sent STT, TTS, OCR, HTTP
   and SQL to bare ops on purpose.
2. **Glue belongs to the block.** `llm` parses its answer and has a `failed` port. `branch` joins its own
   arms. A `check` whose verdict carries a result and says no ends the graph it is in with that result. No node exists only to
   pass a constant or a None.
3. **A REST controller is not a flow.** Each route is its own `ServiceOp` with its own graph. The
   `if action == …` fan goes away.

![the same work in 1.57 and in 2](v2/flows.png)

New lint rules (the B series), errors in 2.0 unless marked:

| rule | says |
|---|---|
| B1 | every op has a kind from the closed set |
| B2 | a `transform` or a `check` does no I/O: no database, network, file, subprocess, clock, unseeded randomness, hub or session read |
| B3 | an I/O block names a declared resource of its kind's category |
| B4 | a flow is not an action router (an `if` fan over unrelated blocks keyed on one input) |
| B5 | no node only forwards a constant or a None |
| B6 | the shape of a flow does not depend on config or environment read inside its body (qc-snatcher's `if prefilter_on`). *(review 1, agreed)* It may depend on build parameters its `ExecOp` passes, which are in the IR |
| B7 (warning) | a primitive is used for a role that has a composite kind |
| B8 | an agent's tool is a block of a known kind, a flow, or a `tool`; a composite names what it is built on |
| B9 | a one-shot flow has no door node; a stream flow has one `reply` for each kind of answer (`V2_BLOCK_CONTRACTS.md` §2.0) |
| B10 | no node sits on an edge between two hot blocks (`V2_BLOCK_CONTRACTS.md` §1.8) |

### 3. The knowledge graph

![the knowledge graph](v2/knowledge.png)

- **Generated from code, never edited:** `operonx blocks --json` gives every kind with its tier, verbs,
  ports, config keys, policies, resource category, backends, lint rules and what it is built on. This is the list that does
  not exist today. The project layer is the IR that `operonx extract` already makes, with a kind on every
  node and the named operations of every store.
- **Written, reviewed, rarely changed:** one **card** per kind and one **recipe** per job.
  - A card has fixed parts: what it is, use it when, do not use it when, ports, config, one example,
    pitfalls, neighbours. Target: 400 tokens or less.
  - A recipe is the steps of one job ("add an llm step", "add a store", "open an endpoint", "add a
    schedule"). Each step is marked easy or hard, so the easy ones go to a small model.
  - Every example in a card or recipe is run by the tests, as the guide's are today.
- **How a model gets it:**
  1. **The map**, always in context, target 1.5k tokens or less: the kinds in one line each,
     the three rules, how to look up. It replaces the standard part of `AGENTS.md` (about 60% of
     mr-finance's) and the "read the guide" order.
  2. **Lookup:** `operonx know <kind | recipe | words>` and the same as a studio tool. It returns one
     card and one line for each neighbour.
  3. **The code**, by grep as now, with file:line from the graph.
- The long guide stays as documentation for people. Models are no longer sent to it.

### 4. This is operonx 2.0

Yes, a major version. The B rules fail every existing project, the `OpType` literal is replaced, the
`reads=`/`writes=` slots go, controller flows stop being flows, and a project is declared as one tree
with `@operon`, where `Operon(graph)` becomes `ExecOp` (`V2_SYSTEM_PLAN.md` §2).

- Work on branch `v2`. 1.x gets fixes only.
- `operonx migrate` reports, per project, what must change (which ops mix kinds, which flows are
  routers, which glue nodes go). It rewrites only mechanical renames (`ingress` to `trigger`,
  `Operon(g)` to `ExecOp(g)`, category names); everything else it reports.
- Pre-releases `2.0.0a1…` as the steps land. 2.0.0 is released when the three projects pass on it, the
  two whole-flow bars hold (`V2_BLOCK_CONTRACTS.md` §10: the call bot's capacity, sentiment_agent's
  verdicts) and the measure below meets its target. The release itself needs the owner's approval, as always.

## Order of work

In `V2_SYSTEM_PLAN.md` §8: one list for the blocks, the tree above them and the knowledge.

Its step 9 (the three projects move) is the largest: about 39 ops in mr-finance, 57 on qc-snatcher's
scoring path and 42 in the call bot's local copy are reclassified, and the mixed ones are split.

## How it is measured

- **Cases:** 10 real jobs per project, 30 in all, taken from work already done (add a step, change a
  model, add a store, open an endpoint, fix a failing flow…). Each has a check: the project's tests and
  lint.
- **Two arms:** 1.57 with today's guide, and v2 with the map and lookup. Same model, same jobs.
- **Models:** Sonnet for all 30; Haiku for the jobs marked simple.
- **Numbers:** input tokens, output tokens, turns, pass or fail, wall time.
- **Target (agreed):** on Sonnet, at least half the input tokens of the 1.57 arm, with a pass rate no
  lower. If cards do not reach it, the cards and recipes are changed and the set is run again; the set
  is run again whenever the standard knowledge changes.

## Not in this plan

- What one project learns over time (notes on nodes, and the gate before a note is kept): a later plan.
- The business ontology of a project (operonx-ontology: objects, links, actions) as a third layer, joined
  to this graph (an object lives in a store; an action is done by a store operation or a flow). Only
  mr-finance has one today. Put off by the owner on 2026-12-14: one step at a time.
- Projects on `hush` (callguard-qa, exam-shuffle-agent, qc-analyze).
- Open models run locally. Sonnet and Haiku first.
- Rewriting the engine. State and the scheduler's dispatch stay. What changes: how ops are classified,
  what the library offers as blocks, how a graph is built (the branch join, ending early), and the tree
  above the graphs.

## Open questions for the owner

They are in `V2_SYSTEM_PLAN.md` §9. Settled on 2026-12-14: the agent is a shut composite whose tools
are blocks; a store has named operations, and at most one typed `query`; a graph's shape may depend on its
`ExecOp`'s build parameters; the release bar is half the input tokens at the same pass rate, on Sonnet.
