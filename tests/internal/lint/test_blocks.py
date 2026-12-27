"""The B rules: a project's blocks against operonx 2's three rules
(``V2_BLOCKS_PLAN.md`` §2). Each rule has a project that keeps it and one that
breaks it; all are warnings, and ``operonx lint --strict`` fails on them.

The rules about nodes read the built graph, the IR (``operonx lint --build``): their
projects import, and an ``@operon`` serves each of their graphs. The others read
source (``operonx lint``)."""

from __future__ import annotations

import re
import sys
import textwrap
import uuid
from pathlib import Path

import pytest

from operonx.cli import lint as lint_cli
from operonx.ir.extract import extract_project
from operonx.ir.manifest import Manifest
from operonx.lint.build import lint_built
from operonx.lint.rules import lint_path

pytestmark = pytest.mark.unit


def _project(tmp_path: Path, files: dict) -> Path:
    root = tmp_path / "shop"
    for rel, text in {"operonx.toml": '[project]\nname = "shop"\n', **files}.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text), encoding="utf-8")
    return root


def _found(tmp_path: Path, files: dict, rule: str) -> list:
    return [f for f in lint_path(_project(tmp_path, files)) if f.rule == rule]


def _line(source: str, text: str) -> int:
    """The line of *source*'s first line holding *text*, as a finding numbers it."""
    lines = textwrap.dedent(source).splitlines()
    return next(i for i, line in enumerate(lines, 1) if text in line)


@pytest.fixture
def built(monkeypatch):
    """A project that imports: *source* as one module under ``src/``, by a name no other
    test has imported, and an ``@operon`` in ``app/`` that serves each of its graphs (or
    *entries*). *util*: a second module beside it, ``{module}_util`` (``{module}`` in
    *source* is the module's name)."""
    modules = []

    def project(where: Path, source: str, resources: str = "", entries=None, util="") -> Path:
        module = f"blocks_{uuid.uuid4().hex[:8]}"
        text = textwrap.dedent(source).replace("{module}", module)
        names = (
            re.findall(r"^@graph\ndef (\w+)\(", text, flags=re.M) if entries is None else entries
        )
        served = "".join(f'    ServiceOp("{n}", http("POST", "/{n}"), graph={n})\n' for n in names)
        app = (
            f"from operonx.app import ServiceOp, http, operon\n\nfrom {module} import "
            f"{', '.join(names)}\n\n\n@operon\ndef shop():\n{served}"
        )
        files = {
            f"src/{module}.py": text,
            f"app/{module}_app.py": app,
            "operonx.toml": f'[project]\nname = "shop"\nsrc = ["src", "app"]\n'
            f'app = "{module}_app:shop"\n',
        }
        if resources:
            files["resources.yaml"] = textwrap.dedent(resources)
        if util:
            files[f"src/{module}_util.py"] = textwrap.dedent(util)
        root = where / "shop"
        for rel, body in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(body, encoding="utf-8")
        monkeypatch.syspath_prepend(str(root.resolve()))
        for folder in ("src", "app"):
            monkeypatch.syspath_prepend(str((root / folder).resolve()))
        modules.extend([module, f"{module}_app", f"{module}_util"])
        return root

    yield project
    for module in modules:
        sys.modules.pop(module, None)


def _found_built(built, where: Path, source: str, rule: str, **kwargs) -> list:
    root = built(where, source, **kwargs)
    extract_project(Manifest.load(root))  # raises if it has no IR, where lint_built is silent
    return [f for f in lint_built(root) if f.rule == rule]


# ── B1 ──────────────────────────────────────────────────────────────────────

B1_GOOD = """
from operonx.core import END, START, graph
from operonx.core.ops.base import BaseOp
from operonx.providers.ops import LLMOp


class Lookup(BaseOp):
    type = "code"
    kind_default = "fetch"

    def _process(self, **kw):
        return {}


class Shout(LLMOp):
    pass


@graph
def flow():
    a = Lookup()
    b = Shout.of(resource="llm:main")
    START >> a >> b >> END
"""

