"""Read ``gen.yaml`` and check it: every error at ``gen.yaml:<line>`` with the fix.

:func:`load` gives a :class:`Spec` (the checked model the emitter writes from) and the
problems found, each one line. Nothing here writes a file or imports the project.

What is checked, beyond the fields of :mod:`operonx.gen.schema`:

* every reference (``step.port``, a graph input) names something that runs before it, and
  its type fits the port it fills (``list`` into ``list``, ``int`` into ``float``, ``any``
  anywhere; a value that may be None only where the reader takes a default);
* a resource, a store operation, a graph, a hook named anywhere exists;
* a store's reads and writes name its tables and columns;
* a graph with a check that ends it gives ``result``; a job's key is one of its graph's
  inputs; a command's graph gets every input from an option or its ``inputs`` hook;
* every ``req:`` resolves in the requirements document (:mod:`operonx.gen.outline`).
"""

from __future__ import annotations

import keyword
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import yaml

from operonx.gen import schema
from operonx.gen.outline import Outline, flatten, outline, split_pointer

__all__ = [
    "Arg",
    "Command",
    "Graph",
    "Job",
    "Lit",
    "Node",
    "Op",
    "Ref",
    "Run",
    "Service",
    "Spec",
    "SpecError",
    "Step",
    "Store",
    "load",
]

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_REF = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\.([A-Za-z_][A-Za-z0-9_]*))?$")
_TYPE = re.compile(r"^([a-z]+)(\[[^\]]*\])?(\?)?$")
_ARG = re.compile(r"^(\w+)(?:\(([^)]*)\))?(!)?(?:=(.*))?$")

#: Names the generated graph module uses for itself.
RESERVED = {
    "steps", "store", "queries", "graph", "START", "END", "PARENT", "LLMOp", "EmbeddingOp",
    "DecisionOp", "Outside", "if_", "json", "asyncio", "hooks", "result", "name", "run", "main",
    "COMMANDS", "args", "inputs", "out", "job", "done", "shared", "sys", "argparse", "Path",
    "ExecOp", "JobOp", "bootstrap", "StoreConfig", "hub", "config", "ap", "sub",
}  # fmt: skip

#: A retry's fields (``operonx.core.policy.Retry``) a resources.yaml ``retry:`` takes.
RETRY_FIELDS = {"max_attempts", "initial", "backoff", "max_interval", "jitter", "min_interval"}
#: The categories a shared ``retry:`` is given to.
RETRIED = ("llm", "embed", "decide", "http")


class SpecError(Exception):
    """The spec cannot be read at all (not YAML, not a mapping)."""


# -- the model -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Ref:
    """``step.port`` (step ``""``: a graph input named ``port``)."""

    step: str
    port: str

    def __str__(self) -> str:
        return f"{self.step}.{self.port}" if self.step else self.port


@dataclass(frozen=True)
class Lit:
    """A literal value given in the spec."""

    value: Any


Value = Union[Ref, Lit]


@dataclass
class Node:
    """What every node of the map carries: its requirement pointers and its line."""

    name: str
    line: int
    req: List[str] = field(default_factory=list)
    says: str = ""
    stage: str = ""  # a label of the requirement's stage (M2); `operonx gen --status --stage M2`


@dataclass
class Step(Node):
    kind: str = ""
    target: str = ""
    graph: str = ""
    ins: Dict[str, Value] = field(default_factory=dict)
    out: Dict[str, str] = field(default_factory=dict)  # declared (transform/check)
    opts: Dict[str, Any] = field(default_factory=dict)
    cond: Optional[Tuple[Ref, bool]] = None  # (ref, wanted)
    handles: str = ""
    handler: str = ""  # the step that handles this one's failure
    final: bool = False
    default: Dict[str, Any] = field(default_factory=dict)
    ports: Dict[str, str] = field(default_factory=dict)  # every output: type
    in_types: Dict[str, str] = field(default_factory=dict)  # every input: type (optional: ?)

    @property
    def owned(self) -> bool:
        return schema.STEP_KINDS[self.kind].owned


@dataclass
class Graph(Node):
    ins: Dict[str, str] = field(default_factory=dict)
    out: Dict[str, str] = field(default_factory=dict)
    steps: List[Step] = field(default_factory=list)
    calls: List[str] = field(default_factory=list)


@dataclass
class Op(Node):
    store: str = ""
    verb: str = "read"
    custom: bool = False
    table: str = ""
    where: List[str] = field(default_factory=list)
    order: str = ""
    one: bool = False
    fill: List[str] = field(default_factory=list)
    replace: bool = False
    idempotent: bool = False
    args: Dict[str, str] = field(default_factory=dict)
    returns: str = "any"


@dataclass
class Store(Node):
    resource: str = ""
    tables: Dict[str, List[Tuple[str, str, bool]]] = field(default_factory=dict)
    schema: bool = True
    ops: Dict[str, Op] = field(default_factory=dict)
    backend: str = "sqlite"


@dataclass
class Job(Node):
    graph: str = ""
    items: str = ""
    key: str = ""
    concurrency: Union[int, str] = 4
    resume: str = ""
    inputs: str = ""
    shared: List[str] = field(default_factory=list)


@dataclass
class Arg:
    opt: str
    dest: str
    type: str
    required: bool = False
    default: Any = None
    choices: Tuple[str, ...] = ()


@dataclass
class Run:
    before: str = ""
    graph: str = ""
    job: str = ""
    do: str = ""
    inputs: str = ""
    after: str = ""
    failed: int = 1
    message: str = ""  # said before the error when the run fails (`exit: {message: ...}`)
    line: int = 0


@dataclass
class Command(Node):
    args: List[Arg] = field(default_factory=list)
    run: Run = field(default_factory=Run)
    modes: Dict[str, Run] = field(default_factory=dict)


@dataclass
class Service(Node):
    method: str = "POST"
    path: str = "/"
    graph: str = ""


@dataclass
class Hook(Node):
    """A function of the project's own that a command or a job calls."""

    role: str = ""  # inputs, after, items, do, shared
    users: List[str] = field(default_factory=list)
    before: bool = False  # an inputs/shared hook also gets the `before` graph's outputs


@dataclass
class Spec:
    path: Path
    project: str = ""
    pkg: str = ""
    program: str = ""
    app: str = ""
    requirements: Optional[Path] = None
    ignore: List[str] = field(default_factory=list)
    retry: Dict[str, Any] = field(default_factory=dict)
    resources: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    resource_nodes: Dict[str, Node] = field(default_factory=dict)
    stores: Dict[str, Store] = field(default_factory=dict)
    graphs: Dict[str, Graph] = field(default_factory=dict)
    jobs: Dict[str, Job] = field(default_factory=dict)
    commands: Dict[str, Command] = field(default_factory=dict)
    services: Dict[str, Service] = field(default_factory=dict)
    hooks: Dict[str, Hook] = field(default_factory=dict)
    outlines: Dict[str, Outline] = field(default_factory=dict)
    lint_root: List[str] = field(default_factory=list)  # folders the root may also hold (C16)
    text: str = ""

    @property
    def root(self) -> Path:
        return self.path.parent

    def nodes(self) -> List[Node]:
        """Every node of the map, in the spec's order."""
        out: List[Node] = list(self.resource_nodes.values())
        for s in self.stores.values():
            out += [s, *s.ops.values()]
        for g in self.graphs.values():
            out += [g, *g.steps]
        out += list(self.jobs.values()) + list(self.commands.values())
        out += list(self.services.values()) + list(self.hooks.values())
        return out

    def functions(self) -> Dict[str, List[Step]]:
        """The project's own step functions: name -> the steps that use it."""
        out: Dict[str, List[Step]] = {}
        for g in self.graphs.values():
            for s in g.steps:
                if s.owned:
                    out.setdefault(s.target, []).append(s)
        return out

    def op(self, dotted: str) -> Optional[Op]:
        store, _, name = dotted.partition(".")
        s = self.stores.get(store)
        return s.ops.get(name) if s else None


# -- reading YAML with its lines -------------------------------------------------------------


