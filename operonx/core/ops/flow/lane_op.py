"""LaneOp — the node behind ``reply.stop``, ``reply.hold`` and ``reply.resume``.

A lane is a graph of which one run is alive at a time (``@graph(lane=True)``).
What acts on that run is a node like any other, reached by an ordinary branch,
so the decision is an edge of the flow::

    reply = answer(text=heard["text"])
    heard >> (
        if_(heard["kind"] == "new", reply)
        .if_(heard["kind"] == "unsure", reply.hold)
        .else_(reply.resume)
    )

The node itself computes nothing: the scheduler acts on the lane when it runs.
With no run alive it does nothing.
"""

from operonx.core.configs.op_config import OpType
from operonx.core.ops.base import BaseOp

__all__ = ["LaneOp"]

ACTIONS = ("stop", "hold", "resume")


class LaneOp(BaseOp):
    """Stops, holds or resumes the live run of a lane.

    Args:
        lane: Name of the lane, a graph beside this op.
        action: ``"stop"``, ``"hold"`` or ``"resume"``.
    """

    type: OpType = "lane"
    kind_default = "branch"

    __slots__ = ("lane", "action")

    def __init__(self, lane: str, action: str, **kwargs):
        if action not in ACTIONS:
            raise ValueError(f"LaneOp action must be one of {ACTIONS}, got {action!r}")
        super().__init__(**kwargs)
        self.lane = lane
        self.action = action
        self._set_core(lambda: {})
