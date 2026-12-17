"""The vocabulary of ``gen.yaml``: every section, every step kind and every field, one line each.

One table serves three readers, so none of them can drift from the others:

* the validator (:mod:`operonx.gen.spec`) refuses a field that is not here, and a required
  one that is missing;
* ``operonx gen --explain`` prints it (:func:`explain`), the whole spec's vocabulary in
  under 600 tokens: what the agent writing the spec reads instead of the cards;
* a work packet (:mod:`operonx.gen.packets`) quotes the line of its node's kind.

A step kind is a kind the library already has (:mod:`operonx.core.kinds`); its outputs are
the block's ports (``operonx blocks``) or, for the project's own code, what the spec declares.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple

__all__ = [
    "COLUMN_TYPES",
    "COMMON_STEP",
    "Field",
    "SECTIONS",
    "STEP_KINDS",
    "TYPES",
    "ARG_TYPES",
    "EXAMPLE",
    "StepKind",
    "explain",
    "kind_says",
]


@dataclass(frozen=True)
class Field:
    """One key of a mapping in the spec."""

    name: str
    says: str
    required: bool = False

    def text(self) -> str:
        return f"{self.name}{'*' if self.required else ''}"


@dataclass(frozen=True)
class StepKind:
    """A step kind: the library kind it is, what its key's value names, its own fields, and
    whether its body is the project's (a stub the generator writes once)."""

    name: str
    target: str
    fields: Tuple[Field, ...]
    owned: bool
    says: str


#: The value types of ports, graph inputs and outputs. ``?`` after one: it may be None.
TYPES: Dict[str, str] = {
    "str": "",
    "int": "0",
    "float": "0.0",
    "bool": "False",
    "list": "[]",
    "dict": "{}",
    "any": "None",
    "prompt": '{"system": "dummy", "user": "dummy"}',
}

#: Column types of a store's table, and how each is kept (sqlite / postgres).
COLUMN_TYPES: Dict[str, Tuple[str, str]] = {
    "text": ("text", "text"),
    "int": ("integer", "bigint"),
    "real": ("real", "double precision"),
    "json": ("text", "jsonb"),
}

#: A command-line option's types.
ARG_TYPES = ("str", "path", "int", "float", "flag", "choice")

COMMON_STEP: Tuple[Field, ...] = (
    Field("in", "{port: ref}; a ref is `step.port` or a graph input, `=x` a text"),
    Field("if", "bool ref: runs only then (`unless`: if false)"),
    Field("handles", "step: a transform run when that step failed for good, given `failed`"),
    Field("finally", "true: runs after END"),
    Field("default", "{port: value} when skipped"),
)

STEP_KINDS: Dict[str, StepKind] = {
    k.name: k
    for k in (
        StepKind(
            "transform",
            "function",
            (Field("out", "{name: type}", True),),
            True,
            "plain code, no I/O",
        ),
        StepKind(
            "check",
            "function",
            (
                Field("out", "{name: type} on yes; not ok or reason, its own"),
                Field("ends", "default true: a no ends the graph with `result`"),
            ),
            True,
            "yes/no and why, no I/O",
        ),
        StepKind(
            "llm",
            "resource",
            (
                Field("prompt", "ref | {system, user}; `in` fills {name}", True),
                Field("fields", '["path as name: type"]'),
                Field("parser", "json|xml|yaml"),
                Field("reask", "n"),
                Field("fallback", "[resource]"),
                Field("temperature", ""),
            ),
            False,
            "a model call",
        ),
        StepKind("embed", "resource", (), False, "in texts (list) | text"),
        StepKind(
            "decide",
            "resource",
            (Field("questions", "", True),),
            False,
            "a classifier, in state",
        ),
        StepKind(
            "http",
            "resource",
            (Field("method", "", True), Field("path", "", True)),
            False,
            "in params|query|json|headers",
        ),
        StepKind(
            "store",
            "store.operation",
            (),
            False,
            "in the operation's args",
        ),
        StepKind("graph", "graph", (), False, "another graph of the spec"),
    )
}