B1_BAD = """
from operonx.core import END, START, graph
from operonx.core.ops.base import BaseOp


class Lookup(BaseOp):
    type = "code"

    def _process(self, **kw):
        return {}


class Typed(BaseOp):
    type = "code"
    kind_default = "lambda"

    def _process(self, **kw):
        return {}


@graph
def flow():
    a = Lookup()
    b = Typed()
    c = Lookup()
    START >> a >> b >> c >> END
"""

B1_REMOVED = """
from operonx.core.ops.base import BaseOp


class Old(BaseOp):
    type = "lambda"
    kind_default = "transform"
"""


def test_b1_an_op_class_with_a_kind_passes_and_one_without_is_flagged(tmp_path, built):
    assert _found_built(built, tmp_path / "a", B1_GOOD, "B1") == []
    found = _found_built(built, tmp_path / "b", B1_BAD, "B1")
    lines = [_line(B1_BAD, "class Lookup"), _line(B1_BAD, "class Typed")]
    assert [(f.line, f.severity) for f in found] == [(lines[0], "warning"), (lines[1], "warning")]
    assert "Lookup has no kind" in found[0].message  # once, though two nodes are Lookups


def test_b1_a_removed_op_type_is_read_where_it_is_written(tmp_path):
    found = _found(tmp_path, {"src/ops.py": B1_REMOVED}, "B1")
    assert [f.line for f in found] == [_line(B1_REMOVED, 'type = "lambda"')]
    assert "the op type 'lambda' has no kind in operonx 2" in found[0].message


def test_the_b_rules_are_warnings_and_strict_makes_them_fail(tmp_path, built, capsys):
    root = _project(tmp_path / "a", {"src/flow.py": B5_GRAPH})
    assert lint_cli.main([str(root), "--no-manifest"]) == 0
    assert "[B5] (warning)" in capsys.readouterr().out
    assert lint_cli.main([str(root), "--no-manifest", "--strict"]) == 1
    root = built(tmp_path / "b", B1_BAD)  # a rule of the built graph: with --build
    assert lint_cli.main([str(root), "--no-manifest"]) == 0
    assert "[B1]" not in capsys.readouterr().out
    assert lint_cli.main([str(root), "--no-manifest", "--build"]) == 0
    assert "[B1] (warning)" in capsys.readouterr().out
    assert lint_cli.main([str(root), "--no-manifest", "--build", "--strict"]) == 1


# ── B2 ──────────────────────────────────────────────────────────────────────

B2_GOOD = """
import random
import uuid
from datetime import datetime, timezone
from typing import ClassVar, Optional

from operonx.core import END, START, check, graph, op, transform
from operonx.core.registry import ResourceHub
from operonx.core.utils.yaml_model import YamlModel

CATEGORY = "agent"


class AgentConfig(YamlModel):
    _category: ClassVar[str] = CATEGORY
    _static: ClassVar[bool] = True  # built once from its files: reading it reads a constant

    config: str = ""


def get_agent(name):
    return ResourceHub.instance().get(f"{CATEGORY}:{name}")


@transform
def words(text: str = "") -> dict:
    return {"n": len(text.split())}


@check
def long_enough(n: int = 0) -> bool:
    return n > 3


@op
def pick(items: list = (), seed: int = 0) -> dict:
    random.seed(seed)
    return {"one": random.choice(items)}


@transform
def tag(text: str = "", now: Optional[datetime] = None, seed: int = 0) -> dict:
    now = now or datetime.now(timezone.utc)  # the run gives it; the clock only outside a run
    return {"tag": f"{now:%Y%m%d}-{uuid.UUID(int=random.Random(seed).getrandbits(128))}"}


@transform
def greeting(agent_type: str = "") -> dict:
    return {"text": get_agent(agent_type).greeting}


@graph
def flow(text: str = ""):
    w = words(text=text)
    c = long_enough(n=w["n"])
    p = pick(seed=1)
    t = tag(text=text)
    g = greeting(agent_type=text)
    START >> w >> c >> p >> t >> g >> END
"""

