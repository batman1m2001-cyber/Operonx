"""The turn of a lane that the running code belongs to.

A lane (``@graph(lane=True)``) keeps one run of its graph alive at a time.
Each such run is a :class:`Turn`: it holds back the declared cells the run
writes until its first result leaves the lane, and it is what
``reply.hold`` pauses. Bound by the lane's own scheduler run and inherited
by every task it starts, like the run's state (``_run_var``).
"""

import asyncio
import contextvars
import copy
from typing import Any, Dict, List, Optional, Tuple

#: Types no one can change in place: read without a copy.
_PLAIN = frozenset({type(None), bool, int, float, complex, str, bytes})

OPEN, COMMITTED, DROPPED = "open", "committed", "dropped"


class Turn:
    """One run of a lane: its draft of the declared cells, and its pause."""

    __slots__ = ("parent", "status", "values", "log", "gate", "copies", "replaced_by", "cut")

    def __init__(self, parent: "Optional[Turn]" = None):
        self.parent = parent  # the turn of the lane round this one, if any
        self.status = OPEN
        #: cell -> what this turn reads back of its own uncommitted writes
        self.values: Dict[Any, Any] = {}
        #: the writes as they came. Replayed through the reducers at commit,
        #: so what others wrote to the cell meanwhile is merged, not lost.
        self.log: List[Tuple[int, tuple, Any]] = []
        self.gate: Optional[asyncio.Event] = None
        #: cell -> (the value it holds, this turn's own copy of it)
        self.copies: Dict[Any, Tuple[Any, Any]] = {}
        #: ctx of the item that took this turn's place, for the trace
        self.replaced_by: Optional[tuple] = None
        #: stopped on purpose, by a newer item or ``reply.stop``
        self.cut = False

    def own(self, cell, value: Any) -> Any:
        """*value*, read from a declared cell, as this turn may have it: a copy.

        An op that changes a value in place would otherwise change the cell
        itself, past the draft, and a turn that was replaced would leave its
        mark. So only what an op returns is written. One copy per value and
        turn: every read of an unchanged cell gives the same object.
        """
        if type(value) in _PLAIN:
            return value
        held = self.copies.get(cell)
        if held is not None and held[0] is value:
            return held[1]
        try:
            mine = copy.deepcopy(value)
        except Exception as e:
            raise TypeError(
                f"a lane reads a declared cell holding a {type(value).__name__}, which cannot be "
                f"copied ({e}). In a lane each run works on its own copy, so that a run replaced "
                f"midway leaves nothing behind. A live object (a connection, a lock, a stream's "
                f"state) belongs on a board, not in a cell."
            ) from e
        self.copies[cell] = (value, mine)
        return mine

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

    def paused(self) -> bool:
        """Is this turn, or one round it, on hold?"""
        turn = self
        while turn is not None:
            if turn.gate is not None and not turn.gate.is_set():
                return True
            turn = turn.parent
        return False

    async def wait(self) -> None:
        """Return once neither this turn nor one round it is on hold."""
        turn = self
        while turn is not None:
            if turn.gate is not None and not turn.gate.is_set():
                await turn.gate.wait()
                turn = self
                continue
            turn = turn.parent


#: Set by a lane round its scheduler run: called with an item's ctx as it leaves.
live_results: contextvars.ContextVar = contextvars.ContextVar("operonx_lane_results", default=None)
current_turn: contextvars.ContextVar = contextvars.ContextVar("operonx_lane_turn", default=None)


def cut_by_lane() -> bool:
    """Was the running code's turn, or one round it, stopped on purpose?"""
    turn = current_turn.get()
    while turn is not None and not turn.cut:
        turn = turn.parent
    return turn is not None


def writing_turn() -> Optional[Turn]:
    """The nearest turn that still holds its writes back, or None."""
    turn = current_turn.get()
    while turn is not None and turn.status is COMMITTED:
        turn = turn.parent
    return turn