def _lines(node: yaml.Node, path: tuple, out: Dict[tuple, int]) -> None:
    out[path] = node.start_mark.line + 1
    if isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            key = k.value
            out[path + (key, "<key>")] = k.start_mark.line + 1
            _lines(v, path + (key,), out)
    elif isinstance(node, yaml.SequenceNode):
        for i, v in enumerate(node.value):
            _lines(v, path + (i,), out)


def _read(text: str, name: str) -> Tuple[Any, Dict[tuple, int]]:
    loader = yaml.SafeLoader(text)
    try:
        node = loader.get_single_node()
        if node is None:
            return {}, {}
        data = loader.construct_document(node)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f"{name}:{mark.line + 1}" if mark else name
        raise SpecError(f"{where}: not YAML: {getattr(e, 'problem', e)}") from e
    finally:
        loader.dispose()
    lines: Dict[tuple, int] = {}
    _lines(node, (), lines)
    return data, lines


# -- types -----------------------------------------------------------------------------------


def base(t: str) -> str:
    m = _TYPE.match(t or "any")
    return m.group(1) if m else "any"


def optional(t: str) -> bool:
    return (t or "").endswith("?")


def fits(given: str, wanted: str) -> bool:
    """A value of type *given* may fill a port of type *wanted* (None-ness aside)."""
    g, w = base(given), base(wanted)
    if "any" in (g, w) or g == w:
        return True
    if (g, w) in (("int", "float"), ("bool", "int"), ("dict", "prompt"), ("str", "prompt")):
        return True
    return w == "prompt" and g in ("str", "dict")


def _lit_type(v: Any) -> str:
    for py, name in ((bool, "bool"), (int, "int"), (float, "float"), (str, "str")):
        if isinstance(v, py):
            return name
    if isinstance(v, (list, tuple)):
        return "list"
    if isinstance(v, dict):
        return "dict"
    return "any"


_FIELD_TYPES = {"str": "str", "int": "int", "float": "float", "bool": "bool", "list": "list",
                "dict": "dict", "any": "any"}  # fmt: skip


def llm_fields(fields: Sequence[str]) -> Dict[str, str]:
    """``{output: type}`` of an llm step's ``fields``, read as LLMOp reads them."""
    from operonx.providers.parsing import ExtractField

    out = {}
    for f in fields:
        ef = ExtractField.from_string(str(f))
        t = _FIELD_TYPES.get(ef.type_hint.lower().split("[")[0], "any")
        out[ef.output_key] = t + ("?" if ef.optional else "")
    return out


# -- the checker -----------------------------------------------------------------------------


