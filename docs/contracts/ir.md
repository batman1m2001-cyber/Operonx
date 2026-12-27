# Contract: the project description (IR) and the commands that serve it

Programs that show or edit an operonx project (operonx-studio, its desktop app) never
import the project. They run the project's own interpreter with one of three
commands and read the JSON it prints. This page is what they may rely on.

| Command | Prints | Version key |
|---|---|---|
| `operonx extract [DIR]` | the IR, one JSON document | `ir_version` (now **3**) |
| `operonx edit [DIR] [--apply]` | the answer to one edit read from stdin | shape below, unversioned while additive |
| `operonx doctor [DIR] --json` | one check per line of the answer | `doctor_version` (now **1**) |

All three are available from operonx **1.55.0**. A project on an older operonx has
none of them; a reader falls back to its own copy of the extractor or asks the project
to upgrade.

## Rules for readers and writers

- **stdout is the document and nothing else.** While the project's code runs, fd 1
  points at stderr, so a `print` in the project cannot corrupt the JSON.
- **A version changes when an old reader would misread the new output**: a key
  removed, renamed, or given another meaning. A reader refuses a version it does not
  know, with a message naming both versions, instead of drawing it wrong.
- **Adding a key does not change the version.** Readers ignore keys they do not know.
- **The IR is deterministic**: keys sorted, no timestamps, no object ids. Two runs over
  the same source print the same bytes, so it can be cached by file fingerprint and
  diffed.
- The test `tests/internal/ir/test_ir_shape.py` holds the IR of four small projects;
  a change to extraction fails it until the saved copy is updated on purpose.

## `operonx extract`: the IR, version 3

Exit 0 and the document on stdout, or exit 1 and the reason on stderr.

Version 3 changes one key: each of `system.entries[*].steps` is an object (below), no
longer a string; its `label` is the string version 2 gave. Every other key is as in 2.

Version 2 (operonx 2, step 3) adds the system zoom, `system`, and `source` on a held
graph. Every key of version 1 is there with the value it had: a reader of version 1
that accepts 2 reads the same project. The keys `serves`, the inline copy of a held
graph and the store lists on both sides go only once the studio reads the new ones.

| Key | What it holds |
|---|---|
| `ir_version` | `3` (`2` until a step became an object, `1` until operonx 2, step 3) |
| `project`, `description` | from `operonx.toml` `[project]` |
| `graphs` | one per graph: `name`, `entry` (`module:attr`), `description` (the docstring's first paragraph), `inputs`, `nodes`, `edges`, `entries`, `exits`, `finals`, `exports`, `variants` |
| `serves` | always empty since operonx 2 (`[[serve]]` was removed; see `services`) |
| `application`, `services`, `jobs` | `operonx.app.Application.describe()`: what the project serves and runs |
| `resources` | `keys` (declared resource names), `details` (per resource: category and non-secret fields, `${VAR}` references kept as written), `env` (`required` names, `optional` names with their defaults) |
| `stores` | every store an op reads or writes, and every `Store` the project declares: `name`, `description`, `readers`, `writers` (each `{graph or job, op}`; an operation named by `uses=`: `{entry, op}` or `{operon, op}`) |
| `zones` | the groups of flows `operonx.toml` names under `[zones]` (operonx ≥ 1.57): `name`, `flows` (graph names, each in one zone at most). Empty when the file names none: nothing is grouped by folder |
| `outside` | what the project reaches outside itself (`Outside`, operonx ≥ 1.56): `name`, `description`, `callers` (each `{graph or job, op}`) |
| `dependencies` | from `pyproject.toml` `[project]`: `declared`, `name`, `requires_python`, `dependencies`, `extras`; declarations only, never what is installed |
| `system` | the system zoom (IR 2): the project's tree. `name` (the root), `source` (`module:qualname` of the root `@operon`; `null` for an `Application`), `zones` and `entries`, below. `null` when the application could not be loaded (the reason is in the other keys' `error`) |

`system.zones`: each zone below the root, parents before children: `name`, `path`
(`root/zone/...`), `parent` (its parent's `path`), `source` (`module:qualname` of its
`@operon`), `description`. An `Application` has none.

