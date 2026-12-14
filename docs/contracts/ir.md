# Contract: the project description (IR) and the commands that serve it

Programs that show or edit an operonx project (operonx-studio, its desktop app) never
import the project. They run the project's own interpreter with one of three
commands and read the JSON it prints. This page is what they may rely on.

| Command | Prints | Version key |
|---|---|---|
| `operonx extract [DIR]` | the IR, one JSON document | `ir_version` (now **1**) |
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

## `operonx extract`: the IR, version 1

Exit 0 and the document on stdout, or exit 1 and the reason on stderr.

| Key | What it holds |
|---|---|
| `ir_version` | `1` |
| `project`, `description` | from `operonx.toml` `[project]` |
| `graphs` | one per graph: `name`, `entry` (`module:attr`), `description` (the docstring's first paragraph), `inputs`, `nodes`, `edges`, `entries`, `exits`, `finals`, `exports`, `variants` |
| `serves` | the manifest's `[[serve]]` blocks (deprecated in favour of `services`) |
| `application`, `services`, `jobs` | `operonx.app.Application.describe()`: what the project serves and runs |
| `resources` | `keys` (declared resource names), `details` (per resource: category and non-secret fields, `${VAR}` references kept as written), `env` (`required` names, `optional` names with their defaults) |
| `stores` | every store an op reads or writes, and every `Store` the project declares: `name`, `description`, `readers`, `writers` (each `{graph or job, op}`) |
| `zones` | the groups of flows `operonx.toml` names under `[zones]` (operonx ≥ 1.57): `name`, `flows` (graph names, each in one zone at most). Empty when the file names none: nothing is grouped by folder |
| `outside` | what the project reaches outside itself (`Outside`, operonx ≥ 1.56): `name`, `description`, `callers` (each `{graph or job, op}`) |
| `dependencies` | from `pyproject.toml` `[project]`: `declared`, `name`, `requires_python`, `dependencies`, `extras`; declarations only, never what is installed |

A node: `id`, `name`, `kind`, `op_type`, `block_kind`, `inputs` (each `name`, `type`, `required`,
`optional`, `default`, `binding`), `outputs`, `source` (`defined_at` and `wired_at`,
each `{file, line}`, the file relative to the project when it is inside it),
`resource`, `routes` (each `{condition, target}`), `graph` (a nested graph's own
`nodes`, `edges`, `entries`, `exits`, `finals`, `exports`), `reads`, `writes`, `calls`,
`show_keys`, `bound`, `transient`, `is_gen`, `start`, `end`, `serve_role`,
`description`, `code`. Absent keys mean "not set". `kind` is the op's class;
`block_kind` its kind of block (`operonx blocks --json` lists them), `null` for
`START`, `END` and `PARENT`. An agent's `parts` carry it too: the model `llm`, the
memory `memory`, a tool the kind of what backs it (`transform`, `graph`, `agent`,
or `tool` for an MCP server).

An edge: `id`, `from`, `to`, `kind`, `type`, `label`, `soft`, `route`, `origin`.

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
