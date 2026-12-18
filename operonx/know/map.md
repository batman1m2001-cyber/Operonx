# The operonx map; for ordinary work the one-page sheet is enough: `operonx know --sheet` (in AGENTS.md)

Do not read the library's source: ask `operonx know <Name>`.

operonx 2: a project is a tree. `@operon` (the project) > entry (`ServiceOp` waits
for callers, `JobOp` runs over a list) > graph (`@graph`: blocks wired with `>>`) >
block. Every block is exactly one kind.

## The kinds (kind (tier; verbs; resource): what it is)

<!-- kinds -->

## The three rules

1. One kind per block. All I/O goes through a typed block that names a declared
   resource. A `transform` or a `check` has no database, network, file, subprocess,
   clock or session read (lint B2).
2. Glue belongs to the block. `llm` parses its own answer and fails on its error edge.
   A `branch` joins its own arms (`.join`). A `check` that says no with a `result`
   ends its graph. No node only passes a constant or a None (B5).
3. A REST route is not a flow. One `ServiceOp` and one graph per route, never an
   `if action == ...` fan (B4).

## Pick the kind

- How long does it live? One run: `session`. May be lost, has a ttl: `cache`. The
  project's records: `store`. What an agent recalls across runs: `memory`.
- By likeness `search`, by id `fetch`, the project's rows `store`. Bytes `blob`.
- A fixed rule `check`, a trained model `decide`, a model that writes `llm`.
- Answer the caller `reply`; tell someone outside `notify`; call and use the answer
  `http`; hand work to another graph `queue`.
- A fixed path `graph`; the model picks each step `agent`.
- Changes the data `transform`; only says yes or no `check`.

## When a block fails

It does not raise. The run records it in `"$errors"` and skips what depends on it.
Wire `block.on_error(handler)`: the handler gets `failed`, a dict with `type`,
`message`, `attempts`, `block`, `kind`. `type` is one of: timeout, transport,
refused, denied, limit, not_found, conflict, invalid, internal.
Retry and timeout are set on the block (`retry=Retry(...)`) or its resource, never
a loop in code: `operonx know retry`.

## Start from the task

- A new project, or a requirement to build: `operonx know start a project from a spec`
  (`gen.yaml`, then one node at a time from its packet). Read it first.
- A program run as `python tool.py <command>`: `operonx know cli`.
- A service: `operonx know open an http endpoint`. A batch: `operonx know add a job over a list`.
- The project's tables: `operonx know add a store and its operations`.
- A case through gates and model stages, any of which may end it: `operonx know run a
  case through model stages` (the whole shape on one page).

## Look things up

- `operonx know KIND` (`operonx know llm`): the card of a kind.
- `operonx know RECIPE` (`operonx know add an llm step`): the steps of a job.
- `operonx know NAME`: any public class, function or value (`Retry`, `Store.writes`):
  signature and parameters, read from the code. A word finds its page (`cli`).
- `operonx know resource embed:vllm`: every field a resources.yaml entry of that
  category (and api_type) takes, with type and default.
- `operonx know --list`: every kind and recipe.
- `operonx blocks --json`: the registry; `operonx lint`: the rules, checked.
- Read the project's code with grep. Never write an operonx API from memory.
