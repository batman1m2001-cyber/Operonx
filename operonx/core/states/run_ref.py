"""An input the run gives, not another block: a board, ``now``, ``seed``.

It passes ``_params.resolve_value()`` and ``StateSchema._build()`` as a literal default;
``BaseOp.get_inputs()`` puts the live value in its place.
"""


class RunRef:
    __slots__ = ("key",)

    #: What makes the value the first time the run reads it; None: the run was given it.
    make = None

    def __init__(self, key: str) -> None:
        self.key = key

    def __repr__(self) -> str:
        return f"<the run's {self.key}>"