`system.entries`: each service and job in the order it was declared: `name`, `path`
(its address: the zone's `path`, `/`, the name), `zone` (the zone's `path`), `kind`
(`service` or `job`), `trigger` (a service's listener kind: `http`, `websocket`,
`webhook`, `asgi`…; `schedule` for a job with a clock, else `null`), `graph`
(`module:qualname` of the `@graph` it runs, `null` for a job of steps or an `asgi`
service), `app` (an `asgi` service's app, `module:qualname`), `steps` (a job's steps in
order, each `{label, kind, entry, graph, graph_name}`: `label` the step's `path` when it
is an entry of its own, else `Type('name')`; `kind` `entry` for such a step, `eval` for an
`Eval`, else `job`; `entry` that entry's `path`, else `null`; `graph` the
`module:qualname` of the `@graph` the step runs, `null` for a step of steps; `graph_name`
the `name` of the top-level `graphs` record whose `entry` is that `graph`, `null` when no
record is), `schedule` (`{every or at, port}` or `null`), `on_startup` (a
service's hooks, `module:qualname`), `uses` (what a service reaches outside its graph:
an entry by its `path`, anything else `module:qualname`). A scheduled job's clock is
the job's `schedule`, not an entry of its own.

A node: `id`, `name`, `kind`, `op_type`, `block_kind`, `inputs` (each `name`, `type`, `required`,
`optional`, `default`, `binding`), `outputs`, `source` (`defined_at` and `wired_at`,
each `{file, line}`, the file relative to the project when it is inside it;
`defined_at` is a function block's function or the class of an op class the project
wrote; a held `@graph`'s nodes are `wired_at` in that `@graph`'s own body),
`resource`, `routes` (each `{condition, target}`), `graph` (a nested graph's own
`nodes`, `edges`, `entries`, `exits`, `finals`, `exports`, and from IR 2 `source`: the
`module:qualname` of the `@graph` that built it, absent for a graph written `with
GraphOp(...)` or made by the library, such as a loop), `reads`, `writes`, `calls`,
`show_keys`, `bound`, `transient`, `is_gen`, `start`, `end`, `serve_role`,
`description`, `code`. Absent keys mean "not set". `kind` is the op's class;
`block_kind` its kind of block (`operonx blocks --json` lists them), `null` for
`START`, `END` and `PARENT`. An agent's `parts` carry it too: the model `llm`, the
memory `memory`, a tool the kind of what backs it (`transform`, `graph`, `agent`,
or `tool` for an MCP server).

An edge: `id`, `from`, `to`, `kind`, `type`, `label`, `soft`, `route`, `origin`.

Added in operonx 2, step 4 (each a new key: the version stays 2):

- A node the library adds when the graph is built carries `hidden`:
  `{"role": "join", "of": <branch>}` for the node that joins a branch's arms
  (`routed.join(...)`, named `<branch>__join`), `{"role": "exit", "of": <check>}` for the
  node where a check ends its graph (`<check>__end`). Both are ordinary nodes with
  ordinary edges; `block_kind` is `branch` and `check`. A reader that does not know
  `hidden` draws them as blocks. A graph with no join and no ending check has none.
- A node whose resource is a build parameter typed `Literal[...]` carries
  `resource_candidates`: every value the parameter may take, in its order, also when the
  graph was built with one of them (then `resource` is that one).
- A graph record built with parameters (`ExecOp(graph, params=...)`) carries `params`:
  the values it was built with. One `@graph` function is one record, named after it: a job
  handed `ExecOp(g, params=...)` for a `g` a door varies adds no record beside the door's
  (its parameters are on its entry), as a job running such a `g` unbuilt adds none.