B2_BAD = """
import time
from functools import lru_cache
from pathlib import Path

import httpx

import {module}_util as util
from operonx.core import END, START, check, graph, op, transform
from operonx.core.registry import ResourceHub


def _load(path):
    with open(path) as f:
        return f.read()


@lru_cache(maxsize=None)
def _names(path):
    return Path(path).read_text()


def model_of(name):
    return ResourceHub.instance().get(f"llm:{name}")  # not declared static: the hub


@transform
def names(path: str = "") -> dict:
    return {"names": _names(path).split()}


@transform
def prompt(path: str = "") -> dict:
    return {"text": util.load(path)}


@transform
def model(name: str = "") -> dict:
    return {"model": model_of(name)}


@transform
def words(path: str = "") -> dict:
    return {"n": len(_load(path).split())}


@check
def fresh(at: float = 0) -> bool:
    return time.time() - at < 60


@op
def price(sku: str = "") -> dict:
    return {"price": httpx.get(f"https://shop/{sku}").json()}


@op(door="egress")
def send(item=None) -> dict:
    return {"sent": httpx.post("https://x", json=item).status_code}


@graph
def flow(path: str = ""):
    w = words(path=path)
    f = fresh(at=0.0)
    p = price(sku=path)
    s = send(item=p["price"])
    n = names(path=path)
    t = prompt(path=path)
    m = model(name=path)
    START >> w >> f >> p >> s >> n >> t >> m >> END
"""

B2_UTIL = """
def load(path):
    return open(path).read()
"""


def test_b2_a_transform_or_a_check_doing_io_is_flagged_even_through_a_helper(tmp_path, built):
    """A hub read of a category declared static (``_static = True`` beside ``_category``) is
    reading a constant; a helper behind ``@lru_cache`` or in another of the project's modules
    is followed (V2_SYSTEM_PLAN.md §13.2 G)."""
    assert _found_built(built, tmp_path / "a", B2_GOOD, "B2") == []
    found = _found_built(built, tmp_path / "b", B2_BAD, "B2", util=B2_UTIL)
    at = [i for i, line in enumerate(B2_BAD.splitlines()) if line == "@transform"]
    assert [(f.line, f.message.split(":")[0]) for f in found] == [
        (at[0] + 1, "names is a transform and touches a file (.read_text()) through _names()"),
        (at[1] + 1, "prompt is a transform and opens a file through load()"),
        (
            at[2] + 1,
            "model is a transform and reaches the hub (ResourceHub.instance()) through model_of()",
        ),
        (at[3] + 1, "words is a transform and opens a file through _load()"),
        (_line(B2_BAD, "time.time()"), "fresh is a check and reads the clock (time.time())"),
        (_line(B2_BAD, "httpx.get"), "price is a transform and calls httpx.get() (the network)"),
    ]  # the door may do its I/O
    assert found[4].message.endswith(
        ": take a parameter `now`, which the run gives (an aware datetime, once per run)"
    )


B2_SAME_NAMES = """
from pathlib import Path

import {module}_util as legs
from operonx.core import END, START, graph, transform


class Book:
    def positions(self):  # a method of the same name, which reads a file
        return Path("book.txt").read_text()


def load(path):  # a function of the same name as the helper module's, in another module
    return Path(path).read_text()


@transform
def ranked(xs: list = None) -> dict:
    return {"ranked": legs.positions(xs or [])}


@transform
def parsed(text: str = "", load=None) -> dict:
    return {"value": load(text) if load else text}


@graph
def flow(xs: list = None, text: str = ""):
    r = ranked(xs=xs)
    p = parsed(text=text)
    START >> r >> p >> END
"""

B2_SAME_NAMES_UTIL = """
def positions(xs):
    return sorted(xs)
"""


def test_b2_follows_a_call_to_the_function_it_names_not_one_of_the_same_name(tmp_path, built):
    """`legs.positions(...)` is the pure function of the module `legs` names, not a method
    `positions` that reads a file; `load` here is a parameter, not the module's `load`. A
    call that resolves to no function of the project is not followed, so not a finding."""
    found = _found_built(built, tmp_path, B2_SAME_NAMES, "B2", util=B2_SAME_NAMES_UTIL)
    assert found == [], [f.message for f in found]


# ── B3 ──────────────────────────────────────────────────────────────────────

B3_RESOURCES = """
llm:main:
  api_type: openai
embedding:bge:
  api_type: openai
store:
  books:
    backend: sqlite
"""

