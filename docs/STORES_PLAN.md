# Stores plan

**Status (2026-12-09):** approved by the owner; S1–S4 done in operonx 1.56.0 (lint rules C21–C24; `operonx init` has no store part, so it writes none; "written and never read" is shown by the studio, dashed, not by lint). Replaces the `reads=` / `writes=` of
`PROJECT_DECLARATIONS_PLAN.md`, which the owner calls a stopgap: a second list, kept by hand beside the
code, that nothing checks. Follows the studio's phase 11 (a store is a cylinder, a thread joins a flow to it).

**Why.** The studio draws every store and every thread from what a project declares. Today that is a free
string on each op. A misspelt name draws a second store; a flow and a store share a name (`prices`,
`ledger` in mr-finance); a plain op cannot say it calls something outside the project; and only
mr-finance checks its declarations, with a script of its own.

## What exists today

| thing | where | checked? |
|---|---|---|
| a store's name | `@op(reads="x", writes=["y"])`, or the same at the call | no |
| a store's description, its tables | `[stores.x]` in `operonx.toml` (optional) | no |
| a declaration matches the code | `scripts/stores.py` in mr-finance only | there only |
| something outside the project | `resource=` on an LLM op; nothing for a plain op | no |
| projects declaring stores | mr-finance 42 declarations, 8 stores · qc-snatcher 1 · callbot 0 | |

## Decisions (proposed)

- **A store is an object, declared once, where its code is.** In the feature's `store.py`:

  ```python
  from operonx import Store

  ledger = Store("ledger", "What we own and every change to it.")

  @ledger.reads
  def balance(account: str) -> float: ...        # the SQL is here, and only here

  @ledger.writes
  def add_transaction(row: dict) -> None: ...
  ```

- **An op declares nothing.** It calls `balance()` or `add_transaction()`; `operonx extract` follows the
  calls from each op's function (through the project's imports, without importing anything, as
  mr-finance's script does today) and finds which stores it reads and writes. One source of truth: the
  code. `reads=` / `writes=` go: a lint warning in 1.56, removed in the release after the three projects
  have moved.
- **Outside things are the same, with one verb.** In the feature's `source.py`:

  ```python
  from operonx import Outside

  binance = Outside("binance", "The exchange's API: balances and trades.")

  @binance.calls
  def fetch_balances() -> list[dict]: ...
  ```

  A model in `resources.yaml` is already an outside thing and needs nothing new.
- **The decorators do nothing at run time** (they return the function): no I/O is wrapped, nothing costs.
  They are marks the extractor reads.
- **Names.** A store is a noun (`ledger`); a flow says what it does (`keep_ledger`, `fetch_prices`).
  One name for a flow and a store is a lint error.
- **`[stores.x]` in `operonx.toml` goes** once a project has moved: the description is on the object.

## Parts

| part | where | what |
|---|---|---|
| S1 | operonx | `Store`, `Outside` and their decorators, exported from `operonx`. No run-time effect. |
| S2 | operonx | `operonx extract`: each op's stores and outside things by following its calls; exported in the IR where `reads` / `writes` are today (so the studio's picture needs no change for stores), plus `calls`. An op's own `reads=` / `writes=` still read, for now. |
| S3 | operonx | `operonx lint`: **C23** SQL (or a store's client) outside a `store.py` · **C24** a function in `store.py` with SQL and no `@x.reads` / `@x.writes` · **C25** a flow and a store share a name · **C26** `reads=` / `writes=` on an op (a warning: use a `Store`) · a store written and never read is a note. `--baseline` holds what a project already has. |
| S4 | operonx | Docs: guide chapter 01 (stores, outside), `PROJECT_CONVENTION.md`, `operonx init --store` writes a `store.py` with a `Store`, CHANGELOG. Released as 1.56.0. |
| S5 | studio | A thread to an outside thing from `calls`; a store's description in its card. |
| S6 | mr-finance | Each `store.py` gets its `Store` and decorators; the 42 `reads=` / `writes=` and `scripts/stores.py` removed; `[stores]` removed from `operonx.toml`; `Outside` for the APIs it calls. Flows renamed to verbs (list below). Lint clean, the picture the same as before but for the names. |
| S7 | qc-snatcher | The same; flows renamed only where a name is a store's or is not a verb. |
| S8 | callbot | The same, on the `educa-backend` machine over SSH (the checkout there is the one that counts). Gently: that machine serves; nothing heavy is run on it. |

Order: S1 → S2 → S3 → S4 (then the release) → S5 → S6 → S7 → S8.

## Status (2026-12-09)

| part | state |
|---|---|
| S1–S4 | Done, released as 1.56.0 (#389). The lint rules are **C21** SQL outside a store's module · **C22** a public function there with SQL and no mark · **C23** a flow and a store share a name · **C24** (warning) `@op(reads=, writes=)`. A module that declares a `Store` is a store's module. |
| S5 | Done in the studio: `outside` reaches the page, an outside service is drawn with its threads; a store's description was already in its card. |
| S6 | Done (mr-finance #151): eight stores, two outside services, the sixteen flows renamed (the names keep `_flow`: `answer` is an op's name). |
| S7 | Done (qc-snatcher #12): one store, `corpus`. No flow renamed: none is a store's name, and its flows' names are its jobs' and its run history's. |
| S8 | Open as a merge request into `staging` (educa-reminder-agent !145): one store, `calls`. No flow renamed, for the same reason. |

Still to do: `reads=` / `writes=` leave the library once !145 is merged and deployed (callbot's staging and production still use them until then).

## Flow renames, mr-finance (S6)

| now | becomes |
|---|---|
| `ledger` | `keep_ledger` |
| `prices` | `fetch_prices` |
| `inbox` | `take_inbox` |
| `inbox_desk` | `review_inbox` |
| `portfolio` | `show_portfolio` |
| `performance` | `measure_performance` |
| `allocation` | `plan_allocation` |
| `goals` | `track_goals` |
| `binance` | `sync_binance` |
| `import` | `preview_import` |
| `ong` | `answer` |
| `ong_stream` | `answer_stream` |
| `ong_feedback` | `rate_answer` |
| `ong_words` | `pick_words` |
| `ong_memory` | `curate_memory` |
| `ong_turns` | `log_turns` |

Run history and saved traces keep the old names; the studio shows them under the old name until they age out.

## Open questions

1. Is the old run history of mr-finance to be carried to the new names, or left to age out?
2. qc-snatcher and callbot: their renames are proposed after their flows are read (S7, S8), as a list, before anything is renamed.