class _Checker:
    def __init__(self, path: Path, data: Any, lines: Dict[tuple, int]):
        self.path = path
        self.data = data
        self.lines = lines
        self.problems: List[str] = []
        self.notes: List[str] = []
        self.spec = Spec(path=path)

    # where and how to complain

    def line(self, where: tuple) -> int:
        while where:
            if where in self.lines:
                return self.lines[where]
            where = where[:-1]
        return 1

    def err(self, where: tuple, msg: str) -> None:
        self.problems.append(f"{self.path.name}:{self.line(where)}: {msg}")

    def note(self, where: tuple, msg: str) -> None:
        self.notes.append(f"{self.path.name}:{self.line(where)}: {msg}")

    def fields(self, where: tuple, value: Any, allowed: Sequence[schema.Field], what: str) -> dict:
        """*value* as a mapping holding only *allowed* fields (and req/says)."""
        if value is None:
            value = {}
        if not isinstance(value, dict):
            self.err(where, f"{what}: a mapping, got {type(value).__name__}")
            return {}
        names = [f.name for f in allowed] + ["req", "says", "stage"]
        for key in value:
            if key not in names:
                import difflib

                near = difflib.get_close_matches(str(key), names, n=1)
                fix = f"`{near[0]}`?" if near else f"it takes {', '.join(names)}"
                self.err(where + (key, "<key>"), f"{what}: no field `{key}`; {fix}")
        for f in allowed:
            if f.required and value.get(f.name) in (None, "", [], {}):
                self.err(where, f"{what}: `{f.name}` is required ({f.says})")
        return value

    def node(self, n: Node, where: tuple, value: dict) -> None:
        n.req = (
            flatten(value.get("req") or [])
            if not isinstance(value.get("req"), str)
            else flatten([value["req"]])
        )
        n.says = str(value.get("says") or "")
        stage = value.get("stage")
        if stage is not None and (
            not isinstance(stage, (str, int, float)) or isinstance(stage, bool)
        ):
            self.err(where + ("stage",), f"{n.name}: stage is a label (M2), got {stage!r}")
        n.stage = str(stage) if stage is not None else ""
        self._req_at[id(n)] = where

    def ident(self, where: tuple, name: Any, what: str) -> bool:
        if isinstance(name, bool) or name is None:
            self.err(
                where,
                f"{what} {name!r}: YAML reads yes/no/on/off/true/null as that; quote it or pick another name",
            )
            return False
        if not isinstance(name, str) or not _IDENT.match(name) or keyword.iskeyword(name):
            self.err(where, f"{what} {name!r}: a Python name (letters, digits, _)")
            return False
        return True

    def type_(self, where: tuple, t: Any, what: str) -> str:
        t = str(t if t is not None else "any")
        m = _TYPE.match(t)
        if not m or m.group(1) not in schema.TYPES:
            self.err(
                where, f"{what}: type {t!r} is none of {', '.join(schema.TYPES)} (`?`: may be None)"
            )
            return "any"
        return t

    def types(self, where: tuple, value: Any, what: str) -> Dict[str, str]:
        if value is None:
            return {}
        if isinstance(value, list):  # [a, b]: any
            value = {k: "any" for k in value}
        if not isinstance(value, dict):
            self.err(where, f"{what}: a mapping {{name: type}}")
            return {}
        out = {}
        for k, t in value.items():
            if self.ident(where + (k, "<key>"), k, f"{what}:"):
                out[k] = self.type_(where + (k,), t, f"{what} {k}")
        return out

    # -- the sections --------------------------------------------------------------------

    def run(self) -> Spec:
        self._req_at: Dict[int, tuple] = {}
        data = self.data
        if not isinstance(data, dict):
            raise SpecError(f"{self.path.name}:1: the spec is a mapping (project:, graphs:, ...)")
        top = self.fields((), data, schema.SECTIONS["top"], "the spec")
        sp = self.spec
        project = top.get("project")
        if project is not None and (
            not isinstance(project, str) or not re.match(r"^[A-Za-z][A-Za-z0-9_-]*$", project)
        ):
            self.err(("project",), f"project {project!r}: letters, digits, _ and -, from a letter")
        sp.project = str(project or "project")
        sp.pkg = re.sub(r"[^a-z0-9_]", "_", sp.project.lower())
        sp.program = str(top.get("program") or "")
        sp.app = str(top.get("app") or "")
        if bool(sp.program) == bool(sp.app):
            self.err(
                (),
                "say what it is: `program: <entry>.py` (a command-line program) or `app: main` (a service), one of them",
            )
        if sp.program and not re.match(r"^[a-z_][a-z0-9_]*\.py$", sp.program):
            self.err(
                ("program",),
                f"program {sp.program!r}: a file name like qc.py (a Python module name, .py)",
            )
        if sp.app and not _IDENT.match(sp.app):
            self.err(("app",), f"app {sp.app!r}: a module name (app/<name>.py)")
        self._requirements(top.get("requirements"))
        self._lint(top.get("lint"))
        self._retry(top.get("retry"))
        self._resources(top.get("resources") or {})
        for name, value in (top.get("stores") or {}).items():
            self._store(name, value)
        graphs = top.get("graphs") or {}
        if not isinstance(graphs, dict) or not graphs:
            self.err(
                ("graphs",), "graphs: at least one, `graphs: {<name>: {in: {...}, steps: [...]}}`"
            )
            graphs = {}
        for name, value in graphs.items():
            self._graph_head(name, value)
        for name in list(sp.graphs):
            self._graph_body(sp.graphs[name], graphs[name])
        self._order_graphs()
        for name, value in (top.get("jobs") or {}).items():
            self._job(name, value)
        if sp.program:
            if top.get("services"):
                self.err(
                    ("services",), "services are an app's: write `app: main` instead of `program:`"
                )
            cmds = top.get("commands") or {}
            if not cmds:
                self.err(
                    ("commands",),
                    "a program has commands: `commands: {<name>: {args: {...}, graph: <graph>}}`",
                )
            for name, value in cmds.items():
                self._command(name, value)
        else:
            if top.get("commands"):
                self.err(
                    ("commands",),
                    "commands are a program's: an app's jobs run with `operonx run <job>`; write `program: <x>.py` for a command line",
                )
            for name, value in (top.get("services") or {}).items():
                self._service(name, value)
        self._pointers()
        return sp

    def _requirements(self, value: Any) -> None:
        if value is None:
            return
        if isinstance(value, str):
            value = {"file": value}
        if not isinstance(value, dict) or not value.get("file"):
            self.err(
                ("requirements",),
                "requirements: a file (`requirements: BRD.md`) or {file, ignore: [ids]}",
            )
            return
        unknown = set(value) - {"file", "ignore"}
        if unknown:
            self.err(
                ("requirements",),
                f"requirements: no field {sorted(unknown)[0]}; it takes file, ignore",
            )
        path = (self.path.parent / str(value["file"])).resolve()
        if not path.is_file():
            self.err(
                ("requirements", "file"),
                f"requirements: {value['file']} is not a file beside {self.path.name}",
            )
            return
        self.spec.requirements = path
        self.spec.outlines[path.name] = outline(path)
        self.spec.ignore = flatten(value.get("ignore") or [])

    def _lint(self, value: Any) -> None:
        if value is None:
            return
        root = value.get("root") if isinstance(value, dict) else None
        if not isinstance(value, dict) or set(value) - {"root"} or not isinstance(root, list):
            self.err(
                ("lint",),
                "lint: {root: [assets]}: the folders the project is given that its root may hold",
            )
            return
        for name in root:
            if not isinstance(name, str) or not re.match(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$", name):
                self.err(("lint", "root"), f"lint root: {name!r} is a folder name, as assets")
                return
        self.spec.lint_root = list(root)

    def _retry(self, value: Any) -> None:
        if value is None:
            return
        if not isinstance(value, dict):
            self.err(("retry",), "retry: a mapping {max_attempts, initial, backoff, jitter}")
            return
        for k in value:
            if k not in RETRY_FIELDS:
                self.err(
                    ("retry", k, "<key>"),
                    f"retry: no field `{k}`; it takes {', '.join(sorted(RETRY_FIELDS))}",
                )
        self.spec.retry = dict(value)

    def _resources(self, value: Any) -> None:
        from operonx.know.reference import resource_fields

        if not isinstance(value, dict):
            self.err(("resources",), "resources: a mapping `category:name: {fields}`")
            return
        for key, fields in value.items():
            where = ("resources", key)
            cat, _, name = str(key).partition(":")
            if not name or not _IDENT.match(name.replace("-", "_")):
                self.err(
                    where + ("<key>",),
                    f"resource {key!r}: `category:name`, as llm:flash or store:main",
                )
                continue
            if not isinstance(fields, dict):
                self.err(where, f"{key}: a mapping of its resources.yaml fields")
                continue
            api_type = fields.get("api_type")
            try:
                known = {f for f, *_ in resource_fields(cat, str(api_type) if api_type else None)}
            except KeyError as e:
                self.err(where + ("<key>",), f"{key}: {str(e).strip(chr(34)).strip(chr(39))}")
                continue
            known |= {"rate_limit", "beside", "req", "says", "stage"}
            if cat == "store":
                known.add("option")
            for f in fields:
                if f not in known:
                    import difflib

                    near = difflib.get_close_matches(f, sorted(known), n=1)
                    fix = f"`{near[0]}`?" if near else f"`operonx know resource {cat}` lists them"
                    self.err(where + (f, "<key>"), f"{key}: no field `{f}`; {fix}")
            if cat == "store" and fields.get("option") is not None:
                if not re.match(r"^--[a-z][a-z0-9-]*$", str(fields["option"])):
                    self.err(
                        where + ("option",),
                        f"{key}: option {fields['option']!r} is a command-line option, as --store",
                    )
            self.spec.resources[key] = dict(fields)
            n = Node(name=key, line=self.line(where))
            self.node(n, where, fields)
            self.spec.resource_nodes[key] = n

    def parse_resources(self, spec: Spec) -> None:
        """Parse each resource as resources.yaml will hold it, with each ``${VAR:default}``
        read now: a field the config refuses is found here, not at the first run."""
        import tempfile

        from operonx.core.registry.resource_hub import ResourceHub
        from operonx.gen.emit import _resources

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "resources.yaml"
            path.write_text(_resources(spec), encoding="utf-8")
            hub = ResourceHub.from_yaml(path)
            for key in spec.resources:
                try:
                    hub._load_config(key)
                except Exception as e:  # noqa: BLE001 (each one is a line to fix)
                    why = getattr(e, "problems", None) or [str(e).strip(chr(34))]
                    self.err(("resources", key), f"{key}: {'; '.join(why)}")

    def _store(self, name: str, value: Any) -> None:
        where = ("stores", name)
        if not self.ident(where + ("<key>",), name, "store"):
            return
        v = self.fields(where, value, schema.SECTIONS["store"], f"store {name}")
        st = Store(name=name, line=self.line(where))
        self.node(st, where, v)
        st.resource = str(v.get("resource") or "")
        if st.resource and st.resource not in self.spec.resources:
            self.err(
                where + ("resource",),
                f"store {name}: resource {st.resource} is not under resources:; add `{st.resource}: {{api_type: sqlite, path: data/{name}.db}}`",
            )
        elif st.resource:
            st.backend = str(self.spec.resources[st.resource].get("api_type") or "sqlite")
            if not st.resource.startswith("store:"):
                self.err(
                    where + ("resource",),
                    f"store {name}: resource {st.resource} is not a store: one under store:",
                )
            elif st.backend not in ("sqlite", "postgres"):
                self.err(
                    where + ("resource",),
                    f"store {name}: gen writes SQL for sqlite and postgres, not {st.backend}; mark its operations custom",
                )
        st.schema = v.get("schema", True) is not False
        for table, cols in (v.get("tables") or {}).items():
            tw = where + ("tables", table)
            if (
                not self.ident(tw + ("<key>",), table, "table")
                or not isinstance(cols, dict)
                or not cols
            ):
                if isinstance(cols, dict) and not cols:
                    self.err(tw, f"table {table}: at least one column")
                elif not isinstance(cols, dict):
                    self.err(tw, f"table {table}: a mapping {{column: type}}")
                continue
            out = []
            for col, ctype in cols.items():
                parts = str(ctype or "text").split()
                if not self.ident(tw + (col, "<key>"), col, "column"):
                    continue
                if parts[0] not in schema.COLUMN_TYPES or any(p != "key" for p in parts[1:]):
                    self.err(
                        tw + (col,),
                        f"column {table}.{col}: {ctype!r}; a column is {' | '.join(schema.COLUMN_TYPES)}, `key` after it for the primary key",
                    )
                    continue
                out.append((col, parts[0], "key" in parts[1:]))
            st.tables[table] = out
        for verb, section in (("read", "reads"), ("write", "writes")):
            for op, ov in (v.get(section) or {}).items():
                self._op(st, verb, op, ov, where + (section, op))
        self.spec.stores[name] = st

    def _op(self, st: Store, verb: str, name: str, value: Any, where: tuple) -> None:
        if not self.ident(where + ("<key>",), name, "operation"):
            return
        v = self.fields(where, value, schema.SECTIONS[verb], f"{verb} {st.name}.{name}")
        op = Op(name=name, line=self.line(where), store=st.name, verb=verb)
        self.node(op, where, v)
        op.custom = bool(v.get("custom"))
        op.args = self.types(where + ("args",), v.get("args"), f"{name} args")
        if v.get("returns") is not None:
            op.returns = self.type_(where + ("returns",), v.get("returns"), f"{name} returns")
        cols = {t: {c: ct for c, ct, _ in cs} for t, cs in st.tables.items()}
        if op.custom:
            for k in ("from", "where", "order", "one", "fill"):
                if v.get(k) is not None:
                    self.err(
                        where + (k,), f"{st.name}.{name}: custom: you write its SQL; drop `{k}`"
                    )
        elif verb == "read":
            op.table = str(v.get("from") or "")
            if op.table not in cols:
                self.err(
                    where + ("from",),
                    f"read {st.name}.{name}: `from:` one of the tables {', '.join(cols) or '(none)'}, or `custom: true`",
                )
            else:
                op.where = [str(c) for c in (v.get("where") or [])]
                for c in op.where + ([str(v["order"])] if v.get("order") else []):
                    if c not in cols[op.table]:
                        self.err(
                            where,
                            f"read {st.name}.{name}: {op.table} has no column {c}; it has {', '.join(cols[op.table])}",
                        )
                op.order = str(v.get("order") or "")
                op.one = bool(v.get("one"))
                py = {"text": "str", "int": "int", "real": "float", "json": "any"}
                op.args = {c: py.get(cols[op.table].get(c, "text"), "any") for c in op.where}
                op.returns = "dict?" if op.one else "list"
            if v.get("args"):
                self.err(
                    where + ("args",),
                    f"read {st.name}.{name}: its arguments are its `where:` columns; `args:` is for a custom one",
                )
        else:
            op.fill = [str(t) for t in (v.get("fill") or [])]
            if not op.fill:
                self.err(
                    where,
                    f"write {st.name}.{name}: `fill: [table]` (one list of rows each), or `custom: true`",
                )
            for t in op.fill:
                if t not in cols:
                    self.err(
                        where + ("fill",),
                        f"write {st.name}.{name}: no table {t}; there are {', '.join(cols)}",
                    )
            op.args = {t: "list" for t in op.fill}
            op.returns = "int"
        op.replace = bool(v.get("replace"))
        op.idempotent = bool(v.get("idempotent"))
        if verb == "read" and (op.replace or op.idempotent):
            self.err(where, f"{st.name}.{name}: replace and idempotent are a write's")
        if st.backend == "redis" and op.replace:
            self.err(
                where + ("replace",),
                f"{st.name}.{name}: redis has no transaction, so no replace write",
            )
        if name in st.ops:
            self.err(where + ("<key>",), f"store {st.name}: two operations named {name}")
        st.ops[name] = op

    # -- graphs ----------------------------------------------------------------------------

    def _graph_head(self, name: str, value: Any) -> None:
        where = ("graphs", name)
        if not self.ident(where + ("<key>",), name, "graph") or name in RESERVED:
            if name in RESERVED:
                self.err(
                    where + ("<key>",),
                    f"graph {name}: a name the generated code uses; call it something else",
                )
            return
        if name in self.spec.stores:
            self.err(
                where + ("<key>",), f"graph {name}: a store has that name (lint C23); rename one"
            )
        v = self.fields(where, value, schema.SECTIONS["graph"], f"graph {name}")
        g = Graph(name=name, line=self.line(where))
        self.node(g, where, v)
        g.ins = self.types(where + ("in",), v.get("in"), f"graph {name} in")
        for p in g.ins:
            if p in RESERVED and p != "name":
                self.err(
                    where + ("in", p, "<key>"),
                    f"graph {name}: input {p} is a name the generated code uses; rename it",
                )
        if "name" in g.ins:
            self.err(
                where + ("in", "name", "<key>"),
                f"graph {name}: an input may not be called `name` (a job builds the graph with name=); rename it",
            )
        g.out = self.types(where + ("out",), v.get("out"), f"graph {name} out")
        self.spec.graphs[name] = g

    def _graph_body(self, g: Graph, value: dict) -> None:
        where = ("graphs", g.name, "steps")
        raw = value.get("steps") if isinstance(value, dict) else None
        if not isinstance(raw, list):
            if raw is not None:
                self.err(
                    where, f"graph {g.name}: steps is a list, `- <name>: {{<kind>: <target>, ...}}`"
                )
            return
        seen: Dict[str, Step] = {}
        for i, item in enumerate(raw):
            sw = where + (i,)
            if not isinstance(item, dict) or len(item) != 1:
                self.err(sw, f"graph {g.name}: each step is `- <name>: {{<kind>: <target>, ...}}`")
                continue
            ((sname, body),) = item.items()
            step = self._step(g, sname, body, sw + (sname,), seen)
            if step is not None:
                seen[step.name] = step
                g.steps.append(step)
        self._wire(g)

    def _step(
        self, g: Graph, name: str, body: Any, where: tuple, seen: Dict[str, Step]
    ) -> Optional[Step]:
        if not self.ident(where + ("<key>",), name, "step"):
            return None
        if name in RESERVED or name in g.ins or name in seen or name in self.spec.graphs:
            why = (
                "a name the generated code uses"
                if name in RESERVED
                else "a graph input has it"
                if name in g.ins
                else "a graph has it"
                if name in self.spec.graphs
                else "two steps have it"
            )
            self.err(where + ("<key>",), f"step {g.name}.{name}: {why}; rename the step")
            return None
        if not isinstance(body, dict):
            self.err(
                where,
                f"step {name}: a mapping {{<kind>: <target>, ...}}; kinds: {', '.join(schema.STEP_KINDS)}",
            )
            return None
        kinds = [k for k in body if k in schema.STEP_KINDS]
        if len(kinds) != 1:
            got = "none" if not kinds else ", ".join(kinds)
            self.err(
                where,
                f"step {name}: exactly one kind key ({', '.join(schema.STEP_KINDS)}); got {got}",
            )
            return None
        kind = kinds[0]
        sk = schema.STEP_KINDS[kind]
        unless = schema.Field("unless", "")  # explained beside `if`
        allowed = (schema.Field(kind, sk.target),) + sk.fields + schema.COMMON_STEP + (unless,)
        v = self.fields(where, body, allowed, f"step {name} ({kind})")
        st = Step(name=name, line=self.line(where), kind=kind, graph=g.name)
        self.node(st, where, v)
        target = v.get(kind)
        st.target = str(target if target not in (None, True, "") else name)
        if sk.owned:
            self.ident(where + (kind,), st.target, f"step {name}: function")
            if st.target in RESERVED:
                self.err(
                    where + (kind,),
                    f"step {name}: function name {st.target} is one the generated code uses",
                )
        st.opts = {f.name: v[f.name] for f in sk.fields if f.name in v}
        # inputs
        ins = v.get("in") or {}
        if not isinstance(ins, dict):
            self.err(where + ("in",), f"step {name}: in is a mapping {{port: ref}}")
            ins = {}
        for port, raw in ins.items():
            if self.ident(where + ("in", port, "<key>"), port, f"step {name}: input"):
                st.ins[port] = self._value(raw)
        if kind == "llm":
            st.ins.setdefault("prompt", self._value(st.opts.get("prompt")))
        # conditions, handlers, finally
        for key, wanted in (("if", True), ("unless", False)):
            if v.get(key) is not None:
                if st.cond is not None:
                    self.err(where + (key,), f"step {name}: `if` or `unless`, not both")
                val = self._value(v[key])
                if not isinstance(val, Ref):
                    self.err(where + (key,), f"step {name}: {key}: a bool ref (step.port)")
                else:
                    st.cond = (val, wanted)
        if v.get("handles") is not None:
            st.handles = str(v["handles"])
            if kind != "transform":
                self.err(
                    where + ("handles",),
                    f"step {name}: a handler is a transform (it gets `failed`: type, message, attempts, block, kind)",
                )
            target_step = seen.get(st.handles)
            if target_step is None:
                self.err(
                    where + ("handles",),
                    f"step {name}: handles {st.handles}, which is not a step before it",
                )
            elif target_step.handler:
                self.err(
                    where + ("handles",),
                    f"step {name}: {st.handles} has a handler already ({target_step.handler})",
                )
            else:
                target_step.handler = name
                if target_step.final:
                    self.err(
                        where + ("handles",),
                        f"step {name}: {st.handles} runs after END; a handler there is not wired",
                    )
        st.final = bool(v.get("finally"))
        st.default = dict(v.get("default") or {})
        self._step_kind(g, st, where)
        return st

    def _value(self, raw: Any) -> Value:
        if isinstance(raw, str):
            if raw.startswith("="):
                return Lit(raw[1:])
            m = _REF.match(raw)
            if m:
                return Ref(m.group(1), m.group(2)) if m.group(2) else Ref("", m.group(1))
        return Lit(raw)

    def _step_kind(self, g: Graph, st: Step, where: tuple) -> None:
        """The step's outputs, and what its kind asks of its inputs and options."""
        k = st.kind
        o = st.opts
        if k == "transform":
            st.out = self.types(where + ("out",), o.get("out"), f"step {st.name} out")
            st.ports = dict(st.out)
            if st.handles:
                st.ins.setdefault("failed", Lit(None))
        elif k == "check":
            st.out = self.types(where + ("out",), o.get("out"), f"step {st.name} out")
            if o.get("ends", True) is False and st.out:
                self.err(
                    where + ("out",),
                    f"step {st.name}: a check with `ends: false` only says ok/reason; drop out:",
                )
            taken = [k for k in st.out if k in ("ok", "reason")]
            if taken:
                self.err(
                    where + ("out",),
                    f"step {st.name}: `{taken[0]}` is the check's own output (ok, reason); name it otherwise, as {st.name}_{taken[0]}",
                )
            st.ports = {"ok": "bool", "reason": "str", **st.out}
        elif k == "llm":
            if st.target not in self._names("llm"):
                self._missing(where + ("llm",), "llm", st.target)
            for fb in o.get("fallback") or []:
                if str(fb) not in self._names("llm"):
                    self._missing(where + ("fallback",), "llm", str(fb))
            fields = o.get("fields") or []
            if not isinstance(fields, list):
                self.err(
                    where + ("fields",),
                    f'step {st.name}: fields is a list, as ["result.violation as violation: bool"]',
                )
                fields = []
            try:
                parsed = llm_fields(fields)
            except ValueError as e:
                self.err(where + ("fields",), f"step {st.name}: {e}")
                parsed = {}
            parser = o.get("parser")
            if parser is not None and parser not in ("json", "xml", "yaml"):
                self.err(where + ("parser",), f"step {st.name}: parser is json, xml or yaml")
            if parser and not fields:
                self.err(
                    where + ("parser",),
                    f"step {st.name}: a parser reads `fields:`; add them or drop the parser",
                )
            reask = o.get("reask")
            if reask is not None and (not isinstance(reask, int) or reask < 0):
                self.err(where + ("reask",), f"step {st.name}: reask is a count, 0 or more")
            if reask and not fields:
                self.err(
                    where + ("reask",),
                    f"step {st.name}: reask asks again when `fields:` cannot be read; add fields",
                )
            st.ports = {
                "content": "str",
                "usage": "dict",
                "model_used": "str",
                "cost_usd": "float",
                **parsed,
            }
        elif k == "embed":
            if st.target not in self._names("embed"):
                self._missing(where + ("embed",), "embed", st.target)
            given = set(st.ins)
            if given not in ({"texts"}, {"text"}):
                self.err(
                    where + ("in",),
                    f"step {st.name}: an embed step reads `texts` (a list) or `text` (one), not {', '.join(sorted(given)) or 'nothing'}",
                )
            st.ports = {"embeddings": "list"} if "texts" in given else {"embedding": "list"}
        elif k == "decide":
            if st.target not in self._names("decide"):
                self._missing(where + ("decide",), "decide", st.target)
            if set(st.ins) - {"state", "assets"} or "state" not in st.ins:
                self.err(
                    where + ("in",), f"step {st.name}: a decide step reads `state` (and `assets`)"
                )
            if not isinstance(o.get("questions"), dict):
                self.err(
                    where + ("questions",),
                    f"step {st.name}: questions: {{name: {{type: noul, instructions: ...}}}}",
                )
            st.ports = {
                "answers": "dict",
                "usage": "dict",
                "model_used": "str",
                "cost_usd": "float",
            }
        elif k == "http":
            if st.target not in self._names("http"):
                self._missing(where + ("http",), "http", st.target)
            bad = set(st.ins) - {"params", "query", "json", "body", "headers"}
            if bad:
                self.err(
                    where + ("in",),
                    f"step {st.name}: an http step reads params, query, json, body, headers; not {', '.join(sorted(bad))}",
                )
            st.ports = {"status": "int", "body": "any", "headers": "dict"}
        elif k == "store":
            op = self.spec.op(st.target)
            if op is None:
                have = [f"{s}.{o}" for s, sv in self.spec.stores.items() for o in sv.ops]
                self.err(
                    where + ("store",),
                    f"step {st.name}: no store operation {st.target}; there are {', '.join(have) or 'none (stores:)'}",
                )
            else:
                for port in st.ins:
                    if port not in op.args:
                        self.err(
                            where + ("in", port, "<key>"),
                            f"step {st.name}: {st.target} takes {', '.join(op.args) or 'nothing'}, not {port}",
                        )
                for arg in op.args:
                    if arg not in st.ins:
                        self.err(
                            where + ("in",),
                            f"step {st.name}: {st.target} needs `{arg}` ({op.args[arg]})",
                        )
                st.ports = {"value": op.returns}
        elif k == "graph":
            sub = self.spec.graphs.get(st.target)
            if sub is None:
                self.err(where + ("graph",), f"step {st.name}: no graph {st.target}")
            elif sub.name == g.name:
                self.err(where + ("graph",), f"step {st.name}: graph {g.name} cannot run itself")
            else:
                g.calls.append(sub.name)
                for port in st.ins:
                    if port not in sub.ins:
                        self.err(
                            where + ("in", port, "<key>"),
                            f"step {st.name}: graph {sub.name} takes {', '.join(sub.ins) or 'nothing'}, not {port}",
                        )
                for p in sub.ins:
                    if p not in st.ins:
                        self.err(where + ("in",), f"step {st.name}: graph {sub.name} needs `{p}`")
                # its outputs are known once its own steps are read
                self._later.append((st, sub))

    _later: List[Tuple[Step, Graph]] = []

    def _names(self, cat: str) -> List[str]:
        return [k.partition(":")[2] for k in self.spec.resources if k.startswith(cat + ":")]

    def _missing(self, where: tuple, cat: str, name: str) -> None:
        have = ", ".join(self._names(cat)) or "none"
        self.err(
            where,
            f"no resource {cat}:{name} under resources: (there are: {have}); add `{cat}:{name}: {{api_type: ..., model: ...}}`",
        )

    def _type_of(self, g: Graph, steps: Dict[str, Step], ref: Ref) -> Optional[str]:
        if not ref.step:
            return g.ins.get(ref.port)
        s = steps.get(ref.step)
        if s is None:
            return None
        return s.ports.get(ref.port)

    def _wire(self, g: Graph) -> None:
        """Every input of every step resolves to something before it, of a fitting type."""
        before: Dict[str, Step] = {}
        main = [s for s in g.steps if not s.final]
        for idx, st in enumerate(g.steps):
            where = ("graphs", g.name, "steps", g.steps.index(st), st.name)
            for port, val in st.ins.items():
                if isinstance(val, Lit):
                    st.in_types[port] = _lit_type(val.value) if val.value is not None else "dict"
                    if st.handles and port == "failed":
                        st.in_types[port] = "dict"
                    continue
                self._check_ref(g, before, st, port, val, where + ("in", port))
            if st.cond:
                ref, _ = st.cond
                t = self._check_ref(g, before, st, None, ref, where + ("if",))
                if t is not None and base(t) not in ("bool", "any"):
                    self.err(
                        where + ("if",), f"step {st.name}: if {ref} is {t}; a condition is a bool"
                    )
            for port in st.default:
                if st.ports and port not in st.ports:
                    self.err(
                        where + ("default",),
                        f"step {st.name}: default for {port}, which it does not give ({', '.join(st.ports)})",
                    )
            before[st.name] = st
        if not main:
            self.err(("graphs", g.name, "steps"), f"graph {g.name}: no step to run")
            return
        last = main[-1]
        if last.cond or last.handler or last.handles:
            self.err(
                ("graphs", g.name, "steps"),
                f"graph {g.name}: its last step {last.name} gives the graph's output, so it runs always: add a step after it that gathers the outputs",
            )
        for st in main:
            if st.handler and st is last:
                self.err(
                    ("graphs", g.name),
                    f"graph {g.name}: {st.name} has a handler but no step after it for both to lead to",
                )
        ends = [s for s in main if s.kind == "check" and s.opts.get("ends", True) is not False]
        if ends and "result" not in (g.out or last.ports):
            self.err(
                ("graphs", g.name, "out"),
                f"graph {g.name}: check {ends[0].name} ends it with `result`, so the graph gives `result` too: `out: {{result: dict}}`, and its last step returns it",
            )
        for key, t in g.out.items():
            have = last.ports.get(key) if last.ports else None
            if have is None and last.kind != "graph":
                self.err(
                    ("graphs", g.name, "out"),
                    f"graph {g.name}: out {key} is not given by its last step {last.name} ({', '.join(last.ports) or 'nothing'})",
                )

    def _check_ref(
        self,
        g: Graph,
        before: Dict[str, Step],
        st: Step,
        port: Optional[str],
        ref: Ref,
        where: tuple,
    ) -> Optional[str]:
        what = f"step {st.name}" + (f" in {port}" if port else "")
        if not ref.step:
            if ref.port not in g.ins:
                near = [s for s in before] + list(g.ins)
                self.err(
                    where,
                    f"{what}: {ref.port} is no input of graph {g.name} ({', '.join(g.ins) or 'none'}) nor `step.port`; a text is written `={ref.port}`"
                    if ref.port not in near
                    else f"{what}: {ref.port} is a step: name its port, {ref.port}.<port>",
                )
                return None
            t = g.ins[ref.port]
        else:
            src = before.get(ref.step)
            if src is None:
                later = any(s.name == ref.step for s in g.steps)
                fix = (
                    "move this step after it" if later else f"no step {ref.step} in graph {g.name}"
                )
                self.err(where, f"{what}: reads {ref}, but {ref.step} has not run before it: {fix}")
                return None
            if src.final and not st.final:
                self.err(where, f"{what}: reads {ref}, which runs after END")
                return None
            if src.kind == "graph" and not src.ports:
                return "any"  # its graph's outputs are filled in after
            t = src.ports.get(ref.port)
            if t is None:
                self.err(
                    where,
                    f"{what}: {src.name} ({src.kind}) gives {', '.join(src.ports) or 'nothing'}; not {ref.port}",
                )
                return None
            idx = {s.name: i for i, s in enumerate(g.steps)}
            main = [s.name for s in g.steps if not s.final and not s.handles]
            if src.handles:  # a handler's value: only the step both lead to
                handled = src.handles
                nxt = _next_main(g, handled)
                if st.name != nxt and not st.final:
                    self.err(
                        where,
                        f"{what}: reads {ref}, a handler's value: only {nxt or 'the step after ' + handled} (where {handled} and its handler both lead) may read it; pass it on from there",
                    )
                t = _opt(t)
            elif src.handler:
                nxt = _next_main(g, src.name)
                if st.name != nxt and not st.final:
                    self.err(
                        where,
                        f"{what}: reads {ref}, but {src.name} may fail (its handler is {src.handler}): only {nxt} reads it, with a default; pass it on from there",
                    )
                t = _opt(t)
            elif src.cond:
                t = _opt(t) if ref.port not in src.default else t
            if st.final:
                t = _opt(t)
            del idx, main
        if port is not None:
            st.in_types[port] = t
        return t

    def _order_graphs(self) -> None:
        for st, sub in self._later:
            st.ports = (
                dict(sub.out)
                if sub.out
                else (
                    dict(
                        next(
                            (s for s in reversed(sub.steps) if not s.final), Step(name="", line=0)
                        ).ports
                    )
                )
            )
        # a reference to a sub-graph's output, now known
        for g in self.spec.graphs.values():
            steps = {s.name: s for s in g.steps}
            for st in g.steps:
                for port, val in st.ins.items():
                    if (
                        isinstance(val, Ref)
                        and val.step in steps
                        and steps[val.step].kind == "graph"
                    ):
                        src = steps[val.step]
                        if src.ports and val.port not in src.ports:
                            self.err(
                                ("graphs", g.name, "steps", g.steps.index(st), st.name, "in", port),
                                f"step {st.name}: graph {src.target} gives {', '.join(src.ports)}; not {val.port}",
                            )
                        elif src.ports:
                            st.in_types[port] = src.ports[val.port]
        self._types_fit()
        # a graph calling graphs: each before its caller, no loop
        order: List[str] = []
        state: Dict[str, int] = {}

        def visit(n: str, trail: List[str]) -> None:
            if state.get(n) == 2:
                return
            if state.get(n) == 1:
                self.err(
                    ("graphs", n), f"graph {n}: runs itself through {' -> '.join(trail + [n])}"
                )
                return
            state[n] = 1
            for c in self.spec.graphs[n].calls:
                if c in self.spec.graphs:
                    visit(c, trail + [n])
            state[n] = 2
            order.append(n)

        for n in list(self.spec.graphs):
            visit(n, [])
        self.spec.graphs = {n: self.spec.graphs[n] for n in order}

    def _types_fit(self) -> None:
        """A function used by several steps is one signature; a library port gets its type."""
        for fn, users in self.spec.functions().items():
            first = users[0]
            for other in users[1:]:
                if (
                    other.kind != first.kind
                    or set(other.ins) != set(first.ins)
                    or other.out != first.out
                ):
                    self.err(
                        (
                            "graphs",
                            other.graph,
                            "steps",
                            self.spec.graphs[other.graph].steps.index(other),
                            other.name,
                        ),
                        f"step {other.name}: function {fn} is also step {first.graph}.{first.name} with other inputs or outputs; one function, one signature (or name another with `{other.kind}: <function>`)",
                    )
                for p, t in other.in_types.items():
                    if (
                        p in first.in_types
                        and not fits(t, first.in_types[p])
                        and not fits(first.in_types[p], t)
                    ):
                        self.err(
                            ("graphs", other.graph),
                            f"step {other.name}: {fn}'s {p} is {first.in_types[p]} at {first.graph}.{first.name} and {t} here",
                        )
        for g in self.spec.graphs.values():
            for st in g.steps:
                where = ("graphs", g.name, "steps", g.steps.index(st), st.name, "in")
                wanted: Dict[str, str] = {}
                if st.kind == "store":
                    op = self.spec.op(st.target)
                    wanted = dict(op.args) if op else {}
                elif st.kind == "graph" and st.target in self.spec.graphs:
                    wanted = dict(self.spec.graphs[st.target].ins)
                elif st.kind == "embed":
                    wanted = {"texts": "list", "text": "str"}
                elif st.kind == "llm":
                    wanted = {"prompt": "prompt"}
                for port, t in st.in_types.items():
                    w = wanted.get(port)
                    if w and not fits(t, w):
                        src = st.ins[port]
                        fix = (
                            f"declare {src} as {w} where it is made, or convert it in a transform between"
                            if isinstance(src, Ref)
                            else f"give a {w}"
                        )
                        self.err(
                            where + (port,),
                            f"step {st.name}: {port} wants {w}, gets {t} from {src if isinstance(src, Ref) else 'a literal'}; {fix}",
                        )

    # -- entries ---------------------------------------------------------------------------

    def _hook(self, name: Any, role: str, user: str, where: tuple, before: bool = False) -> str:
        """A hook named (``after: score_record``) or with its own node fields (``after:
        {hook: score_record, req: [11.3], stage: M3}``); with no ``req:`` it takes its user's."""
        if name is None:
            return ""
        own: dict = {}
        if isinstance(name, dict):
            own = self.fields(where, name, (schema.Field("hook", "", True),), f"{role} hook")
            name = own.get("hook")
        if not self.ident(where, name, "hook"):
            return ""
        h = self.spec.hooks.get(name)
        if h is None:
            h = self.spec.hooks[name] = Hook(
                name=name, line=self.line(where), role=role, before=before
            )
            self.node(h, where, own)
        elif own:
            self.node(h, where, own)
        if h.role != role or h.before != before:
            self.err(
                where,
                f"hook {name} is used elsewhere with another signature (as `{h.role}`{', after a before: graph' if h.before else ''}); name another",
            )
        h.users.append(user)
        if name in self.spec.functions():
            self.err(where, f"hook {name}: a step function has that name")
        return name

    def _job(self, name: str, value: Any) -> None:
        where = ("jobs", name)
        if not self.ident(where + ("<key>",), name, "job"):
            return
        v = self.fields(where, value, schema.SECTIONS["job"], f"job {name}")
        j = Job(name=name, line=self.line(where))
        self.node(j, where, v)
        j.graph = str(v.get("graph") or "")
        g = self.spec.graphs.get(j.graph)
        if j.graph and g is None:
            self.err(
                where + ("graph",),
                f"job {name}: no graph {j.graph}; there are {', '.join(self.spec.graphs)}",
            )
        j.items = self._hook(v.get("items"), "items", f"job {name}", where + ("items",))
        j.inputs = self._hook(v.get("inputs"), "shared", f"job {name}", where + ("inputs",))
        j.shared = [str(x) for x in (v.get("shared") or [])]
        if bool(j.shared) != bool(j.inputs):
            self.err(
                where,
                f"job {name}: `inputs: <hook>` and `shared: [graph inputs]` go together: the hook gives those once, the items the rest",
            )
        for p in j.shared:
            if g is not None and p not in g.ins:
                self.err(
                    where + ("shared",), f"job {name}: shared {p} is no input of graph {g.name}"
                )
        j.key = str(v.get("key") or "")
        if j.key in j.shared:
            self.err(where + ("key",), f"job {name}: the key {j.key} is each item's, not shared")
        if g is not None and j.key and j.key not in g.ins:
            self.err(
                where + ("key",),
                f"job {name}: key {j.key} is no input of graph {g.name} ({', '.join(g.ins)}); a dict item fills the graph's inputs by name, the key too",
            )
        c = v.get("concurrency", 4)
        if not (isinstance(c, int) and c > 0) and not (isinstance(c, str) and c.startswith("--")):
            self.err(
                where + ("concurrency",),
                f"job {name}: concurrency is a number or a command's --option",
            )
        j.concurrency = c
        j.resume = str(v.get("resume") or "")
        if j.resume and not j.resume.startswith("--"):
            self.err(where + ("resume",), f"job {name}: resume names a command's --flag")
        if self.spec.app and (isinstance(c, str) or j.resume):
            self.err(
                where,
                f"job {name}: an app's job takes no command option; `operonx run {name} --resume` resumes it",
            )
        self.spec.jobs[name] = j

    def _args(self, cmd: Command, value: Any, where: tuple) -> None:
        if value is None:
            return
        if not isinstance(value, dict):
            self.err(where, f'command {cmd.name}: args is a mapping {{--opt: "type[!][=default]"}}')
            return
        for opt, t in value.items():
            aw = where + (opt,)
            if not re.match(r"^--[a-z][a-z0-9-]*$", str(opt)):
                self.err(aw + ("<key>",), f"command {cmd.name}: option {opt!r} is written --name")
                continue
            m = _ARG.match(str(t if t is not None else "str").replace(" ", ""))
            if not m or m.group(1) not in schema.ARG_TYPES:
                self.err(
                    aw,
                    f"command {cmd.name} {opt}: {t!r}; an option is {' | '.join(schema.ARG_TYPES)}, `!` required, `=x` its default, as `path!` or `int=4` or `choice(a,b)=a`",
                )
                continue
            kind, choices, req, default = m.group(1), m.group(2), bool(m.group(3)), m.group(4)
            dest = opt[2:].replace("-", "_")
            arg = Arg(opt=opt, dest=dest, type=kind, required=req)
            if kind == "choice":
                arg.choices = tuple(c for c in (choices or "").split(",") if c)
                if not arg.choices:
                    self.err(aw, f"command {cmd.name} {opt}: choice(a,b) names its choices")
            if default is not None:
                try:
                    arg.default = {"int": int, "float": float}.get(kind, str)(default)
                except ValueError:
                    self.err(aw, f"command {cmd.name} {opt}: default {default!r} is not {kind}")
                if req:
                    self.err(aw, f"command {cmd.name} {opt}: required (!) or a default, not both")
                if kind == "flag":
                    self.err(aw, f"command {cmd.name} {opt}: a flag has no default")
                if arg.choices and default not in arg.choices:
                    self.err(
                        aw,
                        f"command {cmd.name} {opt}: default {default} is none of {', '.join(arg.choices)}",
                    )
            cmd.args.append(arg)

    def _run(self, cmd: Command, v: dict, where: tuple, label: str) -> Run:
        r = Run(line=self.line(where))
        which = [k for k in ("graph", "job", "do") if v.get(k)]
        if len(which) != 1:
            self.err(where, f"{label}: one of graph, job, do (a hook that is the whole command)")
            return r
        r.failed = (
            int((v.get("exit") or {}).get("failed", 1)) if isinstance(v.get("exit"), dict) else 1
        )
        if isinstance(v.get("exit"), dict) and v["exit"].get("message") is not None:
            r.message = str(v["exit"]["message"])
        dests = {a.dest: a for a in cmd.args}
        if v.get("do"):
            r.do = self._hook(v["do"], "do", label, where + ("do",))
            for k in ("inputs", "after"):
                if v.get(k):
                    self.err(where + (k,), f"{label}: a `do` hook is the whole command; drop {k}")
            return r
        if v.get("before"):
            r.before = str(v["before"])
            bg = self.spec.graphs.get(r.before)
            if bg is None:
                self.err(where + ("before",), f"{label}: before names a graph; no graph {r.before}")
            elif bg.ins:
                self.err(
                    where + ("before",),
                    f"{label}: graph {r.before} runs before with no inputs; it takes {', '.join(bg.ins)}",
                )
            if not v.get("inputs") and not (
                v.get("job") and (self.spec.jobs.get(str(v["job"])) or Job(name="", line=0)).inputs
            ):
                self.err(
                    where + ("before",),
                    f"{label}: what `before` gives is read by an inputs hook: add `inputs: <hook>` (a job's: the job's inputs)",
                )
            if v.get("job") and str(v["job"]) in self.spec.jobs:
                j = self.spec.jobs[str(v["job"])]
                if j.inputs in self.spec.hooks:
                    self.spec.hooks[j.inputs].before = True
        r.inputs = self._hook(
            v.get("inputs"), "inputs", label, where + ("inputs",), before=bool(r.before)
        )
        r.after = self._hook(v.get("after"), "after", label, where + ("after",))
        if v.get("graph"):
            r.graph = str(v["graph"])
            g = self.spec.graphs.get(r.graph)
            if g is None:
                self.err(
                    where + ("graph",),
                    f"{label}: no graph {r.graph}; there are {', '.join(self.spec.graphs)}",
                )
            elif not r.inputs:
                for p in g.ins:
                    if p not in dests:
                        self.err(
                            where,
                            f"{label}: graph {g.name} needs `{p}`, which no option gives: add `--{p.replace('_', '-')}` to args, or an `inputs: <hook>` that makes the graph's inputs",
                        )
                    elif dests[p].type == "path":
                        no_io = [
                            s
                            for s in g.steps
                            if s.kind in ("transform", "check")
                            and any(isinstance(x, Ref) and x == Ref("", p) for x in s.ins.values())
                        ]
                        if no_io:
                            self.err(
                                where,
                                f"{label}: {dests[p].opt} is a path and graph {g.name} gives `{p}` to {no_io[0].name} ({no_io[0].kind}), which opens no file: add `inputs: <hook>` that reads it and returns the graph's inputs",
                            )
        else:
            r.job = str(v["job"])
            j = self.spec.jobs.get(r.job)
            if j is None:
                self.err(
                    where + ("job",),
                    f"{label}: no job {r.job}; there are {', '.join(self.spec.jobs) or 'none (jobs:)'}",
                )
            else:
                for opt in ([j.concurrency] if isinstance(j.concurrency, str) else []) + (
                    [j.resume] if j.resume else []
                ):
                    if opt[2:].replace("-", "_") not in dests:
                        self.err(
                            where, f"{label}: job {j.name} reads {opt}, which is not among its args"
                        )
                if r.inputs:
                    self.err(
                        where + ("inputs",),
                        f"{label}: a job's shared inputs are the job's `inputs:` hook",
                    )
        for k in v:
            if k == "exit" and isinstance(v[k], dict):
                bad = set(v[k]) - {"failed", "message"}
                if bad:
                    self.err(
                        where + ("exit",),
                        f"{label}: exit takes `failed: n` (the status when the run fails) and `message:` (said before the error); the others are the `after` hook's to return",
                    )
        return r

    def _command(self, name: str, value: Any) -> None:
        where = ("commands", name)
        if not re.match(r"^[a-z][a-z0-9_-]*$", str(name)):
            self.err(where + ("<key>",), f"command {name!r}: lower-case letters, digits, - and _")
            return
        v = self.fields(where, value, schema.SECTIONS["command"], f"command {name}")
        cmd = Command(name=name, line=self.line(where))
        self.node(cmd, where, v)
        self._args(cmd, v.get("args"), where + ("args",))
        cmd.run = self._run(cmd, v, where, f"command {name}")
        dests = {a.dest: a for a in cmd.args}
        for flag, mv in (v.get("modes") or {}).items():
            mw = where + ("modes", flag)
            d = str(flag)[2:].replace("-", "_")
            if d not in dests or dests[d].type != "flag":
                self.err(
                    mw + ("<key>",),
                    f"command {name}: mode {flag} is a flag among its args (`{flag}: flag`)",
                )
            if not isinstance(mv, dict):
                self.err(mw, f"command {name}: mode {flag} is {{graph|job|do, inputs, after}}")
                continue
            cmd.modes[d] = self._run(cmd, mv, mw, f"command {name} {flag}")
        for a in cmd.args:
            pass
        self.spec.commands[name] = cmd

    def _service(self, name: str, value: Any) -> None:
        where = ("services", name)
        if not self.ident(where + ("<key>",), name, "service"):
            return
        v = self.fields(where, value, schema.SECTIONS["service"], f"service {name}")
        sv = Service(name=name, line=self.line(where))
        self.node(sv, where, v)
        m = re.match(r"^(GET|POST|PUT|PATCH|DELETE)\s+(/\S*)$", str(v.get("http") or ""))
        if not m:
            self.err(where + ("http",), f'service {name}: http is "POST /path"')
        else:
            sv.method, sv.path = m.group(1), m.group(2)
        sv.graph = str(v.get("graph") or "")
        if sv.graph and sv.graph not in self.spec.graphs:
            self.err(where + ("graph",), f"service {name}: no graph {sv.graph}")
        self.spec.services[name] = sv

    # -- the map: requirement pointers ----------------------------------------------------

    def _pointers(self) -> None:
        sp = self.spec
        default = sp.requirements.name if sp.requirements else ""
        covered: Dict[str, set] = {n: set() for n in sp.outlines}
        lines: Dict[str, set] = {n: set() for n in sp.outlines}  # every line pointed at
        unexplained: List[str] = []
        for n in sp.nodes():
            where = self._req_at.get(id(n), ())
            if not n.req:
                if isinstance(n, (Step,)) and not n.owned:
                    continue  # a library block is explained by its graph
                if isinstance(n, (Op,)) and not n.custom:
                    continue
                if isinstance(n, Hook):
                    continue  # it takes its command's or its job's
                if sp.requirements is not None:
                    unexplained.append(
                        f"{self.path.name}:{self.line(where)}: {type(n).__name__.lower()} {n.name} has no req:"
                    )
                continue
            if sp.requirements is None:
                self.err(
                    where + ("req",),
                    f"{n.name}: req: points into the requirements, but the spec names none: `requirements: <file>`",
                )
                continue
            for p in n.req:
                file, pid = split_pointer(p, default)
                ol = sp.outlines.get(file)
                if ol is None:
                    path = (self.path.parent / file).resolve()
                    if path.is_file():
                        ol = sp.outlines[file] = outline(path)
                        covered[file], lines[file] = set(), set()
                    else:
                        self.err(where + ("req",), f"{n.name}: req {p}: no file {file}")
                        continue
                try:
                    covered[file] |= ol.covered_by(pid)
                    first, last = ol.span(pid)
                    lines[file] |= set(range(first, last + 1))
                except KeyError as e:
                    self.err(where + ("req",), f"{n.name}: req {p}: {e.args[0]}")
        self.unexplained = unexplained
        self.uncovered: List[str] = []
        if sp.requirements is not None:
            ol = sp.outlines[sp.requirements.name]
            ignored: set = set()
            pointed = lines[ol.name]
            for p in sp.ignore:
                try:
                    ignored |= ol.covered_by(p)
                    first, last = ol.span(p)
                    pointed |= set(range(first, last + 1))
                except KeyError as e:
                    self.err(("requirements", "ignore"), f"requirements: ignore {p}: {e.args[0]}")
            for item in ol.wanting():
                if item.id in covered[ol.name] or item.id in ignored:
                    continue
                left = sorted(ol.content_lines(item) - pointed)  # line ranges count too
                if not left:
                    continue
                runs = _runs(left)
                where = (
                    f"L{item.first}-{item.last}"
                    if len(left) == len(ol.content_lines(item))
                    else "lines " + ", ".join(runs)
                )
                self.uncovered.append(
                    f"{ol.name} {item.id} {item.title!r} ({where}, {item.own_tokens} tokens)"
                )


def _runs(numbers: List[int]) -> List[str]:
    """``[3, 4, 5, 9]`` as ``["L3-5", "L9"]``."""
    out: List[str] = []
    start = prev = numbers[0]
    for n in numbers[1:] + [None]:
        if n is not None and n == prev + 1:
            prev = n
            continue
        out.append(f"L{start}-{prev}" if prev > start else f"L{start}")
        if n is not None:
            start = prev = n
    return out


def _opt(t: str) -> str:
    return t if t.endswith("?") else t + "?"


def _next_main(g: Graph, name: str) -> str:
    """The step after *name* in the main chain (handlers and finally steps aside)."""
    seen = False
    for s in g.steps:
        if s.final or s.handles:
            continue
        if seen:
            return s.name
        if s.name == name:
            seen = True
    return ""


@dataclass
class Loaded:
    spec: Spec
    problems: List[str]
    notes: List[str]
    uncovered: List[str]
    unexplained: List[str]


def load(path: Path) -> Loaded:
    """Read and check the spec at *path*. Raises SpecError when it is no YAML mapping."""
    path = Path(path).resolve()
    if not path.is_file():
        raise SpecError(
            f"{path.name}: not found; write one (`operonx gen --explain` says what it holds)"
        )
    text = path.read_text(encoding="utf-8")
    data, lines = _read(text, path.name)
    c = _Checker(path, data, lines)
    c._later = []
    c.unexplained, c.uncovered = [], []
    try:
        spec = c.run()
        if not c.problems:
            c.parse_resources(spec)
    except ModuleNotFoundError as e:  # the providers extra: llm fields, resource configs
        raise SpecError(
            f"{path.name}: checking it needs `{e.name}`, which operonx's providers extra brings: "
            f'`uv add "operonx[providers]"`, then `operonx gen` again'
        ) from e
    spec.text = text
    return Loaded(spec, c.problems, c.notes, c.uncovered, c.unexplained)