B3_GOOD = """
from operonx import Store
from operonx.core import END, START, graph
from operonx.providers.ops import EmbeddingOp, LLMOp

ledger = Store("ledger", resource="store:books", tables=["tx"])


@ledger.reads
def find(db, query: "LedgerQuery"):
    return db.run(query)


@graph
def ask(q: str = "", model: str = "llm:main"):
    a = LLMOp.of(resource="llm:main")
    b = LLMOp.of(resource=model)
    c = EmbeddingOp(resource="embed:bge")
    START >> a >> b >> c >> END
"""

B3_BAD = """
from operonx import Store
from operonx.core import END, START, graph
from operonx.providers.ops import LLMOp

ledger = Store("ledger")


@ledger.reads
def find(db, query: str):
    return db.execute(query).fetchall()


@ledger.reads
def balance(db, query=None):
    return db.run(query)


@graph
def ask(q: str = ""):
    a = LLMOp.of(resource="llm:other")
    b = LLMOp.of(resource="embed:bge")
    START >> a >> b >> END
"""


B3_BLOCKS = """
from operonx.app.jobs import RunsOp
from operonx.core import END, START, graph
from operonx.providers.ops import EmbeddingOp, LLMOp


@graph
def ask(q: str = "", model: str = "llm:main"):
    a = LLMOp.of(resource="llm:main")
    b = LLMOp.of(resource=model)
    c = EmbeddingOp(resource="embed:bge")
    r = RunsOp.of(resource="runs:score")
    START >> a >> b >> c >> r >> END


@graph
def wrong(q: str = ""):
    a = LLMOp.of(resource="llm:other")
    b = LLMOp.of(resource="embed:bge")
    START >> a >> b >> END
"""


def test_b3_a_store_and_its_operations_are_read_as_written(tmp_path):
    good = {"resources.yaml": B3_RESOURCES, "src/ops.py": B3_GOOD}
    assert _found(tmp_path / "a", good, "B3") == []
    found = _found(tmp_path / "b", {"resources.yaml": B3_RESOURCES, "src/ops.py": B3_BAD}, "B3")
    assert sorted((f.line, f.message.split(":")[0]) for f in found) == [
        (6, "the store ledger has 2 operation(s) and names no resource"),
        (10, "find runs its query as SQL text"),
        (15, "ledger has a second open query read (balance)"),
    ]  # its LLMOps are blocks: the built graph judges them


B3_STACKED = """
from operonx import Store

ledger = Store("ledger", resource="store:main")
prices = Store("prices", resource="store:main")


@ledger.reads
@prices.reads
def find(db, query: str):
    return db.execute(query).fetchall()


@prices.reads
def close(db, query=None):
    return db.run(query)
"""


def test_b3_an_operation_of_several_stores_is_each_ones_and_warned_of_once(tmp_path):
    found = _found(tmp_path, {"src/ops.py": B3_STACKED}, "B3")
    assert sorted((f.line, f.message.split(":")[0]) for f in found) == [
        (10, "find runs its query as SQL text"),  # once, not once for each store
        (15, "prices has a second open query read (close)"),  # find is a read of prices too
    ]


B3_SCHEMA = """
from operonx import Store

SCHEMA = \"\"\"
create table if not exists tx (id integer primary key);
create table if not exists "Proofs" (id integer primary key);
create index if not exists tx_id on tx (id);
\"\"\"

ledger = Store("ledger", resource="store:books", tables=["tx", "proofs"], schema=SCHEMA)
goals = Store("goals", resource="store:books", tables=["goals", "tx"],
              schema="create table if not exists goals (id); create table if not exists kept (x);")
corpus = Store("corpus", resource="store:pg", tables=["policy"])
"""

B3_BACKENDS = """
store:books:
  api_type: sqlite
  path: data/state.db
store:pg:
  api_type: postgres
  dsn: ${PG_DSN}
store:
  old:
    api_type: clickhouse
"""


def test_b3_a_stores_tables_are_what_its_schema_makes(tmp_path):
    found = _found(tmp_path, {"resources.yaml": B3_BACKENDS, "src/store.py": B3_SCHEMA}, "B3")
    assert sorted((f.line, f.message, f.severity) for f in found if f.file.name == "store.py") == [
        (
            _line(B3_SCHEMA, "goals = Store"),
            "the store goals's schema= makes the table kept, which its tables= does not "
            "list: the picture shows a store's tables from tables=",
            "warning",
        ),
    ]  # tx is made by ledger's schema; corpus has no schema: its tables are made elsewhere


