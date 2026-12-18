"""MemoryOp — one ``recall``, ``keep`` or ``forget`` of a :class:`Memory`, as a node (kind
``memory``).

operonx's ``docs/V2_BLOCK_CONTRACTS.md``, ``memory``: a composite on a ``store``. It is made
by calling one of a memory's operations in a ``@graph``, never by hand::

    MEMORY = Memory("assistant", resource="store:main")

    @graph
    def note(person):
        kept = MEMORY.keep(owner=person, item={"kind": "preference", "text": "Short reports"})
        got = MEMORY.recall(owner=person, query="reports")
        START >> kept >> got >> END

Ports, by verb:

==========  ==============================================  =========
verb        in                                              out
==========  ==============================================  =========
``recall``  ``owner``, ``query``, ``key``, ``limit``         ``items``
``keep``    ``item``, ``owner``, ``key``                     ``item``
``forget``  ``key``, ``owner``                               ``done``
==========  ==============================================  =========

It is a store operation (:class:`~operonx.providers.ops.store.StoreOp`) whose kind is
``memory``: it runs on the store's per-resource handle, in a worker thread; it fails as a
``store`` block does. ``keep`` is never retried; ``recall`` may take ``retry=`` and ``cache=``;
``forget`` is idempotent.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

from operonx.core.utils.common import Param
from operonx.providers.ops.store import StoreOp

__all__ = ["MemoryOp", "VERBS"]

#: The kind ``memory``'s verbs (``operonx.core.kinds``), and the store verb of each.
VERBS = {"recall": "read", "keep": "write", "forget": "write"}


class MemoryOp(StoreOp):
    """A node that runs one of a memory's operations: verb ``recall``, ``keep`` or ``forget``.

    Its ports are its operation's; ``static_ports(verb)`` gives them for ``operonx blocks``.
    """

    type = "memory"
    kind_default = "memory"

    __slots__ = []

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Optional[Dict[str, Dict[str, Param]]]:
        """The ports of *verb*, ``{"in": ..., "out": ...}``; None with no verb."""
        if verb is None:
            return None
        owner = Param(type=str, default=None, description="Whose items; None is every owner")
        key = Param(type=str, default=None, description="One item's id")
        if verb == "recall":
            return {
                "in": {
                    "owner": owner,
                    "query": Param(type=str, default=None, description="Words the items share"),
                    "key": key,
                    "limit": Param(type=int, default=10, description="The most items; None all"),
                },
                "out": {"items": Param(type=list, required=True, description="The items")},
            }
        if verb == "keep":
            return {
                "in": {
                    "item": Param(
                        type=dict,
                        required=True,
                        description="kind and text; owner, source, confidence, expires",
                    ),
                    "owner": owner,
                    "key": key,
                },
                "out": {
                    "item": Param(type=dict, description="The item kept; None for no such key")
                },
            }
        return {
            "in": {
                "key": Param(type=str, required=True, description="The item's id"),
                "owner": owner,
            },
            "out": {"done": Param(type=bool, required=True, description="It was there")},
        }

    def __init__(
        self,
        code_fn: Callable,
        stores: Tuple[Any, ...],
        verb: str,
        idempotent: bool = False,
        *,
        memory_verb: str,
        **kwargs: Any,
    ):
        if VERBS.get(memory_verb) != verb:
            raise ValueError(f"MemoryOp: {memory_verb!r} is not a {verb} of a memory")
        super().__init__(code_fn, stores, verb, idempotent, **kwargs)
        self.verb = memory_verb  # the handle was chosen by the store verb, above
