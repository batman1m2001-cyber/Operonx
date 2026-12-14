"""Operon core — workflow engine, ops, state, tracing, registry.

Public surface re-exported from the submodules below. For top-level
convenience imports (``from operonx import Operon``), see
:mod:`operonx.__init__`.

Example::

    from operonx.core import Operon, GraphOp, START, END, PARENT
    from operonx.core.ops import FuncOp

    with GraphOp(name="workflow") as graph:
        node = FuncOp(name="processor", ...)
        START >> node >> END

    engine = Operon(graph)
    result = await engine.run(inputs={"key": "value"})
    print(result["output"])   # workflow output
    print(result["$state"])   # MemoryState for debugging
"""

from operonx.core.configs import EdgeConfig, EdgeType
from operonx.core.engine import ExecOp, ExecutionHandle, Operon
from operonx.core.invoke import invoke
from operonx.core.loggings import LOGGER
from operonx.core.media import Media
from operonx.core.ops import (
    END,
    PARENT,
    PENDING,
    SCRATCH,
    START,
    BaseOp,
    BranchOp,
    DummyOp,
    EmitOp,
    FuncOp,
    GraphOp,
    Interrupt,
    InterruptOp,
    ScratchAccessor,
    Verdict,
    check,
    graph,
    map_,
    op,
)
from operonx.core.ops.transform.func_op import reply, transform, trigger
from operonx.core.policy import (
    FAILURE_TYPES,
    TRANSIENT,
    Failed,
    OpFailed,
    Retry,
    Timeout,
    retry_call,
)
from operonx.core.registry import (
    REGISTRY,
    CacheEntry,
    ConfigEntry,
    ConfigRegistry,
    ConfigStorage,
    HealthCheckResult,
    JsonConfigStorage,
    ResourceHub,
    YamlConfigStorage,
)
from operonx.core.runtime import (
    ChildExecution,
    RunContext,
    TaskFailed,
    TaskFinished,
    TaskStarted,
    child,
    measure,
    run_context,
)
from operonx.core.states import Cell, MemoryState, Ref, ScratchRef, StateSchema
from operonx.core.utils import Param

__all__ = [
    # Engine
    "ExecOp",
    "Operon",
    "ExecutionHandle",
    # Op base / markers
    "BaseOp",
    "DummyOp",
    "START",
    "END",
    "PARENT",
    "PENDING",
    "SCRATCH",
    "ScratchAccessor",
    # Scheduler events
    "Interrupt",
    # Failure policies
    "Retry",
    "Timeout",
    "TRANSIENT",
    "OpFailed",
    "Failed",
    "FAILURE_TYPES",
    "retry_call",
    # What an op body can know about its run
    "RunContext",
    "measure",
    "run_context",
    "child",
    "invoke",
    "ChildExecution",
    # engine.stream(mode="tasks") events
    "TaskStarted",
    "TaskFinished",
    "TaskFailed",
    # Op types
    "GraphOp",
    "BranchOp",
    "EmitOp",
    "InterruptOp",
    "FuncOp",
    # Decorators
    "op",
    "graph",
    "check",
    "Verdict",
    "map_",
    "transform",
    "trigger",
    "reply",
    # State
    "StateSchema",
    "MemoryState",
    "Ref",
    "Cell",
    "ScratchRef",
    # Configs / params
    "EdgeConfig",
    "EdgeType",
    "Param",
    # Multimodal
    "Media",
    # Logging
    "LOGGER",
    # Registry
    "ResourceHub",
    "ConfigRegistry",
    "ConfigEntry",
    "CacheEntry",
    "REGISTRY",
    "HealthCheckResult",
    "ConfigStorage",
    "YamlConfigStorage",
    "JsonConfigStorage",
]