def test_b3_a_store_resource_names_a_built_backend(tmp_path):
    found = _found(tmp_path, {"resources.yaml": B3_BACKENDS, "src/store.py": B3_SCHEMA}, "B3")
    assert [
        (f.file.name, f.line, f.message, f.severity) for f in found if f.file.suffix == ".yaml"
    ] == [
        (
            "resources.yaml",
            _line(B3_BACKENDS, "  old:"),
            "store:old names api_type 'clickhouse', which is not a store backend: sqlite, postgres, redis",
            "error",
        )
    ]


B3_BESIDE = """
store:main:
  path: state.db
blob:ok:
  api_type: local
  beside: store:main
  root: ok
blob:lost:
  api_type: local
  beside: store:gone
  root: lost
"""


def test_b3_beside_names_a_declared_resource(tmp_path):
    found = _found(tmp_path, {"resources.yaml": B3_BESIDE, "src/m.py": "x = 1\n"}, "B3")
    assert [(f.line, f.message) for f in found if f.file.suffix == ".yaml"] == [
        (
            _line(B3_BESIDE, "blob:lost:"),
            "blob:lost: beside: store:gone is not declared: name the resource whose file this "
            "one sits by",
        )
    ]


B3_DECIDE = """
decide:prefilter:
  api_type: onnx
  model_path: models/prefilter.onnx
decide:jev:
  model: typesafe/jev-1.14
decide:odd:
  api_type: torch
onnx:old:
  model_path: models/old.onnx
"""


def test_b3_a_decide_resource_names_a_built_backend_and_onnx_keys_are_gone(tmp_path):
    found = _found(tmp_path, {"resources.yaml": B3_DECIDE, "src/store.py": B3_SCHEMA}, "B3")
    assert [(f.line, f.message) for f in found if f.file.suffix == ".yaml"] == [
        (
            _line(B3_DECIDE, "decide:odd:"),
            "decide:odd names api_type 'torch', which is not a decide backend: "
            "typesafe, openrouter, run, fake, onnx",
        ),
        (
            _line(B3_DECIDE, "onnx:old:"),
            "onnx:old: the onnx: category is gone; use a decide: resource with api_type: onnx "
            "(DecisionOp verb='classify')",
        ),
    ]


B3_AUTH = """
auth:binance:
  api_type: hmac
  key: ${BINANCE_API_KEY:}
  secret: ${BINANCE_API_SECRET:}
auth:databricks:
  api_type: oauth2
  token_url: https://t/token
  client_id: c
  client_secret: s
auth:odd:
  api_type: jwt
"""


def test_b3_an_auth_resource_names_a_built_backend(tmp_path):
    found = _found(tmp_path, {"resources.yaml": B3_AUTH, "src/store.py": B3_SCHEMA}, "B3")
    assert [(f.line, f.message) for f in found if f.file.suffix == ".yaml"] == [
        (
            _line(B3_AUTH, "auth:odd:"),
            "auth:odd names api_type 'jwt', which is not an auth backend: keycloak, oauth2, hmac",
        ),
    ]


def test_b3_an_io_block_names_a_declared_resource_of_its_category(tmp_path, built):
    """A job record (``runs:``) is a resource the project gives itself; a ``RunsOp`` on
    another category is refused when the graph is built (C1)."""
    found = _found_built(built, tmp_path, B3_BLOCKS, "B3", resources=B3_RESOURCES)
    assert [(f.line, f.message.split(":")[0]) for f in found] == [
        (_line(B3_BLOCKS, 'resource="llm:other"'), "LLMOp(resource='llm"),
        (_line(B3_BLOCKS, 'b = LLMOp.of(resource="embed'), "LLMOp(resource='embed"),
    ]
    assert "no resources file declares llm:other" in found[0].message
    assert "a llm block takes a llm: resource, not a embed: one" in found[1].message


# ── B4 ──────────────────────────────────────────────────────────────────────

