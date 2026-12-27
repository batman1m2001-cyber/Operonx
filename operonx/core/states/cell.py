"""Cell stores multi-context values for workflow state."""

from typing import Any, Dict, Optional

from operonx.core.states._lane_var import current_turn

DEFAULT_CONTEXT = ("main",)


class Cell:
    """Stores a variable that may have different values across contexts/iterations.

    Each workflow variable can exist in multiple contexts (e.g., loop iterations).
    Cell manages all values for a single variable.

    Attributes:
        contexts: Dict mapping context_id to value
        default_value: Fallback value when context doesn't exist
    """

    __slots__ = ("contexts", "default_value", "is_shared")

    def __init__(self, default_value: Any = None, is_shared: bool = False):
        """Initialize Cell with a default value.

        Args:
            default_value: Value returned when context doesn't exist
            is_shared: Indicates if the cell is shared across contexts
        """
        self.contexts: Dict[tuple, Any] = {}  # context_id -> value
        self.default_value = default_value
        self.is_shared = is_shared

    def __setitem__(self, context_id: Optional[str], value: Any) -> None:
        """Set value for a specific context.

        Args:
            context_id: Context ID (None = default context "main")
            value: Value to store
        """
        if self.is_shared or context_id is None:
            context_id = DEFAULT_CONTEXT
        self.contexts[context_id] = value

    def __getitem__(self, context_id: Optional[str] = None) -> Any:
        """Get value from a specific context, with parent fallback.

        Walks up the context hierarchy until a value is found:
        ("main", "[0]", "[1]") → ("main", "[0]") → ("main",)

        Args:
            context_id: Context ID (None = default context "main")

        Returns:
            Context value, parent context value, or default_value
        """
        if self.is_shared:
            mine = current_turn.get()
            if mine is not None:  # inside a lane: its own uncommitted write first, as a copy
                turn = mine
                while turn is not None:
                    if self in turn.values:
                        return mine.own(self, turn.values[self])
                    turn = turn.parent
                return mine.own(self, self.contexts.get(DEFAULT_CONTEXT, self.default_value))
        ctx = DEFAULT_CONTEXT if (self.is_shared or context_id is None) else context_id
        while ctx:
            if ctx in self.contexts:
                return self.contexts[ctx]
            ctx = ctx[:-1]
        return self.default_value

    def items(self):
        """Iterate (context_id, value) pairs."""
        return self.contexts.items()

    def __contains__(self, context_id: str) -> bool:
        """Check if context exists: 'context_id' in cell"""
        return context_id in self.contexts

    def __repr__(self) -> str:
        return f"Cell(contexts={len(self.contexts)}, default={self.default_value})"
