"""The kind registry (``operonx.core.kinds``) agrees with the op classes.

Every op class says its kind (``kind_default``; a ``FuncOp`` sets ``kind`` per
instance from its door), and the registry lists the class under that kind. See
``docs/V2_SYSTEM_PLAN.md`` §8.1.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import typing

import pytest

from operonx.boards import board
from operonx.core.configs.op_config import OpType
from operonx.core.kinds import KINDS, REMOVED_OP_TYPES, TIERS, get_kind, resolve_class
from operonx.core.ops import DummyOp, FuncOp, GraphOp, check, op

pytestmark = pytest.mark.unit

#: Every class the registry names, resolved; a class whose package is not installed is left out.
LISTED = {c.name: resolve_class(c.name) for k in KINDS for c in k.classes}
RESOLVED = {name: cls for name, cls in LISTED.items() if cls is not None}

#: Classes that are not blocks, or that no instance is made of.
EXEMPT = {"operonx.core.ops._edges.DummyOp"}

# Lists every BaseOp subclass defined under a package, after importing all of it.
# Run in its own interpreter: importing every module (the moved-module shims among
# them) must not change the interpreter the other tests run in.
WALK = r"""
import importlib, inspect, json, pkgutil, sys
from operonx.core.ops.base import BaseOp

root = sys.argv[1]
pkg = importlib.import_module(root)
for m in pkgutil.walk_packages(pkg.__path__, root + "."):
    if ".tests" in m.name or m.name.split(".")[-1] == "__main__":
        continue
    try:
        importlib.import_module(m.name)
    except ImportError:  # an extra that is not installed
        pass

def walk(c):
    for s in c.__subclasses__():
        yield s
        yield from walk(s)

out = {}
for c in set(walk(BaseOp)):
    name = f"{c.__module__}.{c.__qualname__}"
    if name.startswith(root + ".") and ".tests." not in name:
        out[name] = [getattr(c, "kind_default", None), inspect.isabstract(c)]
print(json.dumps(out))
"""


def walk_classes(root: str) -> dict:
    """``{dotted name: [kind_default, abstract]}`` for every op class under ``root``."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    got = subprocess.run(
        [sys.executable, "-c", WALK, root],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=180,
    )  # fmt: skip
    assert got.returncode == 0, got.stderr
    return json.loads(got.stdout.strip().splitlines()[-1])


@board
class Held:
    n: int


def instance_kinds(cls: type) -> set:
    """The kinds an instance of ``cls`` may have: its class default, and for a
    ``FuncOp`` the kind each door gives it, and ``check`` for one made by ``@check``."""
    if cls is FuncOp:

        @op
        def f(x: int):
            return {"y": x}

        @check
        def ok(x: int) -> bool:
            return x > 0

        @op
        def on_board(held: Held) -> dict:
            return {"n": held.n}

        doors = {f(x=1, door=door).kind for door in (None, "ingress", "egress")}
        return doors | {ok(x=1).kind, on_board().kind}
    if cls.__name__ == "RunsOp":  # a job's record (store), and a run's files (blob)
        return {cls(resource="runs:j", verb=verb).kind for verb in ("read", "put")}
    return {cls.kind_default}


def test_there_are_28_kinds_each_named_once():
    names = [k.name for k in KINDS]
    assert len(names) == 28 and len(set(names)) == 28
    assert all(k.tier in TIERS for k in KINDS)
    assert {t: sum(k.tier == t for k in KINDS) for t in TIERS} == {
        "primitive": 14,
        "composite": 5,
        "plain": 9,
    }


def test_a_kind_is_built_on_kinds_and_a_plain_one_names_no_resource():
    for k in KINDS:
        assert all(get_kind(b) for b in k.built_on)
        assert (k.tier == "composite") == bool(k.built_on), k.name
        assert (k.tier == "plain") == (k.resource_category is None), k.name
        for c in k.classes:
            if c.category is None:  # on a category of its own, a class may have its own verbs
                assert set(k.class_verbs(c)) <= set(k.verbs), (k.name, c.name)
        assert k.status == ("built" if k.classes else "planned")


def test_the_1x_categories_are_not_renamed_here():
    old = {c: k.resource_category for k in KINDS for c in k.category_1x}
    assert old == {
        "llm": "llm",
        "embedding": "embed",
        "reranking": "rerank",
        "decision": "decide",
        "vector_store": "vector",
        "doc_store": "doc",
        "keycloak": "auth",
        "oauth2": "auth",
    }


def test_removed_are_the_op_types_no_class_has():
    op_types = set(typing.get_args(OpType))
    assert set(REMOVED_OP_TYPES) <= op_types
    used = {cls.type for cls in RESOLVED.values()} | {DummyOp.type}
    assert not used & set(REMOVED_OP_TYPES)


def test_every_listed_class_resolves_unless_its_package_is_missing():
    for name, cls in LISTED.items():
        if cls is None:
            assert not name.startswith("operonx."), f"{name} is in operonx and must import"
            continue
        assert f"{cls.__module__}.{cls.__qualname__}" == name


@pytest.mark.parametrize("name", sorted(RESOLVED))
def test_the_registry_and_the_class_agree(name):
    cls = RESOLVED[name]
    listed_under = {k.name for k in KINDS if any(c.name == name for c in k.classes)}
    assert listed_under == instance_kinds(cls)


def test_a_marker_has_no_kind():
    assert DummyOp.kind_default is None
    from operonx.core.ops import END, PARENT, START

    assert START.kind is None and END.kind is None and PARENT.kind is None


def test_a_graph_and_a_func_op_have_their_kind():
    @op
    def f(x: int):
        return {"y": x}

    assert f(x=1).kind == "transform"
    assert f(x=1, door="ingress").kind == "trigger"
    assert f(x=1, door="egress").kind == "reply"
    with GraphOp(name="g") as g:
        pass
    assert g.kind == "graph"


def test_every_op_class_under_operonx_has_a_kind():
    """A new op class with no kind fails here. Exempt: markers and abstract bases."""
    found = walk_classes("operonx")
    assert "operonx.providers.ops.llm.LLMOp" in found, "the walk imported nothing"
    missing = [
        name
        for name, (kind, abstract) in sorted(found.items())
        if name not in EXEMPT and not abstract and kind is None
    ]
    assert not missing, f"op classes with no kind_default: {missing}"
    for name, (kind, abstract) in found.items():
        if kind is not None:
            assert name in LISTED, f"{name} (kind {kind!r}) is not in operonx.core.kinds"
            assert kind in {k.name for k in KINDS}