B4_OPS = """
from operonx.core import op


@op
def book(owner=None) -> dict:
    return {"book": owner}


@op
def proof(id=None) -> dict:
    return {"proof": id}


@op
def remove(id=None) -> dict:
    return {"removed": id}


@op
def answer(text=None) -> dict:
    return {"text": text}
"""

B4_ROUTER = """
from operonx.core import END, START, graph
from operonx.core.ops import if_

from ops import book, proof, remove


@graph
def keep_ledger_flow(action="book", owner=None, id=None):
    read = book(owner=owner)
    shown = proof(id=id)
    gone = remove(id=id)
    START >> (if_(action == "proof", shown).if_(action == "remove", gone).else_(read))
    read >> END
    shown >> END
    gone >> END
"""

B4_GOOD = """
from operonx.core import END, START, graph
from operonx.core.ops import if_

from ops import answer, book, proof, remove


@graph
def read_ledger(owner=None):
    read = book(owner=owner)
    START >> read >> END


@graph
def triage(mode="short", id=None):
    a = proof(id=id)
    b = remove(id=id)
    c = book(owner=id)
    said = answer(text=id)
    START >> (if_(mode == "a", a).if_(mode == "b", b).else_(c))
    [a, b, c] >> said >> END
"""


def test_b4_a_router_graph_is_flagged_and_a_branch_that_joins_is_not(tmp_path):
    good = {"src/ops.py": B4_OPS, "src/graph.py": B4_GOOD}
    assert _found(tmp_path / "a", good, "B4") == []
    found = _found(tmp_path / "b", {"src/ops.py": B4_OPS, "src/graph.py": B4_ROUTER}, "B4")
    assert [(f.file.name, f.line) for f in found] == [("graph.py", 13)]
    assert "keep_ledger_flow is an action router: a fan on action over 3" in found[0].message
    assert "its own ServiceOp" in found[0].message


# ── B5 ──────────────────────────────────────────────────────────────────────

B5_GRAPH = """
from operonx.core import END, START, graph, op


@op
def blank() -> dict:
    \"\"\"No reply yet.\"\"\"
    return {"reply": None, "status": "none"}


@op
def stub(x=None) -> dict: ...


@op
def unused() -> dict:
    return {"x": 1}


@op
def say(text: str = "") -> dict:
    return {"reply": text.strip(), "status": "ok"}


@graph
def flow(text: str = ""):
    a = blank()
    b = stub(x=text)
    c = say(text=text)
    START >> a >> b >> c >> END
"""


def test_b5_a_node_that_only_gives_a_constant_or_none_is_flagged(tmp_path):
    found = _found(tmp_path, {"src/flow.py": B5_GRAPH}, "B5")
    assert [(f.line, f.message.split(" only")[0]) for f in found] == [(5, "blank"), (11, "stub")]


# ── B6 ──────────────────────────────────────────────────────────────────────

B6_GRAPH = """
import os

from operonx.core import END, START, graph, op

from core import config

DEBUG = os.getenv("DEBUG") == "1"


@op
def prefilter(text: str = "") -> dict:
    return {"text": text}


@op
def check_bot(text: str = "") -> dict:
    return {"bot": bool(text)}


@graph
def gated(text: str = "", prefilter_on: bool = True):
    first = prefilter(text=text) if prefilter_on else check_bot(text=text)
    START >> first >> END


@graph
def layer(text: str = ""):
    on = bool(config.PREFILTER)
    if on:
        first = prefilter(text=text)
    else:
        first = check_bot(text=text)
    last = check_bot(text=text) if DEBUG else first
    START >> first >> last >> END
"""


def test_b6_a_shape_on_a_build_parameter_passes_and_one_on_config_is_flagged(tmp_path):
    found = _found(tmp_path, {"src/flows.py": B6_GRAPH}, "B6")
    assert [(f.line, f.message.split(",")[0]) for f in found] == [
        (30, "the shape of layer depends on on"),
        (34, "the shape of layer depends on DEBUG"),
    ]