#: Each section of the spec: its fields. ``steps`` is described by STEP_KINDS.
SECTIONS: Dict[str, Tuple[Field, ...]] = {
    "top": (
        Field("project", "", True),
        Field("program", "x.py: a command line"),
        Field("app", "main: a service"),
        Field("requirements", "file | {file, ignore: [ids]}"),
        Field("lint", "{root: [folders the project is given, as assets]}"),
        Field("retry", "{max_attempts, initial, backoff, jitter} for each model/http"),
        Field("resources", "`cat:name: {resources.yaml fields}`, `${VAR:default}`"),
        Field("stores", ""),
        Field("graphs", ""),
        Field("jobs", ""),
        Field("commands", ""),
        Field("services", ""),
    ),
    "node": (
        Field("req", "[ids from `operonx gen --outline FILE`]"),
        Field("says", "one line"),
        Field("stage", "a label (`--status --stage M2`)"),
    ),
    "resource": (Field("option", "--flag that moves this store"),),
    "store": (
        Field("resource", "store:<name>", True),
        Field("tables", '{t: {col: "text|int|real|json [key]"}}', True),
        Field("schema", "false: the replace write makes the tables"),
        Field("reads", "{op: {from, where: [col], order, one}}"),
        Field(
            "writes",
            "{op: {fill: [t], replace, idempotent}}; an op `custom: true, args, returns` is yours",
        ),
    ),
    "read": (
        Field("from", "the table"),
        Field("where", "[column]: each an argument"),
        Field("order", "column"),
        Field("one", "true: the first row or None"),
        Field("custom", "true: a typed stub you write"),
        Field("args", "{name: type}"),
        Field("returns", "type"),
    ),
    "write": (
        Field("fill", "[table]: a list argument of rows per table"),
        Field("replace", "true: empties every table first, one transaction"),
        Field("idempotent", "true: safe to retry"),
        Field("custom", "true: a typed stub you write"),
        Field("args", "{name: type}"),
        Field("returns", "type"),
    ),
    "graph": (
        Field("in", "{param: type}"),
        Field("out", "{key: type}"),
        Field("steps", "list, run in order", True),
    ),
    "job": (
        Field("graph", "", True),
        Field("items", "hook", True),
        Field("key", "", True),
        Field("concurrency", "n | --opt"),
        Field(
            "resume",
            "--flag: skips the items the job's last run finished (a failure a handler took "
            "counts as finished); a rule of your own goes in the items hook instead",
        ),
        Field("inputs", "hook"),
        Field("shared", "[in the inputs hook gives]"),
    ),
    "command": (
        Field("args", '{--opt: "str|path|int|float|flag|choice(a,b)[!][=default]"}'),
        Field("graph", ""),
        Field("job", ""),
        Field("do", "hook: the whole command"),
        Field("before", "graph run first; the inputs hook gets its out"),
        Field("inputs", "hook: args -> graph in"),
        Field("after", "hook: -> exit status"),
        Field("exit", "{failed: n, message: said before the error}"),
        Field("modes", "{--flag: {same fields}}"),
    ),
    "service": (
        Field("http", '"POST /p"', True),
        Field("graph", "", True),
    ),
}


