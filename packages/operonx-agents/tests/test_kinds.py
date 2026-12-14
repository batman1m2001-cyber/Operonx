"""Every op class of operonx-agents has a kind, and operonx's kind registry
(``operonx.core.kinds``) lists it under that kind."""

from __future__ import annotations

import importlib
import inspect
import pkgutil

import pytest
from operonx.core.ops.base import BaseOp

import operonx_agents

kinds = pytest.importorskip("operonx.core.kinds", reason="operonx without the kind registry")


def _op_classes():
    for m in pkgutil.walk_packages(operonx_agents.__path__, "operonx_agents."):
        try:
            importlib.import_module(m.name)
        except ImportError:  # an extra that is not installed
            pass

    def walk(c):
        for s in c.__subclasses__():
            yield s
            yield from walk(s)

    return {
        f"{c.__module__}.{c.__qualname__}": c
        for c in set(walk(BaseOp))
        if c.__module__.startswith("operonx_agents.") and not inspect.isabstract(c)
    }


def test_every_op_class_has_a_kind_the_registry_agrees_with():
    found = _op_classes()
    assert "operonx_agents.compose.AgentOp" in found
    listed = {c.name: k.name for k in kinds.KINDS for c in k.classes}
    for name, cls in sorted(found.items()):
        assert cls.kind_default is not None, f"{name} has no kind_default"
        assert listed.get(name) == cls.kind_default, name


def test_the_agent_ops_are_agents_and_a_step_is_an_llm():
    from operonx_agents.compose import AgentOp
    from operonx_agents.serve import AgentDoorOp
    from operonx_agents.step import LLMStepOp

    assert (AgentOp.kind_default, AgentDoorOp.kind_default) == ("agent", "agent")
    assert LLMStepOp.kind_default == "llm"