B6_THREE_LEVELS = """
from operonx.core import END, PARENT, START, graph, op


@op
def loud(text: str = "") -> dict:
    return {"text": text.upper()}


@op
def quiet(text: str = "") -> dict:
    return {"text": text.lower()}


@graph
def low(text: str, mode: str = "loud"):
    t = loud(text=text) if mode == "loud" else quiet(text=text)
    t["text"] >> PARENT["text"]
    START >> t >> END


@graph
def mid(text: str, mode: str = "loud"):
    m = low(text=text, mode=mode)
    START >> m >> END


@graph
def top(text: str, mode: str = "loud"):
    m = mid(text=text, mode=mode)
    START >> m >> END
"""


def test_b6_and_c10_are_quiet_on_a_build_parameter_three_levels_down(tmp_path):
    """V2_SYSTEM_PLAN.md §13.2 V: the run half is ``tests/internal/core/test_v2_unknowns.py``."""
    found = lint_path(_project(tmp_path, {"src/flows.py": B6_THREE_LEVELS}))
    assert [f for f in found if f.rule in ("B6", "C10")] == []


# ── B7 ──────────────────────────────────────────────────────────────────────

B7_RESOURCES = """
http:slack-alerts:
  base_url: https://hooks.example.invalid
http:prices:
  base_url: https://prices.example.invalid
cache:main:
  backend: memory
store:main:
  api_type: sqlite
"""

B7_CODE = """
from operonx import Outside
from operonx.providers.ops import CacheOp

exchange = Outside("exchange", resource="http:prices")
chat_history = CacheOp(resource="cache:main")
from operonx import Store
from operonx_agents.memory import Memory
memories = Store("memories", resource="store:main")
MEMORY = Memory("memory", resource="store:main")  # already the composite: not flagged
"""


def test_b7_a_primitive_named_for_a_composite_role_is_a_warning(tmp_path):
    found = _found(tmp_path, {"resources.yaml": B7_RESOURCES, "src/io.py": B7_CODE}, "B7")
    assert [(f.file.name, f.line, f.message.split(":")[0]) for f in found] == [
        ("resources.yaml", 2, "http"),
        ("io.py", 9, "Store here reads as a memory"),
    ]
    assert found[0].message.startswith("http:slack-alerts reads as a notify")
    assert 'declare it Memory(name, resource="store:<name>")' in found[1].message


# ── B8 ──────────────────────────────────────────────────────────────────────

B8_RESOURCES = """
store:main:
  backend: sqlite
store:loose:
  backend: sqlite
notify:ops:
  on: store:main
"""

B8_CODE = """
from operonx.core import op
from operonx_agents import Agent, tool


@op
def lookup(order: str = "") -> dict:
    return {"order": order}


@tool
def refund(order: str) -> str:
    return order


def helper(order: str) -> str:
    return order


good = Agent(name="good", tools=[lookup, refund])
bad = Agent(name="bad", tools=[helper, lambda x: x])
"""


def test_b8_an_agent_tool_is_a_block_and_a_composite_names_what_it_stands_on(tmp_path):
    found = _found(tmp_path, {"resources.yaml": B8_RESOURCES, "src/agent.py": B8_CODE}, "B8")
    assert [(f.file.name, f.line, f.message.split(":")[0]) for f in found] == [
        ("agent.py", 21, "the agent's tool helper, a plain function"),
        ("agent.py", 21, "the agent's tool a lambda"),
        ("resources.yaml", 6, "notify"),
    ]  # a memory stands on its store: resource itself, so a store: resource names no on:
    assert "notify:ops stands on store:main: a notify is built on http, queue" in found[2].message


# ── B9 ──────────────────────────────────────────────────────────────────────

B9_FLOWS = """
from operonx.app.serve import egress, ingress
from operonx.core import END, START, graph, op
from operonx.providers.ops import LLMOp


@op
def shout(item: str = "") -> dict:
    return {"item": item.upper()}


@graph
def one_shot(text: str = ""):
    s = shout(item=text)
    START >> s >> END


@graph
def one_shot_with_a_door(text: str = ""):
    s = shout(item=text)
    out = egress(item=s["item"])
    START >> s >> out >> END


@graph
def chat(text: str = ""):
    said = LLMOp.of(resource="llm:main", stream=True)
    out = egress(item=said["content"])
    START >> said >> out >> END


@graph
def call():
    src = ingress()
    s = shout(item=src["item"])
    out = egress(item=s["item"])
    START >> src >> s >> out >> END


@graph
def deaf_call():
    src = ingress()
    s = shout(item=src["item"])
    START >> src >> s >> END
"""


