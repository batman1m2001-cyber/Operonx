"""An input the run gives, not another block: a board, ``now``, ``seed``.

It passes ``_params.resolve_value()`` and ``StateSchema._build()`` as a literal default;
``BaseOp.get_inputs()`` puts the live value in its place.
"""

from typing import Any


class RunRef:
    __slots__ = ("key",)

    #: What makes the value the first time the run reads it; None: the run was given it.
    make = None

    def __init__(self, key: str) -> None:
        self.key = key

    def __repr__(self) -> str:
        return f"<the run's {self.key}>"


#: What ``@board`` (``operonx.boards``) leaves on a class: how a block refers to it.
_MARK = "__operonx_board__"


def is_board(value: Any) -> bool:
    """True for a class marked ``@board`` (not for a plain subclass of one)."""
    return isinstance(value, type) and _MARK in vars(value)
