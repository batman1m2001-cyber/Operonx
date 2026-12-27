"""The turn of a lane that the running code belongs to.

A lane (``@graph(lane=True)``) keeps one run of its graph alive at a time.
Each such run is a :class:`Turn`: it holds back the declared cells the run
writes until its first result leaves the lane, and it is what
``reply.hold`` pauses. Bound by the lane's own scheduler run and inherited
by every task it starts, like the run's state (``_scratch_var``).
"""

import asyncio
import contextvars
from typing import Any, Dict, List, Optional, Tuple

OPEN, COMMITTED, DROPPED = "open", "committed", "dropped"


class Turn:
    """One run of a lane: its draft of the declared cells, and its pause."""

    __slots__ = ("parent", "status", "values", "log", "gate")

    def __init__(self, parent: "Optional[Turn]" = None):
        self.parent = parent  # the turn of the lane round this one, if any
        self.status = OPEN
        #: cell -> what this turn reads back of its own uncommitted writes
        self.values: Dict[Any, Any] = {}
        #: the writes as they came. Replayed through the reducers at commit,
        #: so what others wrote to the cell meanwhile is merged, not lost.
        self.log: List[Tuple[int, tuple, Any]] = []
        self.gate: Optional[asyncio.Event] = None

    def commit(self, state) -> None:
        """The turn's writes become the run's. Later ones go straight through."""
        if self.status is not OPEN:
            return
        self.status = COMMITTED
        log, self.log = self.log, []
        self.values = {}
        token = current_turn.set(self.parent)
        try:
            for idx, ctx, value in log:
                state._write_cell(idx, ctx, value)
        finally:
            current_turn.reset(token)

    def drop(self) -> None:
        """The turn ended before anything left the lane: its writes never were."""
        if self.status is OPEN:
            self.status = DROPPED
            self.log = []
            self.values = {}

    def hold(self) -> None:
        if self.gate is None:
            self.gate = asyncio.Event()
        self.gate.clear()

    def resume(self) -> None:
        if self.gate is not None:
            self.gate.set()

    async def wait(self) -> None:
        """Return once neither this turn nor one round it is on hold."""
        turn = self
        while turn is not None:
            if turn.gate is not None and not turn.gate.is_set():
                await turn.gate.wait()
                turn = self
                continue
            turn = turn.parent


current_turn: contextvars.ContextVar = contextvars.ContextVar("operonx_lane_turn", default=None)


def writing_turn() -> Optional[Turn]:
    """The nearest turn that still holds its writes back, or None."""
    turn = current_turn.get()
    while turn is not None and turn.status is COMMITTED:
        turn = turn.parent
    return turn