def test_b9_a_one_shot_flow_has_no_door_and_a_stream_flow_replies(tmp_path, built):
    found = _found_built(built, tmp_path, B9_FLOWS, "B9")
    assert [(f.line, f.message.split(" ")[0]) for f in found] == [
        (_line(B9_FLOWS, 'out = egress(item=s["item"])'), "one_shot_with_a_door"),
        (_line(B9_FLOWS, "def deaf_call"), "deaf_call"),
    ]
    assert "no reply" in found[1].message


# ── B10 ─────────────────────────────────────────────────────────────────────

B10_FLOWS = """
from operonx.app.serve import ingress
from operonx.core import END, START, graph, op


@op(transient=True, door="ingress")
def receive_audio(item=None) -> dict:
    return {"frame": item}


@op(transient=True)
def detect(frame=None) -> dict:
    return {"speech": bool(frame)}


@op
def log_frame(frame=None) -> dict:
    return {"frame": frame}


@op(door="egress")
def answer(item=None) -> dict:
    return {"item": item}


@graph
def hot_path():
    src = receive_audio()
    seen = detect(frame=src["frame"])
    said = answer(item=seen["speech"])
    START >> src >> seen >> said >> END


@graph
def with_a_node_between():
    src = receive_audio()
    logged = log_frame(frame=src["frame"])
    seen = detect(frame=logged["frame"])
    said = answer(item=seen["speech"])
    START >> src >> logged >> seen >> said >> END


@op(transient=True, door="egress")
def play(item=None) -> dict:
    return {"sent": True}


@graph
def per_segment_before_a_hot_reply():
    src = receive_audio()
    seen = detect(frame=src["frame"])
    heard = log_frame(frame=seen["speech"])
    said = play(item=heard["frame"])
    START >> src >> seen >> heard >> said >> END
"""


def test_b10_no_node_sits_on_an_edge_between_two_hot_blocks(tmp_path, built):
    """``heard`` runs per segment before a hot reply (``play``): a reply is hot inside, what
    reaches it comes per turn, so nothing before it is on a hot edge."""
    found = _found_built(built, tmp_path, B10_FLOWS, "B10")
    assert [(f.line, f.message.split(" (")[0]) for f in found] == [
        (_line(B10_FLOWS, "logged = "), "logged sits between hot blocks in with_a_node_between"),
    ]


def test_b10_reads_a_graph_held_by_another_in_its_own_body(tmp_path, built):
    """Only ``outer`` is served: the graph it holds is judged, placed in its own body."""
    source = (
        B10_FLOWS
        + "\n\n@graph\ndef outer():\n    held = with_a_node_between()\n    START >> held >> END\n"
    )
    found = _found_built(built, tmp_path, source, "B10", entries=["outer"])
    assert [(f.line, f.message.split(" (")[0]) for f in found] == [
        (_line(B10_FLOWS, "logged = "), "logged sits between hot blocks in with_a_node_between"),
    ]


# ── B11 ─────────────────────────────────────────────────────────────────────

B11_FLOWS = """
from operonx import Queue
from operonx.core import END, START, graph, op

ORDERS = Queue("orders", "Orders.", resource="queue:main")


@op
async def hear():
    yield {"text": "hi"}


@op
def think(text: str) -> dict:
    return {"answer": text}


@graph(lane=True)
def answer(text):
    t = think(text=text)
    inside = ORDERS.publish(message=t["answer"])
    START >> t >> inside >> END


@graph
def call():
    h = hear()
    reply = answer(text=h["text"])
    outside = ORDERS.publish(message=h["text"])
    START >> h >> reply >> outside >> END
"""


def test_b11_a_lane_holds_nothing_it_cannot_take_back(tmp_path, built):
    found = _found_built(built, tmp_path, B11_FLOWS, "B11", entries=["call"])
    assert [(f.line, f.message.split(":")[0]) for f in found] == [
        (_line(B11_FLOWS, "inside = "), "inside (queue) is inside the lane reply"),
    ]
