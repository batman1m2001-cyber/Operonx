"""The backends of a ``queue:<name>`` resource: messages handed from one graph to another.

A queue is declared in the project's code (``operonx.stores.Queue``); its nodes are
:class:`operonx.providers.ops.queue.QueueOp`, and a job may drain it
(``JobOp(..., items=ORDERS)``). Built: ``memory`` and ``sqlite``; ``postgres`` and ``redis``
are named and not built yet. Not ``operonx.app.queue.RunQueue``, which queues runs.
"""

from typing import Any

from operonx.providers.queue.config import QueueConfig, QueueType

__all__ = ["QueueConfig", "QueueType", "create_queue"]


def create_queue(config: QueueConfig) -> Any:
    """The backend a ``queue:`` resource names.

    Raises:
        NotImplementedError: For a backend of 2.0 that is not built yet.
        ValueError: For an ``api_type`` that is not a queue backend, or a ``sqlite`` one with
            no ``path``.
    """
    from operonx.providers.queue.sqlite import SqliteMessages

    if config.api_type == QueueType.MEMORY:
        return SqliteMessages(config, ":memory:")
    if config.api_type == QueueType.SQLITE:
        if not config.path:
            raise ValueError("a sqlite queue needs path: in its resource (the database file)")
        return SqliteMessages(config, config.path)
    if config.api_type in (QueueType.POSTGRES, QueueType.REDIS):
        raise NotImplementedError(
            f"Queue backend '{config.api_type.value}' is not built yet. Available today: "
            f"{QueueType.MEMORY.value}, {QueueType.SQLITE.value}."
        )
    raise ValueError(f"Unsupported queue backend: {config.api_type}")
