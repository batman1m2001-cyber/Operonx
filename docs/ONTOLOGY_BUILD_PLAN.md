# Ontology, second pass: lean core, production guards, and help building one

Status: **IN PROGRESS** (2026-12-03). B0, B1, B2 and B4 done; B3 measured, nothing kept; B6 measured, already there; B5 (build with the assistant) is built; its gate (§3) ran and **failed** (5/44 against 20/44), the guide chapter is fixed, and a second build session has not run. Follows [ONTOLOGY_PLAN.md](ONTOLOGY_PLAN.md)
(operonx-ontology 0.1.0, #362/#364).

## 0. Where 0.1.0 stands

The core holds up and is not redesigned: YAML → `load()` → `Ontology` → `query` / `check` / `act` /
`context` / `tools`. Measured in ONTOLOGY_PLAN §5: forbidden requests carried out 15 → 0, ACME questions
6 → 20/44, a keyed query with a join 0.48 ms.

Three gaps:

| Gap | Evidence |
|---|---|
| `extract` (rows out of documents) does not earn its place | 12/60 against kb's 34/60; about 700 lines with tests, the `[kb]` extra and `llm_fn` exist only for it |
| Nothing a production deployment needs around the core | every caller sees every row; an action leaves no record; data is copied into SQLite |
| The YAML is written by hand from nothing | no helper in the package, no screen in studio |

## 1. Decisions

| # | Decision | Why |
|---|---|---|
| B1 | Remove `extract`. Documents are answered by `operonx-kb`; the two go together in one agent. | The measured result, and the owner's rule: remove more than you add. |
| B2 | **The assistant builds the schema from documents; it never fills rows from text.** Objects, links, rules, metrics and action stubs come from the documents (a BRD, a policy, a data dictionary, a CSV header). Rows keep coming from tables, CSV files or an API. | Reading a schema out of a document is a small task a person reviews in one sitting. Filling rows from text is what scored 12/60. |
| B3 | No model call inside the package. Building from documents is the studio assistant (headless Claude Code, already there) following a guide chapter and running `check`. | The assistant already reads files, edits YAML and shows its diff. A second pipeline in the package would be `extract` again. |
| B4 | The YAML file stays the only source. Studio shows and tries an ontology; it has no form or drag-and-drop editor. Edits go through the assistant or a text editor. | One place to edit. An editor is the most expensive part and the least used. |
| B5 | Each addition that claims better answers (metrics, examples, value matching) lands only with a $0 ACME/BIRD run on `inhouse` showing it. | They are unmeasured guesses today. |
| B6 | The keys and calls below are sketches. Each phase settles its own and writes them into the guide. | They have not been tried against real files yet. |

## 2. Phases

One branch and PR per phase; each finished phase gets its write-up here.

| Phase | What | Repo | Gate |
|---|---|---|---|
| B0 | **Trim** → 0.2.0. Remove `extract`, the `[kb]` extra, `llm_fn`; shrink the exports; merge the duplicated helpers (about 40 lines); `run: "module:function"` as a plain string. | Operon | tests pass; rules bench still 0/15, ACME still 20/44; guide and the operonx guide table updated |
| B1 | **Scope and audit.** `onto.scoped(Order={"customer_id": user.id})` adds the condition to every query, link step and action of that caller. `on_act` receives one record per action call: who, action, params, allowed or refused and the rule, result, time. | Operon | a scoped caller cannot read or act on another's row through any path (query, link, inverse, action), proven by tests; a refused action leaves a record |
| B2 | **`draft` and `check`.** `draft(source)` reads a database's tables, columns and foreign keys (or CSV headers) and prints starting YAML. `check(onto)` runs the file against the real data: missing columns, links pointing at keys that do not exist, how many rows break each rule. Both also as `python -m operonx_ontology draft|check`. | Operon | `draft` on the ACME and BIRD databases loads with no error; `check` finds three planted faults |
| B3 | **Better answers**: metrics declared once (`revenue: sum(total) where status = 'delivered'`), verified question → query examples put into `context()`, known values listed and `=` compared without case. Three separate changes, each kept only if it gains. | Operon | each: ACME or BIRD up, none down, on `inhouse` ($0) |
| B4 | **The Data hub.** The studio rail gets a fifth hub, **Data**, with two tabs: **Knowledge** (the screen that exists, moved out of the Flow hub) and **Ontology** (new): the map (objects and links; click one for its properties, rules, actions), a query box showing the SQL and the rows, the action record from B1, and `check`'s findings. Read-only. The studio finds an ontology the way it finds a knowledge base: by asking the project's `asgi` services, here for `operonx-ontology/1`, served by `operonx_ontology.admin`. | Operon (admin app), studio | layout check 0 at 1280/800/400; shown on two projects; screenshots in the PR |
| B5 | **Build with the assistant.** A guide chapter "Build an ontology from documents" (steps: read the documents, `draft` if there is a database, write objects → links → rules, run `check`, fix, list what it could not decide). The Ontology tab gets one "Build from documents" entry that starts an assistant session with the chosen files; the assistant's tools gain `ontology_check` and `open_ontology`, so the map redraws as the file changes. | Operon (guide), studio | see §3 |
| B6 | **Postgres pushdown**: plain-table objects query the database directly instead of a SQLite copy. | Operon | measured first: only built if the copy costs more than it saves on a real table size |

### What B4 looks like (owner's decision, 2026-12-03)

```
rail:   Flow · Runs · Monitor · Data · Settings
Data:   [ Knowledge ] [ Ontology ]            both tabs always there; an empty one says how to add it

project (app.py)                                    studio
  Service("ontology", asgi("/ontology", port=8022),   GET <path>/.well-known/operonx-ontology
          app=ontology_admin_app("shop.yaml", ...))   → {"api": "operonx-ontology/1"}  → the Ontology tab
```

The other screens point into the hub instead of copying it: a run's tool call to an ontology
tool opens the Ontology tab on that object or action, and the reverse (an action's record row
opens its run) when the record carries a run id. Those links are added where the data already
carries the name; none is a new store. The assistant is the only editor (B5).

### What B5 looks like

```
owner: picks  docs/policy.pdf, docs/data_dictionary.xlsx   → "Build from documents"
assistant: reads both, runs draft on the project's database
           writes ontology.yaml  (Order, Customer, link customer, rule "only a pending order can be cancelled")
           runs ontology_check   → "Order.customer_id: 3 rows point at no Customer"
           fixes what it can; the screen shows the map and the diff
           ends with the open questions: "Is 'tier' gold/silver only? the policy mentions platinum once"
owner: reads the diff, answers, keeps or reverts
```

## 3. The B5 gate: is an assistant-built ontology good enough?

Give the assistant only the ACME database and its written description, no hand-made file, and let it build.
Then run the ACME bench on `inhouse` with its file.

- Pass: within 3 of the hand-written file (20/44), the file loads, and `check` is clean.
- The bench run is $0. The build is one assistant session on Sonnet; its cost is estimated and approved by
  the owner before it runs.
- If it fails, the write-up says which parts the assistant got wrong, and the guide chapter is fixed before
  any more code.

## 4. Order and cost

B0 → B1 → B2 → B4 → B5, with B3 and B6 whenever a free slot comes, since each stands alone.

| Phase | Size (guess) |
|---|---|
| B0 | half a day, mostly deletions |
| B1 | one day |
| B2 | one day |
| B3 | half a day each, three of them |
| B4 | two days |
| B5 | one day plus the gate run |
| B6 | decided after its measurement |

Risks: scope has to hold on every path, so B1's tests enumerate the paths before the code is written; the
studio screen must not grow an editor (B4 is read-only by decision B4).

## 5. Write-ups

### B0: trim (done 2026-12-03)

**Result.** `extract` is removed and nothing measured moved: 48 tests pass, the rules bench is still
0/15 forbidden requests carried out (14/15 allowed ones completed), ACME is still 20/44 on `inhouse` ($0).
The package lost 1,109 lines of `extract` code, tests and bench and gained about 50.

**Code changes.**

| Change | Where |
|---|---|
| `extract.py`, its tests, `benchmarks/run_extract.py`, `benchmarks/corpus_vi/` deleted | 4 files, 1,109 lines |
| `Ontology.extract` / `aextract`, `llm_fn`, the `[kb]` extra removed | `ontology.py`, `operonx.py`, `pyproject.toml`, `uv.lock` |
| `run: module:function` as a string; `{python: ...}` still loads; a string with no `:` is a load problem | `model.py`, `loader.py`, `actions.py` |
| one `python_target()` resolves `module:function` for bindings and actions | `source.py` |
| top-level exports cut from 16 names to 8 | `__init__.py` |
| guide, README, examples, CHANGELOG | the 12/60 row stays in the guide as the reason |

```
operonx_ontology/            before          after
  extract.py                 495 lines       (gone)
  ontology.py                extract()       query / check / act / context / tools
  operonx.py                 llm_fn          ontology_tools only
  pyproject extras           operonx, kb     operonx
```

**Differs from the plan.**

- The version stays 0.1.0. Merging a version change publishes to PyPI, so B0–B2 land unreleased and
  0.2.0 is one bump at the end of the package phases, with the owner's word.
- "Merge the duplicated helpers (about 40 lines)" found one real duplicate, the `module:function`
  import (4 lines). The rest of the guess did not hold up when read.

### B1: scope and audit (done 2026-12-03)

**Result.** A scoped caller cannot read or act on another caller's row through any path, and every
`act` call leaves a record. 62 tests pass (7 new, each run twice: queries on the source, and on the
in-memory copy). The guide has a runnable section for both.

```python
ann = o.scoped({"Order": {"customer_id": 1}, "Item": {"order": ...}}, actor="ann")
ann.query({"object": "Order", "select": ["count()"]})   # her orders only
ann.act("cancel_order", 9)                              # ActionRefused: no Order with id 9
```

**Code changes.**

| Change | Where |
|---|---|
| `scoped(scope, actor=)`: a view sharing the base's sources and copy; conditions only add up | `ontology.py` |
| a scoped type is a CTE named like its table, so every compiled query reads through it unchanged | `ontology.py` (`_seen_through`, `_ctes`); `query.py` untouched |
| `on_act` on `Ontology` and `load`; `act` records done / refused / failed | `ontology.py`, `__init__.py` |
| tests for each path: type, filter, aggregate, link, inverse, link table both ways, action, tools | `tests/test_scope.py` |

```mermaid
flowchart LR
  Q["query on Item"] --> P["plan + compile (unchanged)"]
  P --> S["SELECT ... FROM o__Item JOIN o__Order"]
  SC["scope: Order.customer_id = 1, Item.order = ..."] --> C["WITH o__Order AS (rows WHERE customer_id = ?),<br/>o__Item AS (rows WHERE order_id IN (SELECT id FROM o__Order))"]
  C --> S
  S --> R["rows of this caller only"]
```

An action needs no code of its own: its check reads the instance through `query`, so another caller's
row is "no Order with id 9" before any rule runs.

**Differs from the plan.**

- The call takes a dict, not keyword arguments (`scoped(Order={...})`), so a scope can be built from data
  and `actor` stays a plain argument.
- `...` on a `via` link was added: "an item is mine when its order is mine" could not be said with a value.
- A type the scope does not name stays open. The guide says to name every type that holds a caller's rows;
  a "closed unless named" mode is not built until someone needs it.

### B2: draft and check (done 2026-12-03)

**Result.** A person starts from their data instead of an empty file, and the file is checked against
the rows it describes. Gate met: the drafts of ACME (28 tables), BIRD financial and the policy shop all
load; `check` finds the six faults planted in a test database, on the source and on the in-memory copy.
71 tests pass (9 new). The guide has a runnable section.

```bash
python -m operonx_ontology draft shop.db -o shop.yaml
python -m operonx_ontology check shop.yaml shop.db
# objects.Order.key: Order: 1 row(s) repeat a id (the key), e.g. 7
# links.customer: link customer: 1 Order row(s) have a customer_id that is no Customer, e.g. 99
```

**Code changes.**

| Change | Where |
|---|---|
| `draft(source, name=)`: tables or CSV headers → YAML text, with a comment on every guess | `draft.py` (new) |
| `check()` with no argument also reads the data: keys, enums, both kinds of link | `ontology.py` (`_data_faults`) |
| `query` and the data checks share one way to run SQL over the object tables | `ontology.py` (`_execute`) |
| `python -m operonx_ontology draft\|check` | `__main__.py` (new) |
| `draft` at the top level | `__init__.py` |
| tests: draft, guesses, CSV, the three benchmark databases, planted faults, the command line | `tests/test_draft.py` |

```mermaid
flowchart LR
  D[("tables, or CSV files")] --> DR["draft"]
  DR --> Y["shop.yaml<br/>guesses marked in comments"]
  Y --> P["a person reviews: names,<br/>descriptions, rules, actions"]
  P --> C["check"]
  D --> C
  C --> F["problems: where, how many rows, examples"]
  F --> P
```

**What check found on real data.**

- ACME: three tables whose guessed key is not a key (two repeat it, one has 820 rows without it). The
  draft now tests a guessed key and writes `not a key in the data: ...` next to it.
- BIRD: `Transaction.k_symbol` holds a blank string in 53,433 rows. A blank counts as no value.
- The first draft linked any column called `name` to a table keyed by `name`. A link is now guessed only
  from a column ending in `_id` or `_identifier`, or one named like such a key of exactly one other table.

**Differs from the plan.**

- "How many rows break each rule" is not built. A rule is the condition of an action, not something every
  row must hold; counting rows that fail it would report every shipped order as a fault of `cancel_order`.
- `draft` reads SQLite and CSV. Another database raises `TypeError`; B6 (Postgres) is where that grows.
- An object type keeps the table's name (`orders` → `Orders`). Singular names are the reviewer's choice.
- A CSV draft has no binding, only a comment: the package has no CSV source.

### B3: better answers (measured 2026-12-03, nothing kept)

**Plan result.** None of the three changes gains on `inhouse` ($0), so none is in the package. The gate
did its job: no code changed.

| Change | Measured | Result |
|---|---|---|
| Examples in `context()` | built; 4 ACME questions as examples, held out of the score; 3 runs | 21, 21 and 20 of 40, against 20 of 40 without: 5 questions gained, 4 lost. Not a gain. Removed. |
| `=` without case, known values | read the 25 BIRD failures (baseline 2/27, run again today) | no failure is a value written in another case; the model already writes `'POPLATEK PO OBRATU'` and `'south Bohemia'` as stored. Not built. |
| Metrics declared once | read the 20 ACME and 25 BIRD failures | no failure is a wrong formula; ACME already declares `total_loss` and `loss_ratio` as properties and the model uses them. Not built. |

```mermaid
flowchart LR
  A[change] --> B{ACME or BIRD up,<br/>none down, at $0?}
  B -- no, all three --> C[not in the package]
  B -- yes --> D[keep]
```

**What the failures are instead** (what a later plan would aim at, not built here):

- ACME, 20 failures: the answer's shape, not its content. The reference wants the holder's or agent's id
  beside the policy number, and no row for a policy without a claim (`count(claims)` from `Policy` gives
  a row with 0; the reference joins inward and has none).
- BIRD, 25 failures: more than one step. Percentages (a conditional sum over a sum, or a rate between two sums: 8 questions), a value
  taken from another query (4), a year as a range. The model reaches for
  `count(loan_id) where status = 'C'` and for subqueries in `where`; the query language has neither.
  A conditional aggregate and arithmetic between aggregates is the change the data points at.
- With examples the weak model stops after one tool error more often (the 4 lost questions all end on
  `party.party_id`, a step that does not exist); it copied the examples' form, not their paths.

**Code changes.** None. The examples patch (model `Example`, loader check, `context.examples`, the
benchmark's hold-out) is not committed.

### B6: Postgres (measured 2026-12-03, already there; one fix)

**Plan result.** Nothing to build. The plan assumed a Postgres table is copied into SQLite before a
query. It is not: since 0.1.0 a query whose bindings are all `table` or `sql` on one source runs in that
source, whatever DB-API driver it is. What was missing was proof on a real Postgres, and the proof found
one bug.

| Measured on Postgres 16 (psycopg 3), against SQLite | Result |
|---|---|
| ACME, 44 reference queries | 44 the same rows |
| BIRD financial, 17 reference queries (1,056,320 transactions) | 17 the same rows; 2.1 s against 1.7 s in total |
| `check()` | no finding on either, as on SQLite |
| ACME file as written | fails: its bindings use SQLite's `julianday`. A binding's SQL is the author's, in the source's dialect; with that one expression rewritten, the 44 pass |
| ACME timing | 64 ms a query against 5 ms: every binding goes in as a `WITH` clause and Postgres plans them all. Small data, not chased |

```mermaid
flowchart LR
  Q[query] --> B{every binding it touches:<br/>table or sql, one source?}
  B -- yes --> S[WITH ... SELECT, run in the source<br/>SQLite, Postgres, any DB-API driver]
  B -- no: python, or two sources --> M[rows read into memory, run there]
```

**Code changes.**

| File | Change |
|---|---|
| `source.py` | `Sources.run` sends SQL with no parameters as written. A binding holding `%` (`like '%promo%'`) broke `check()` on a `%s` driver |
| `tests/test_postgres.py` | new, runs with `OPERONX_TEST_PG_DSN`: a query, a scoped query and `check()` on Postgres, with the in-memory copy forbidden |
| guide | a source is any DB-API connection; when the query runs in the database |

**Differs from the plan.** `draft` still reads SQLite and CSV only; a Postgres `draft` waits for someone
who needs it.

### B4: the Data hub (done 2026-12-03)

**Result.** The studio rail has a fifth hub, **Data**, with two tabs that are always there: Knowledge
(moved from the Flow hub) and Ontology (new, read-only). Layout rules give 0 findings at 1280/800/400
on the five views; shown on two projects (one with an ontology, one with neither); screenshots are in
studio PR #306. 761 studio tests and 230 JS tests pass; the package has 74.

```mermaid
flowchart LR
  F[shop.yaml + sources] --> A[ontology_admin_app<br/>an asgi service of the project]
  L[record_to acts.jsonl<br/>on_act] --> A
  S[studio] -- "GET /.well-known/operonx-ontology" --> A
  S -- "spec, query, check, record" --> A
  S --> T[Data hub: Knowledge, Ontology<br/>Map, Query, Check, Record]
```

**Code changes.**

| Where | Change |
|---|---|
| `operonx_ontology/admin.py` | new: `ontology_admin_app(file, sources, record=)`, contract `operonx-ontology/1` (`/spec`, `/query`, `/check`, `/record`); loads the file again when it changes; a file that does not load answers with its problems. `record_to(path)` is an `on_act` that appends JSON lines |
| `tests/test_admin.py`, guide | the contract, tested; guide section "See it in a studio" |
| studio `knowledge.py`, `access.py` | discovery takes a contract (kb or ontology); routes `/api/p/{pid}/ontology` and `/onto/{service}/...`, all read access |
| studio `ontology.js`, `project.html`, `studio.css` | the Data hub and the Ontology tab; Knowledge no longer hides when a project has no knowledge base |

**Differs from the plan.** Nothing is released: a project needs operonx-ontology 0.3.0 from PyPI to serve
the admin app, and a bump publishes, so it waits for the owner's word. The Services screen has no link
to the hub; the tab's own "Open Services" covers the other direction.

### B5: build with the assistant (built 2026-12-03; gate failed, guide fixed)

**Plan result.** The owner opens Data → Ontology, presses "Build from documents", names the documents (and
the database, when the file does not bind one yet) and the assistant takes it from there. Nothing else in the
studio edits the file. The gate of §3 ran once and failed; see "Gate" below.

```mermaid
flowchart LR
    O[owner: Build from documents<br/>docs + data] -->|one message| A[assistant]
    A -->|reads| G[guide: ontology.md →<br/>02-build-from-documents.md]
    A -->|draft, then edits| F[(ontology.yaml)]
    F -->|reloads on change| S[ontology service]
    A -->|ontology_check| S
    A -->|open_ontology| T[Ontology tab: map / check]
    S --> T
    A -->|open questions| O
```

**Code changes.**

| Where | What |
|---|---|
| Operon `operonx_ontology/guide/02-build-from-documents.md` | The method: five steps, one worked example (draft → file → check → open questions), every snippet tested. Indexed in the guide's README. |
| studio `mcp.py` | `ontology_check` (the served file: what stops it loading, or what the data does not hold to; shows the Check view) and `open_ontology` (view, object). Both are read tools. With no service they say how to check from a shell. |
| studio `guide/ontology.md`, `knowledge.md` | The assistant's page: read the package's two chapters, the six steps, the limits (`src/` is not its to edit, never write to the database, never delete a guess to pass the check). |
| studio `ontology.js` | "Build from documents": a two-field form (documents, data) in the empty state and behind one button in the tab's head. It sends one message to the assistant. |
| studio `shell.js`, `app.py` | The `open_ontology` screen action. |

**Not done.** The gate; picking files from a file browser (the form takes paths as text; the assistant's
attachments take images and text files only).

**Gate (2026-12-03): failed.** One assistant session (Claude Sonnet through the studio's assistant command,
16 turns, 46 s, $0.22) got the ACME database and its written notes and nothing else; it read neither
`examples/acme.yaml` nor `benchmarks/`.

| | hand-written file | assistant's file |
|---|---|---|
| loads, `check` | clean | clean (0 problems) |
| object types / links / properties | 6 / 8 / 41 | 28 / 34 / 162 |
| ACME arm C on `inhouse`, 3 runs | 20/44 each | 5/44 each |

What the assistant got wrong, all from one cause: it kept the draft's shape.

- One object type per table (28), where the notes talk about six things. Role, amount and lookup tables
  stayed as types of their own instead of being folded into `Policy`, `Party` and `Claim` with `sql` bindings.
- No computed measure. It said so itself: total loss, loss ratio and time to settle "are computed by queries,
  not stored, so nothing in the file defines them". The hand-written file has them as properties.
- The draft's link names (`claim_amount_claim`), not names by meaning (`holder`, `policy`).
- The file is long: some questions' prompts passed the model's 8,192-token limit.

The chapter told it to do this: "`draft` writes one object type per table", then "write objects". It had no
step for modelling. Fixed in this change: step 3, "Model what the documents talk about, not the tables" (fold
plumbing tables in with `sql`, compute the documents' measures there, name links by meaning, keep it small),
with a tested measure in the shop example; the studio's guide page says the same (studio #308).

Not done: a second build session on the fixed chapter. It is paid (about $0.25) and needs the owner's word.