#: One complete spec that passes ``operonx gen`` (a test holds it to that): what
#: ``--explain`` ends with, so the vocabulary is seen used once, whole.
EXAMPLE = """\
project: reviews
program: reviews.py
requirements: {file: REQUIREMENTS.md, ignore: [0, 1]}   # ids: `operonx gen --outline REQUIREMENTS.md`
lint: {root: [assets]}                                   # a folder the requirement gives
retry: {max_attempts: "${RV_MAX_ATTEMPTS:3}", initial: 1, backoff: 2, jitter: false}
resources:                                               # fields: `operonx know resource llm:vllm`
  store:main: {api_type: sqlite, path: data/reviews.db, option: --store}
  llm:fast: {api_type: vllm, base_url: "${RV_URL:http://127.0.0.1:8765}/v1", api_key: "${RV_KEY:}", model: fast, timeout: 60}
  embed:vec: {api_type: vllm, base_url: "${RV_URL:http://127.0.0.1:8765}/v1", model: bge, dimensions: 1024}
stores:
  kb:
    resource: store:main
    tables: {notes: {id: text key, text: text, vector: json}, meta: {key: text key, value: text}}
    writes: {rebuild: {fill: [notes, meta], replace: true}}
    reads: {version: {from: meta, where: [key], one: true}}          # gives `value`: the row or None
graphs:
  ingest:
    in: {notes: list, version: str}
    steps:
      - texts: {transform: note_texts, in: {notes: notes}, out: {texts: list}, req: [2.1]}
      - vecs: {embed: vec, in: {texts: texts.texts}}                # gives embeddings
      - rows: {transform: note_rows, in: {notes: notes, vectors: vecs.embeddings, version: version}, out: {notes: list, meta: list}, req: [2]}
      - saved: {store: kb.rebuild, in: {notes: rows.notes, meta: rows.meta}}
  stored:
    steps:
      - held: {store: kb.version, in: {key: "=version"}}
  review:
    in: {review_id: str, text: str, prompt: prompt}
    out: {result: dict}
    steps:
      - gate: {check: long_enough, in: {text: text}, out: {words: int}, req: [3.1]}   # a no ends with `result`
      - ask: {llm: fast, prompt: prompt, in: {text: text}, fields: ["result.label as label: str"], parser: json, reask: 1, req: [3.2]}
      - failed: {transform: ask_failed, handles: ask, out: {error: str}, req: [3.3]}
      - final: {transform: finish, in: {review_id: review_id, label: ask.label, error: failed.error}, out: {result: dict}, req: [3.4]}
jobs:
  score: {graph: review, items: list_reviews, key: review_id, concurrency: --concurrency, inputs: shared_prompt, shared: [prompt], req: [3]}
commands:
  ingest: {args: {--store: path!, --notes: path=assets/notes.yaml}, inputs: read_notes, graph: ingest, exit: {failed: 2}, req: [2]}
  score: {args: {--input: path!, --output: path!, --store: path!, --concurrency: int=4}, before: stored, job: score,
          after: write_outputs, exit: {failed: 2, message: "the store is not built: run ingest"}, req: [3]}
  report: {args: {--run: path!}, do: make_report, req: [4]}
"""


def kind_says(kind: str) -> str:
    """One line for a step kind: what it is, what its key names, its own fields."""
    k = STEP_KINDS[kind]
    fields = ", ".join(f.text() + (f" ({f.says})" if f.says else "") for f in k.fields)
    return f"{k.name}: <{k.target}>, {k.says}" + (f"; {fields}" if fields else "")


def _line(section: str, head: str) -> str:
    fields = ", ".join(
        f"{f.text()}" + (f" ({f.says})" if f.says else "") for f in SECTIONS[section]
    )
    return f"{head}: {fields}"


def explain() -> str:
    """The spec's whole vocabulary, from this table (``operonx gen --explain``)."""
    out = [
        "# gen.yaml: the project as a map; `operonx gen` writes it. * required",
        f"types: {' '.join(TYPES)}; `T?` may be None. Any node: "
        + ", ".join(f"{f.name} {f.says}" for f in SECTIONS["node"]),
        _line("top", "top"),
        _line("resource", "resources.store:x"),
        _line("store", "stores.X"),
        _line("graph", "graphs.X"),
        "a step: `- name: {kind: target, ...}` (target: default name):",
    ]
    out += [f"- {kind_says(k)}" for k in STEP_KINDS]
    out.append("any step: " + "; ".join(f"{f.name} {f.says}" for f in COMMON_STEP))
    out.append(_line("job", "jobs.X"))
    out.append(_line("command", "commands.X"))
    out.append(_line("service", "services.X (app)"))
    out.append("a hook: `name` or `{hook: name, req, stage}` (else its user's). Bodies are yours.")
    out.append(
        "A transform or check does no I/O: a file a command names is read by its inputs hook. "
        "Every problem `operonx gen` finds is listed at once, each with its fix."
    )
    out.append("")
    out.append("## A whole spec (it passes `operonx gen`)")
    out.append(EXAMPLE.rstrip("\n"))
    return "\n".join(out)