- `system.entries`: each entry carries `params` (a job's graph built with parameters; else
  `null`) and `variants` (a service's `variants=`, name to parameters; else `null`).

Added in operonx 2, step 5 (each a new key or value: the version stays 2):

- A store node (`block_kind` `store`, a function marked `@<store>.reads` / `.writes` on a
  `Store` declared with `resource=`) carries `operation`: `store`, `name`, `verb` (`read`
  or `write`), `tables`, `idempotent`, `parameters` (each `name`, `type`, `required`; the
  handle left out) and `returns`. Its `resource` is the store's, and `reads` or `writes`
  name the store, as for a 1.x mark.
- An `http` node (`block_kind` `http`, `op_type` `http`, a new value) has `resource`; its
  `calls` names each `Outside` the project declares with that resource.
- `stores`: a `Store` declared with `resource=` carries `resource` and `tables`.
  `outside`: an `Outside` declared with `resource=` carries `resource`.
- A node of a kind with verbs carries `verb`: `get`, `set` or `drop` on a `cache` node,
  `put`, `get`, `list` or `drop` on a `blob` node, `publish` or `consume` on a `queue`
  node, `read` on a `runs:` read, `stt`, `tts` or
  `vad` on a `speech` node, `read` on an `ocr` node, `send` on a `notify` node, `recall`,
  `keep` or `forget` on a `memory` node, `run` on an `agent` node. All but the agent
  have `resource` (`cache:<name>`, `blob:<name>`, `queue:<name>`,
  `runs:<job>`, and as written for `speech`, `ocr`, `notify` and `memory`). Their
  `op_type` values `speech`, `ocr`, `notify` and `memory` are new; a `vad` node takes a
  board (below).
- A `guardrail` node (`block_kind` and `op_type` `guardrail`, a new value) has `resource`
  (`guard:<name>`) and no verb.
- `resources.details`: a resource's bare `on:` key (YAML 1.1 reads it as `true`) is
  written `on`, so `notify:ops` shows `on: http:slack`.
- A node that takes a board (operonx ≥ 2.2) carries `boards`: `[{name, description, fields,
  all}]`, `fields` the fields its code names and `all` `false` when it hands the board to
  other code (it may touch more). Its input has the binding `{"kind": "board", "board":
  <name>}`: an edge to the board, not to a node. A plain `@op` that takes one has
  `block_kind` `board`. An input the run gives (`now`, `seed`) has `{"kind": "run",
  "name": ...}`. Until 2.2 these were `session` and an opaque value.
- A graph marked `@graph(lane=True)` (operonx ≥ 2.2) carries `lane: true`; a node that
  acts on its live run (`kind` `LaneOp`) carries `acts_on`, the lane's name, and `action`:
  `stop`, `hold` or `resume`.
- `system.entries`: each entry carries `items` (`{queue, resource}` when a job drains a
  queue, else `null`), `queues` (its graph's queue nodes, each `{queue, resource, verb,
  op}`) and `runs` (the `runs:` reads in its graph and its steps' graphs, each `{job,
  resource, step, op}`; `step` is the step's `path`, `null` for the entry's own graph).
- `system.queues`: each queue an entry touches: `name`, `resource`, `description`,
  `publishers` and `consumers` (each `{entry, op}`) and `drained_by` (the `path` of each
  job whose `items=` is the queue). A publisher and a drainer are the thread "this graph
  hands work to that job".
- `system.runs`: each job whose record is read: `job`, `resource`, `read_by` (each
  `{entry, step, op}`). The thread "this step reads the record of that job".
- `system.uses`: what the project's middleware and hooks reach outside any graph
  (`@operon(uses=[...])`), named as an entry's `uses` is: a function's `module:qualname`,
  an entry's `path`. Empty when the root says none.

## `operonx edit`: one typed edit

One JSON object on stdin. Actions:

| `action` | Addressed by | Arguments |
|---|---|---|
| `rename` | `graph` (manifest label) | `old`, `new` |
| `set_param` | `graph` | `op_name`, `param`, `value`, optional `add` |
| `set_resource` | `graph` | `op_name`, `resource` |
| `delete` | `graph` | `name` |
| `insert_after` | `graph` | `after`, `name`, `call` |
| `insert_between` | `graph` | `src`, `dst`, `name`, `call` |
| `set_decorator` | `file` (relative), `func` | `key` (`show_keys`, `bound` or `transient`), `value` |
| `describe_op` | `graph`, `op`, and `file` + `line` from the node's `defined_at` | (reads only) |

The answer to an edit: `file` (relative), `graph`, `action`, `changed`, `diff`
(unified, the file named `a/<file>` and `b/<file>`), `base` (sha-256 of the file's UTF-8 text before), `after` (its text after),
`scope` (`{start, end}`: the 1-based lines the edit may change) and `applied`.

With `--apply`, the request must carry `base`, the hash of the file it was previewed
on; if the file changed since, nothing is written. The result must parse as Python.
A reader that keeps its own undo history or proves the change stayed inside `scope`
does so with the file as it read it and `after`.

`describe_op` answers `decorator` (`file`, `func`, `base`, `kwargs`: each
`{literal, value, source, editable}`, and `editable`) or `null`, and
`resource_literal` (whether `resource=` is a literal that `set_resource` can repoint).

A refusal: exit 1 and `{"error": "..."}` on stdout.

## `operonx doctor --json`: what the machine lacks

`doctor_version`, `project` (absolute path), `operonx` (version), `ok`, `failed`
(names of the failed checks) and `checks`, each `{check, ok, summary, fix, ...}`.
`ok` is `true`, `false`, or `null` when the check was skipped.

| `check` | Question | Extra keys |
|---|---|---|
| `python` | the project's `.venv`, and a version `requires-python` allows? | `executable`, `version`, `in_project` |
| `manifest` | does `operonx.toml` load? | |
| `packages` | every declared dependency installed, at an allowed version? | `missing`, `wrong`, `declared` |
| `env` | every variable `resources.yaml` needs set, in the environment or `.env`? | `unset` |
| `reachable` | every resource with an address accepts a connection? (`--offline` skips it) | `resources`: each `{name, address, ok, error}` |

Only names are reported, never a value. Exit 1 when a check fails.
