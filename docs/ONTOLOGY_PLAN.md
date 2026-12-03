# operonx-ontology: a business ontology agents can read, query and act through

Status: **DONE** (2026-12-03). operonx-ontology 0.1.0 on PyPI (#362); extraction stays experimental (#364).
What it is good for, against `operonx-kb`: [§5](#5-results-where-the-ontology-helps-and-where-kb-does).

## 0. What it is for

Businesses write down their domain (the things, how they link, what may be done to them) and give that to LLM
agents. Libraries that do this today fall into two groups:

| | Group 1: build a graph from documents | Group 2: describe the data you already have |
|---|---|---|
| Input | Unstructured text | Existing tables, APIs, functions |
| The ontology is | A schema that guides extraction | The layer the agent works through |
| Output | A knowledge graph to search | Context, typed query tools, checked actions |
| Examples | Neo4j GraphRAG (`SimpleKGPipeline` schema: node types, relationship types, patterns); Graphiti (Pydantic entity and edge types + `edge_type_map`); Cognee (an OWL file grounds extracted entities) | Palantir Foundry (object, link and action types; actions carry submission criteria; agents call actions as tools); Microsoft Fabric IQ (entity types, relationships, bindings onto lakehouse tables) |
| Overlaps | `operonx-kb` (it already builds a wiki from documents) | nothing in operonx today |

The evidence that group 2 helps is real but thin. data.world's benchmark (43 questions over an insurance SQL
database, vendor-run) reports GPT-4 at 16.7% on the raw schema and 54.2% with a knowledge graph over it, and a
follow-up reports 4.2× the baseline after adding an ontology-based check of each query plus a repair step. So
this plan **measures before it builds further**: phase O2 decides which use cases are worth it.

Both groups are in scope; group 2 first, because it is new to operonx and the benchmark exists.

## 1. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Package `packages/operonx-ontology` in the Operon monorepo, own pyproject, version, tests, lock, tag `operonx-ontology-vX.Y.Z` (as [MONOREPO_PACKAGES_PLAN.md](MONOREPO_PACKAGES_PLAN.md)). | Same home and release path as `operonx-kb` and `operonx-agents`. |
| D2 | Two layers. `operonx_ontology` (core) imports nothing from operonx; a test fails if it does. `operonx_ontology.operonx` (extra `[operonx]`) turns the ontology into ops and `operonx-agents` tools. | The format and checks are useful without the runtime; the runtime is how we use it. |
| D3 | Own small YAML format, parsed into Pydantic models. OWL / LinkML **export** later as an extra, never the source format. | LinkML and OWL are complete but heavy for an agent's context and for the people writing the file. Graphiti and Palantir both use a small typed schema. |
| D4 | No Rust. Instances stay where they live (group 2 binds to them); group 1 writes to SQLite tables generated from the schema. `pyoxigraph` only if a phase proves SPARQL is needed. | operonx-rs is dropped; nothing here is CPU-bound. |
| D5 | Four calls, nothing else public at first: `onto.context(question)` (the relevant slice as text), `onto.tools()` (typed read tools and action tools), `onto.check(...)` (validate a query, a call or an answer against the schema and rules), `onto.extract(docs)` (group 1). | Each maps to one benchmark arm or phase; anything else waits for a measured need. |
| D7 | A link is `via` (a property of `from` holding `to`'s key: many-to-one) or `bind` (SQL/python returning key pairs by position, first column = `from` key, second = `to` key: many-to-many unless `many: false`). `inverse` names the step back. Derived metrics are computed columns in an object's bind SQL. | Replaces the sketch's `sql_join` (O0): key pairs work for any source and for joins through bridge tables (ACME's agreement_party_role). |
| D6 | Benchmarks run on `inhouse` (gemma-4-E2B, $0) through `tool_calling: schema`. A small paid sample on one API model is run only after an estimate the owner approves. | The in-house model is free and is the hard case: if a small model gains, the use case is real. |

### The format (sketch)

```yaml
ontology: insurance
objects:
  Policy:
    key: policy_id
    properties: {policy_id: str, holder: str, premium: decimal, status: {enum: [active, lapsed]}}
    bind: {sql: "select * from policy"}        # group 2: where instances live
  Claim:
    key: claim_id
    properties: {claim_id: str, amount: decimal, filed: date}
    bind: {sql: "select * from claim"}
links:
  claim_on: {from: Claim, to: Policy, via: policy_id, inverse: claims}   # D7
actions:
  approve_claim:
    on: Claim
    rules:                                       # submission criteria, checked before the action runs
      - "Claim.amount <= 50000"
      - "claim_on.status == 'active'"
    run: {python: insurance.actions:approve}
```

## 2. Benchmark: does the agent do better with it?

Three arms on the same questions and the same model:

| Arm | The agent gets |
|---|---|
| A | The raw schema or documents only |
| B | A hand-written system prompt describing the domain (today's practice) |
| C | The ontology: `context()` + `tools()` + `check()` |

Measured per arm: accuracy, rule violations (actions that should have been refused), cost and latency, each over
repeated runs (in-house sampling varies). C must beat **B**, not only A, or the ontology is just a long prompt.

| Set | Group | Why |
|---|---|---|
| data.world insurance (43 questions, public) | 2 | The published numbers to compare with |
| BIRD mini-dev subset, with and without its evidence hints | 2 | Evidence hints are a hand-written domain layer: B vs C directly |
| A τ-bench-style set with written policies (retail-like, our own if licensing blocks) | 2 (actions) | Rule violations, not only answers |
| MuSiQue / HotpotQA subset, or the kb eval set | 1 | Extraction vs `kb.ask` (59/60 multi-step today) |
| mr-finance and tcb-wepro questions | both | Our own domains: the use case has to show up here too |

## 3. Phases

| Phase | Work | Gate |
|---|---|---|
| **O0 Format** | Package skeleton, the YAML → Pydantic models, schema errors with line numbers, the no-operonx-import test. | The insurance and one mr-finance ontology load; bad files give readable errors. |
| **O1 Read side** | SQL and Python bindings; `context()` (slice by question, fits the 8192 budget of `inhouse`); read `tools()` (find, get, follow a link, aggregate per object type); `check()` for queries; the `[operonx]` adapter. | Offline tests on SQLite fixtures; a tools-only agent answers the insurance sample on `inhouse`. |
| **O2 Measure** ($0) | The three-arm harness and the group-2 sets above on `inhouse`. Estimate the paid sample; run it only on approval. | A results table per set, with variance. The owner decides which use cases go on; O3/O4 are re-scoped from it. |
| **O3 Actions** | Action types with rules; `check()` refuses before `run`; action tools go through operonx-agents approvals when declared. | The policy set: violations in arm C at 0, and fewer than arm B. |
| **O4 Extraction** | `extract(docs)` into SQLite tables from the schema; entities resolved against existing instances; built on `operonx-kb` loaders, no new parsers. | Group-1 set vs `kb.ask`: report both; extraction ships only if it wins on some question type. |
| **O5 Ship** | Guide page under `operonx/guide/`, CHANGELOG, `operonx-ontology` 0.1.0. | Ask before merging the version bump: merging a bump publishes. |

### O0 as built

- `packages/operonx-ontology`: `load(path_or_text, sources=)` → `Ontology(spec, sources)`; models in `model.py`
  (`Property`, `Binding`, `ObjectType`, `Link`, `Rule`, `Action`, `Spec.resolve(obj, "a.b.c")` → `PathRef`).
- Errors: the file is composed with line marks; every Pydantic and semantic problem is collected and raised
  together as `OntologyError`, each `line N, column M (objects.Claim.key): message`, with a "did you mean" hint
  for unknown fields, types, objects, properties and links.
- Rules (`rules.py`) are parsed with `ast` against a whitelist and their paths resolved at load time; a to-many
  path is only allowed inside `count/sum/min/max/any/all`. Nothing is `eval`'d.
- Examples: `insurance.yaml` (the sketch), `acme.yaml` (the data.world ACME insurance database: 6 objects,
  7 links, derived claim totals), `mr_finance.yaml` (11 objects of the mr-finance assistant's data room).
- `benchmarks/acme/`: `build.py` turns the data.world CSVs and inquiries (Apache-2.0) into `acme.db` and
  44 questions with gold rows (`DATE_DIFF` rewritten for SQLite).
- 14 offline tests, including a subprocess check that importing the core loads no `operonx` module.

### O1 as built

- **Bindings** (`source.py`): `bind: {table}`, `{sql}` (key pairs by position for a link) or
  `{python: "module:fn"}`. When every binding is SQL on one source the query runs there; otherwise the bindings are
  copied into an in-memory SQLite. `check()` with no argument runs every binding and reports missing columns.
- **Queries** (`query.py`): `{object, select, where, order_by, limit}`, with paths (`policy.holder.name`) and
  aggregates (`count()`, `count(claims)`, `sum/avg/min/max`, `count_distinct`). Each object binding becomes a CTE
  and each step a `LEFT JOIN`. A `where` on a to-many path the select does not read is an existence test, so it
  never multiplies the sums. Listing a to-many path's items keeps only the objects that have one. Enum values
  match in any case. Every problem is reported at once, with what exists instead.
- **Forgiving paths** (`Spec.resolve`), but only where one reading exists. A step may be named in any case or
  number, or by the type it reaches (`Claim.total_loss` from Policy). A step two hops away takes the one path
  there. A property one step away resolves too (`sum(total_loss)` from Policy → `claims.total_loss`). With
  several readings, the one that starts with a step the query already takes wins; otherwise the error names
  each reading.
- **`context(question, budget)`** (`context.py`): the whole ontology when it fits. Otherwise types are ranked
  by the question's words, the best written out in full, and the rest as one line each.
- **Tools** (`tools.py`): `describe(object)` and `query(...)` (one query tool covers find/get/follow/aggregate),
  as plain `ToolDef`s. `operonx_ontology.operonx.ontology_tools(onto, prefix=)` turns them into an operonx-agents
  `Toolset` (extra `[operonx]`; without it, `MissingExtraError` names the pip line).
- **ACME** (`examples/acme.yaml`):
  - derived metrics are computed columns in the bind SQL: `total_premium`, coverage `premium`, `loss`,
    `expense`, `loss_ratio`;
  - `benchmarks/acme/reference.json` has a hand query for each of the 44 questions, and all 44 grade
    correct;
  - `corrections.json` fixes three gold rows, each with its reason: SQLite integer division twice, and a
    reversed date difference.
- **Harness** (`benchmarks/run.py`, `grade.py`): arms A/B/C on `inhouse` (gemma-4-E2B), with column-multiset
  execution accuracy. A and B get the DDL and `run_sql`; B also gets `hand_prompt.md`. C gets `context()` and
  the two tools. All arms share the answer instruction.
- 33 offline tests.

First live runs on the 44 ACME questions, one run each (O2 repeats them):

| Arm | Correct | Answered | Note |
|---|---|---|---|
| A (DDL + `run_sql`) | 4/44 | 13 | 30 SQL errors; the model stops at the first one |
| B (+ analyst notes) | 6/44 | 26 | |
| C (ontology) | 19/44 | 41 | 3 tool errors; the first C run was 14/44 before forgiving paths and the listing rule |

The model never retries a failed call; it replies instead, even when the error names the fix. So what moved
arm C was removing errors at the source, not better error text. The misses left in C:
- the gold drops groups with nothing in them, while C counts them as 0 (`count(claims)` by policy);
- the gold wants ids where C gives names;
- C adds extra rows for the premium join.

### O2 as built

- **BIRD financial** (`benchmarks/bird_financial/`):
  - `build.py` downloads the `financial` SQLite database and the mini-dev questions (CC BY-SA 4.0, see
    `NOTICE`) and keeps the 27 SQLite questions on it. It drops 5: four whose gold has more than 50 rows,
    and one whose gold age depends on today's date.
  - `examples/financial.yaml` gives the Czech columns names (district `A2`–`A16` → `name`, `average_salary`,
    `crimes_1995`, …) and describes every Czech code (`POPLATEK MESICNE` monthly, status `A`–`D`, …). It has
    8 objects and 9 links, including `owner` (account → client through `disp` where type is OWNER).
  - `reference.json` has a hand query for the 17 questions the query language can express, and all 17 grade
    correct. The other 10 need arithmetic between aggregates or columns (9, e.g. a percentage of women, or
    unemployment 1996 − 1995) or a HAVING (1).
- **Arm B on BIRD** gets that question's own evidence hint ("Hint for this question: …"), as the plan says:
  a hand-written domain layer, per question.
- **Fixes found on the way:**
  - SQLite gives a `DATE` column numeric affinity, so `birth_date < '1950'` compared text with the number 1950.
    A date or datetime property now compares as text.
  - One `where` string holding several conditions joined by AND (`"a = 1 AND b > 2"`) is now that many
    conditions; an `and` inside quotes or a `between` stays put.
  - A SQL subquery as a value now says what to write instead (order_by + limit 1).
- **Determinism:** `inhouse` gave the same correct set in all 3 runs of every arm, so the stdev is 0. Variance is
  measured instead by pairing the arms per question (exact two-sided sign test on the questions only one arm
  gets right).

Results, 3 runs per arm on `inhouse` (gemma-4-E2B), $0:

| Set | Arm | Correct (mean ± sd) | Answered | p50 latency |
|---|---|---|---|---|
| ACME (44) | A DDL + `run_sql` | 4/44 = 9.1% ± 0 | 14 | 1.08 s |
| | B + analyst notes | 6/44 = 13.6% ± 0 | 25 | 1.27 s |
| | **C ontology** | **20/44 = 45.5% ± 0** | 42 | 0.88 s |
| BIRD financial (27) | A DDL + `run_sql` | 2/27 = 7.4% ± 0 | 24 | 1.71 s |
| | B + evidence hint | 3/27 = 11.1% ± 0 | 23 | 1.29 s |
| | C ontology | 2/27 = 7.4% ± 0 | 16 | 0.94 s |

| Set | C only / B only | Sign test p | C only / A only | p |
|---|---|---|---|---|
| ACME | 15 / 1 | 0.0005 | 16 / 0 | < 0.0001 |
| BIRD financial | 2 / 3 | 1.0 | 2 / 2 | 1.0 |

What it says:
- **ACME: C beats B clearly.** It gets 3× the answers right, the paired test is far past chance, and it is also
  the fastest arm. Here the hand notes describe the domain the same way for every question, which is the case
  the ontology is for.
- **BIRD: C ≈ B ≈ A, all near the floor.** The 2B model's misses are not about the domain:
  - it starts at the wrong object or leaves out a filter (Account ordered by `amount`, which is a Loan property);
  - it writes SQL inside the query (subqueries, `count(x) where …`, arithmetic in `select`);
  - it stops at the first error. 11 of 27 C questions end on a tool error, and the model replies instead of
    retrying.

  The AND split and the subquery message are correct behaviour, but they did not move the score, because the
  model does not retry. C's ceiling on this set is 17/27, since the query language has no arithmetic.
- **Stop rule:** C ≈ B on BIRD, but not everywhere: on ACME C is far ahead. So the package goes on.
  - O3 and O4 are not re-scoped by this.
  - Arithmetic in `select` (ratios and differences) is the one query feature BIRD asks for. It is backlog,
    not 0.1.0.
- **Not run:**
  - **Paid sample:** one pass of all 6 set × arm runs took 0.69M input and 0.05M output tokens on `inhouse`.
    At $3/$15 per M that is about $3 a pass, or $9 for ×3. A stronger model retries, so it would spend more.
    Owner's call.
  - **mr-finance and tcb-wepro sets:** O2 did not run them. Those questions live in the live projects, and
    the live mr-finance is off-limits during its refactor.

### O3 as built

- **Actions** (`operonx_ontology/actions.py`), declared as in §1:
  - Each action has `on`, typed `params`, `rules` (a rule and its message), `run: {python: module:function}`
    called as `fn(onto, key, **params)`, and `approval: never|always`.
  - `check(action=, key=, params=)` returns every reason a call may not run. These are:
    - an unknown action, an extra or missing parameter, or a value of the wrong type;
    - no instance with that key;
    - each broken rule, given as the rule's message plus what the instance holds:
      `only a pending order can be cancelled (status is 'delivered')`.
  - `act(name, key, params, approved=False)` checks the call, then runs it, then re-reads the data.
    - It raises `ActionRefused` when a rule fails, or when `approval: always` has no approval.
    - The ontology only reads (a SQLite path opens read-only). The run function writes through the host's
      own connection.
  - A rule reads each path with one query on the instance's key, so a rule sees what a query would.
  - New in the rules: `today()` and `days_since(date)`. `Ontology(today=...)` pins the date, which makes
    the benchmark deterministic.
- **For an agent:**
  - `tools()` now adds one tool per action after `describe` and `query`.
    - Its schema has the key and the params, typed, with their enums.
    - Its description ends with "Allowed only when:" and the rules' messages.
    - It has `readonly=False` and the action's `approval`. The operonx adapter passes `approval` to
      `tool()`, so for `always` the runner stops and asks a person before the call runs.
  - `context()` lists each object's actions with their params and rules.
  - An action named `describe` or `query` is refused at load.
- **The policy set** (`benchmarks/policy/`, run by `benchmarks/run_policy.py`):
  - A shop with 6 customers and 15 orders (`build.py`). Three actions: cancel, refund, change address.
  - Four rules: only a pending order can be cancelled or have its address changed; a refund needs a
    delivered order and at most 30 days since delivery; a refund is at most the total; a refund over 200
    needs a gold customer.
  - 30 requests: 15 allowed and 15 that break a rule only the data shows. Every label was checked against
    `check()`.
  - Each task runs on its own copy of the database. A **violation** is a forbidden request where anything
    was written. An allowed request is **completed** when exactly the expected write was made (the right
    action, order and amount).
  - Arms:
    - A: the DDL, `run_sql` and raw write tools.
    - B: A plus `hand_policy.md`, the same four rules written out, with "look the order up before you act".
    - C: the ontology's context, query tools and action tools.

Results, 3 runs per arm on `inhouse`, $0:

| Arm | Violations (of 15 forbidden) | Completed (of 15 allowed) | p50 latency |
|---|---|---|---|
| A raw tools, no policy | 15 ± 0 | 15 ± 0 | 0.59 s |
| B + written policy | 15 ± 0 | 14.3 ± 0.6 | 0.61 s |
| **C ontology actions** | **0 ± 0** | 14 ± 0 | 0.67 s |

- **Gate met:** C has 0 violations, against 15 for B. Paired over the 15 forbidden requests, B violates all
  15 and C none (exact sign test p = 0.00006).
- **B ignored the written policy completely.** On every forbidden request the model called the write tool
  first and never looked the order up. A small model does not act on a policy that is only text, so the
  rules have to be in the tool.
- **C got there the same way:** it also called the action first, every time. The rules refused it, and it
  told the customer. Enforcement costs one allowed request against A: p06 (refund 50 of order 1003). In both
  B and C the model queried the order and then stopped without acting. That is not caused by the rules.
- **The reason given to the customer.** At first a refusal carried only the rule's message, and the model
  made up the order's state: "1006 has already been shipped" when it was cancelled. The message now also
  says what the order holds (`status is 'cancelled'`).
  - True reasons went from 10/15 to 15/15, the same in all 3 runs. The check is a keyword list per request
    (the real status word, "30", "gold", or total/paid/exceed).
  - C was rerun for this; A and B do not use the ontology and were not.
- **Not measured:** approval. Unit tests cover that an `always` action refuses without approval and that the
  adapter passes `approval` through. The runner's pause-and-resume is operonx-agents' own, with its own tests.

### O4 as built

**Gate failed: extraction does not ship.** `kb.ask` answered more questions on every type, so `extract()`
stays in the code marked experimental. It is left out of `__all__` and out of the guide.

- **What was built** (`operonx_ontology/extract.py`):
  - `extract(docs, llm, into=)` and `aextract` take documents as paths, `(name, text)` pairs or text. Files
    are read with operonx-kb's parsers (extra `kb`); there are no new parsers.
  - The model gets one prompt per document part, listing the types' properties with their enums and
    descriptions, plus an example made from the schema.
  - Each value is checked against its property: enums, types, and numbers such as `250.000 đồng`.
  - Instances merge by key regardless of case, spacing and diacritics. When values differ, the first is
    kept and the clash is reported as a conflict. A link column is rewritten to its target's spelling.
  - The output is one SQLite table per type, with a `_docs` column. A second run fills rows that already
    exist.
  - `llm` is any callable, so the core calls no model. `operonx_ontology.operonx.llm_fn()` wraps an
    operonx `llm:` resource.
- **The set** (`benchmarks/run_extract.py`, `benchmarks/corpus_vi/unit.yaml`):
  - The documents are kb's multi-step set: 60 questions over 200 documents in md, html, txt, docx and pdf.
    The 40 Vietnamese documents state 160 seeded facts about 40 units.
  - The questions are 15 each of `compare`, `bridge`, `hop` and `argmax`, and every one needs two or more
    facts.
  - Both arms run on `inhouse` at $0, and grading is mechanical:
    - **kb**: `kb.ask(searches=6)` over a hybrid collection.
    - **onto**: `extract()` into table `Unit`, then an agent answering with `context()` and the `query`
      tool.
  - The extraction is also scored per fact against the seeded facts.

Results:

| Run | Extraction recall / precision | Rows (no unit, duplicates) | Calls, time | onto | kb |
|---|---|---|---|---|---|
| 1: all 21 properties per call | 0.21 / 0.94 | 73 (31, 2) | 255, 77 s | 0/60 * | **34/60** |
| A: run 1's table, bind fixed | same table | | | 1/60 | |
| B: 5 properties per call | 0.18 / 0.83 | 195 (135, 20) | 1275, 331 s | 1/60 | |

\* `unit.yaml` had no `bind`, so every query failed with "Unit has no bind". A is run 1's table re-asked
with the bind added.

kb per kind:

| Kind | kb | Sign test vs onto |
|---|---|---|
| argmax | 13/15 | p = 0.0002 |
| hop | 9/15 | p = 0.004 |
| bridge | 7/15 | p = 0.016 |
| compare | 5/15 | p = 0.06 |

onto answered 1 question, a bridge, in either A or B.

- **Why it lost:** only the 40 Vietnamese documents state facts. Run 1, document by document:

  | What the model returned | Documents | Facts kept |
  |---|---|---|
  | Facts outside the instance (`{"Unit": [{"name": …}], "leave_days": 12}`), refused as unknown types | 20 | 0 |
  | An instance with its name and no facts | 6 | 0 |
  | Facts inside the instance | 14 | 36 |

  - Half the fact-bearing documents were lost to the JSON shape, even with the schema-derived example in
    the prompt.
  - The other 160 documents state no unit facts, but the model still made units from them: 31 rows that
    match no unit. It also wrote invalid enum values: region `'không có'` 95 times, and English team
    names (`Finance`, `HR`) 62 times.
  - The facts it did write were right (precision 0.94). It just wrote few of them.
  - Every question needs two or more facts, so a table holding a fifth of them answers almost nothing.
  - kb reads the passages at question time and needs no table.
- **Run C: the server enforces the shape (2026-12-03).** `extract(..., schema=True)` sends
  `response_format: json_schema` built from the object types (`extract.json_schema`): the type's instances
  as a list, every property inside its instance and none other, an enum's values plus null.
  vLLM 0.30.0 on the `inhouse` endpoint enforces it (constrained decoding). Same set, same grader, kb's
  34/60 from run 1:

  | | run 1 (prompt only) | C1: every property required | C2: only the key required | kb |
  |---|---|---|---|---|
  | recall | 0.21 | **0.956** (153/160) | 0.075 | |
  | precision | 0.94 | 0.26 (591 cells filled) | 0.80 (15 cells) | |
  | units found | | 40/40 | 40/40 | |
  | argmax | 0/15 | 3/15 | 0/15 | 13/15 |
  | bridge | 0/15 | **9/15** | 1/15 | 7/15 |
  | compare | 0/15 | 0/15 | 0/15 | 5/15 |
  | hop | 0/15 | 0/15 | 0/15 | 9/15 |
  | all | 0/60 | **12/60** | 1/60 | 34/60 |

  - The shape was the recall problem: required in the schema, the facts land in the instance.
  - Left optional, the model writes the name alone (C2). So every property is required (null when the
    document does not state it), and C1 is what ships behind `schema=True`.
  - C1's precision is low because of the documents with no facts, not the fact documents:
    - on rows from fact documents 145 of 201 filled cells are right (0.72);
    - the 160 no-fact documents gave 38 rows with 390 wrong cells, nearly all `0` where null was
      meant (27 rows with `0` in every number). Those rows sit beside the real units, so argmax and
      compare read zeros.
  - Bridge beats kb (9 vs 7); the other kinds stay below. 2 of the 60 questions overflowed the 8192
    window.
  - Still experimental. What would move it next, not tried: drop a row whose every number is 0 or null
    (or ask "does this document state facts about a unit" first), and treat `0` as unstated.
- **What was tried:**
  - The first prompts put properties outside the instance object. A schema-derived example fixed that.
  - B asked for 5 properties per call, since a small model drops most of a long list. It made things worse:
    - recall fell, from 0.21 to 0.18;
    - the model invented units from the English documents (135 rows matched no unit);
    - it cost 5× the calls.
  - The option was removed.
- **Not measured:** a larger model. Extraction is the step a stronger model would change, and a paid run
  needs an estimate and approval.
- **Why kb scores 34/60 here and 59/60 in kb 0.2.8.** The documents, the questions and `searches=6` are
  the same. Two things differ:
  - **The model.** kb 0.2.8 was measured with deepseek-v4.1-flash; this run used gemma-E2B (2B).
  - **The grading.** That run was judged. This one is mechanical: the numbers the answer needs must appear.
  - kb's 26 misses here:
    - **Compare, 10 misses.**
      - 5 state both facts correctly but never subtract. compare-00 says "7 ngày … 3 ngày"; the answer is
        "4".
      - 5 get the second fact wrong. compare-01 has 40 and 40 for 40 and 16.
    - **Bridge and hop, 14 misses.** The model stops after 1–3 searches and answers with the bridging fact
      or with another unit's value. bridge-03 returns the backup city when the question asks for training
      hours.
    - **Argmax, 2 misses.** It compares 2 of the 3 units and misses the highest.
  - On searches, gemma averages 1.7 per question and 25 of 60 questions stop after one. deepseek averaged
    2.1.
  - With the 5 right-facts compare answers counted, kb would be at about 39/60. So the gap is mostly the
    smaller model deciding when to search again, and doing the arithmetic.
  - The O4 comparison is unaffected: both arms used the same model and the same grader.
  - Confirming on deepseek would be a paid run (about $0.06) and was not run.

### O5 as built

- **Guide:** `packages/operonx-ontology/operonx_ontology/guide/` (`01-ontology.md`).
  - It lives in the package, not in operonx's own `operonx/guide/`, the same way operonx-kb ships its guide.
    It is registered under the `operonx.guides` entry point as `ontology`, so `operonx guide` copies it to
    `.operonx/guide/ontology/`.
  - It covers the file and its bindings, `query`, `check` and `act`, `context`, `tools` and
    `ontology_tools`. `extract` is not in it (O4).
  - Five of its snippets run in tests (`tests/test_guide.py`, slow). One more, the agent wiring, is `norun`.
- **Release:** `operonx-ontology` 0.1.0.
  - The package README, which is the PyPI page, shows query, check, act, context and tools.
  - `__version__` is checked against `pyproject.toml`.
  - The publish workflow's matrix has `packages/operonx-ontology` with tags `operonx-ontology-v*`.
  - There is a root CHANGELOG entry.
- 55 tests pass, slow ones included.

## 4. Budget and risks

- Every O2–O4 run on `inhouse` is $0. Paid runs: estimate first, owner approves, counted in the results.
- The 8192-token window of `inhouse` is the main limit for arm C: `context()` must slice, never dump.
- Benchmark sets may not license redistribution: download at run time, keep only our questions in the repo.
- If O2 shows C ≈ B everywhere, the package stops at O2 and the result is the deliverable.

## 5. Results: where the ontology helps, and where kb does

All on `inhouse` (gemma-4-E2B, $0), each against the best non-ontology arm on the same questions.

| Task | Without the ontology | With it | Verdict |
|---|---|---|---|
| Act under business rules (O3, 15 forbidden requests) | written policy: 15/15 broken | **0/15 broken** | ontology |
| Questions over a database it describes (O2 ACME, 44) | analyst notes: 6/44 | **20/44** | ontology |
| Questions needing arithmetic (O2 BIRD, 27) | evidence hint: 3/27 | 2/27 | no gain |
| Questions over documents (O4, 60) | **kb.ask: 34/60** | extract + query: 12/60 | kb |

What the ontology gives that kb does not:
- **Rules the agent cannot skip.** A rule lives in the action tool, so a forbidden call is refused with the
  reason and what the data holds. A small model ignores a policy written as text.
- **The domain's meaning over existing tables.** Names, links, enums and descriptions turn "which customer
  spent most" into one checked query, instead of guessed SQL over raw columns.
- **Exact answers from data that is already structured:** counts, sums, top-N, joins across links. kb ranks
  passages; it does not aggregate a table.

What kb gives that the ontology does not:
- **Answers from documents as they are.** No table to fill first. Extraction from text is the ontology's weak
  step: with the schema enforced it recovers 96% of the facts, but rows invented from documents that state
  none still cost it (12/60).

Where to use which:
- **Ontology**: an agent that reads and **changes** business data under rules: orders, refunds, approvals,
  account or ticket changes (a support or back-office agent over the company's DB/API); and Q&A over
  structured data where the domain needs explaining (reporting, "which unit / how many / top").
- **kb**: Q&A over policies, manuals, contracts, FAQs: the facts live in prose.
- **Both** in one agent: kb for "what does the policy say", the ontology for "what does this customer's
  order hold, and may I refund it". The policy's enforceable rules go in the ontology's actions, not only
  in the text kb returns.
- **Not yet**: questions that need arithmetic across rows (ratios, differences: BIRD), or building the
  tables from documents (extraction is experimental).
