"""``map_`` — one graph or block per item of a list (``V2_BLOCK_CONTRACTS.md``, ``map``).

::

    scored = map_(score_turn, over=turns["items"], parallel=8)
    report = summarise(results=scored["results"], failures=scored["failures"])
    START >> turns >> scored >> report >> END

``score_turn`` is a ``@graph`` or a block's function (``@op``, ``@check``). Each item is its
input: the item itself when it takes one parameter, else a dict of its parameters by name.

Outputs: ``results``, the outputs of each item that did not fail, as a dict, in the order of
the items; ``failures``, one ``{"index", "item", "failed"}`` for each item that failed, with its
typed ``failed`` value (``CONTRACTS`` §1.3). It joins strictly: what follows runs once, after
every item, whatever each item's graph did (ended early, failed). An item's graph never ends
the graph around the map. ``on_item_failed="fail"`` makes the map itself fail, once every item
has run, when one failed.

How it is built: a ``MapOp`` is a graph holding the one block, which it runs once per item, at
most ``parallel`` at a time, each in a context of its own below the map's; an item's failure
reaches the map as it reaches an error edge, typed and handled.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any, Callable, Dict, List, Mapping, Optional

from operonx.core.ops._events import Failure, HandOff
from operonx.core.ops.base import END, PARENT, START, BaseOp
from operonx.core.ops.graph.graph_op import GraphOp
from operonx.core.states.ref import Ref
from operonx.core.utils.auto_name import auto_name, register_skip
from operonx.core.utils.common import Param
from operonx.core.utils.context import get_current

__all__ = ["MapOp", "map_"]

_ON_ITEM_FAILED = ("skip", "fail")


def _parameters(flow: Callable) -> List[str]:
    try:
        return [
            name
            for name, p in inspect.signature(flow).parameters.items()
            if p.kind not in (p.VAR_KEYWORD, p.VAR_POSITIONAL)
        ]
    except (TypeError, ValueError) as exc:
        raise TypeError(f"map_: cannot read the parameters of {flow!r}: {exc}") from exc


class MapOp(GraphOp):
    """One graph or block per item of a list. Made by :func:`map_`."""

    kind_default = "map"

    __slots__ = ["each", "_params", "parallel", "on_item_failed"]

    def __init__(
        self,
        flow: Callable,
        over: Any,
        parallel: int = 8,
        on_item_failed: str = "skip",
        **kwargs,
    ):
        if isinstance(flow, BaseOp) or not callable(flow):
            raise TypeError(
                f"map_ takes a @graph or a block's function (@op, @check), got {flow!r}: it "
                f"makes the block itself, with each item as its input"
            )
        if isinstance(parallel, bool) or not isinstance(parallel, int) or parallel < 1:
            raise ValueError(f"map_(parallel=...) takes an int >= 1, got {parallel!r}")
        if on_item_failed not in _ON_ITEM_FAILED:
            raise ValueError(
                f"map_(on_item_failed=...) is 'skip' or 'fail', got {on_item_failed!r}"
            )
        params = _parameters(flow)
        if "over" in params:
            raise ValueError(
                f"map_({getattr(flow, '__name__', flow)}, ...): the mapped block takes a "
                f"parameter named 'over', which is the map's own input; rename it"
            )
        super().__init__(
            inputs={"over": over},
            outputs={"results": Param(type=list), "failures": Param(type=list)},
            bound="io",
            **kwargs,
        )
        self._params = tuple(params)
        self.parallel = parallel
        self.on_item_failed = on_item_failed
        with self:
            named = {} if "name" in params else {"name": getattr(flow, "__name__", "each")}
            self.each = flow(**{p: PARENT[p] for p in params}, **named)
            if not isinstance(self.each, BaseOp):
                raise TypeError(
                    f"map_: {getattr(flow, '__name__', flow)}(...) made {self.each!r}, not a block"
                )
            if self.each.is_gen:
                raise TypeError(
                    f"map_: {self.each.name} is a generator; a map runs one block per item, "
                    f"each giving one answer"
                )
            START >> self.each >> END
        if not self.description:
            self.description = f"{self.each.name} for each item"

    def _setup_schema(self):
        super()._setup_schema()
        # An item's values are written by the map, item by item: no caller passes them.
        for name in self._params:
            param = self.inputs.get(name)
            if param is not None and not isinstance(param.value, Ref):
                param.required = False

    def build(self):
        super().build()
        # An item that fails is the map's to record, typed, as an error edge has it.
        self.each._error_routes = True
        self._scheduler = _EachItem(self)

    def _bind(self, item: Any) -> Dict[str, Any]:
        """The block's inputs for one item."""
        if len(self._params) == 1:
            return {self._params[0]: item}
        if isinstance(item, Mapping):
            return {name: item[name] for name in self._params if name in item}
        raise TypeError(
            f"map {self.name}: {self.each.name} takes {list(self._params)}, so each item is a "
            f"dict of them; got {type(item).__name__}"
        )


class _EachItem:
    """What a ``MapOp`` runs in place of a scheduler: its block, once per item."""

    __slots__ = ("map",)

    def __init__(self, map_op: MapOp):
        self.map = map_op

    async def run(self, state, context_id: tuple, output_queue=None):
        from operonx.core.policy import failed_of

        m = self.map
        items = m.get_inputs(state, context_id).get("over")
        items = list(items) if items is not None else []
        schema = state.schema
        cells = {name: schema.get_index(m.full_name, name) for name in m._params}
        gate = asyncio.Semaphore(m.parallel)
        done: List[Optional[tuple]] = [None] * len(items)

        async def one(i: int, item: Any) -> None:
            async with gate:
                ctx = context_id + (f"{m.name}#{i}",)
                try:
                    values = m._bind(item)
                except TypeError as exc:
                    done[i] = ("failed", failed_of(exc, attempts=1, block=m.name, kind=m.kind))
                    return
                for name, value in values.items():
                    if cells[name] >= 0:
                        state._write_cell(cells[name], ctx, value)
                outcome = ("ok", {})
                async for _ctx, result in m.each.run(state, ctx):
                    if isinstance(result, Failure):
                        if result.__class__ is HandOff:
                            continue  # a retry's wait: the block goes on here
                        outcome = ("failed", result.failed)
                    elif isinstance(result, dict):
                        outcome = (
                            "ok",
                            {k: v for k, v in result.items() if not k.startswith("__")},
                        )
                done[i] = outcome

        await asyncio.gather(*(one(i, item) for i, item in enumerate(items)))
        results = [out for how, out in done if how == "ok"]
        failures = [
            {"index": i, "item": items[i], "failed": out}
            for i, (how, out) in enumerate(done)
            if how == "failed"
        ]
        if failures and m.on_item_failed == "fail":
            first = failures[0]["failed"]
            raise RuntimeError(
                f"map {m.name}: {len(failures)} of {len(items)} items failed; the first "
                f"(item {failures[0]['index']}): {first['type']}: {first['message']}"
            )
        return {"results": results, "failures": failures}, [], False


@register_skip
def map_(
    flow_or_block: Callable,
    *,
    over: Any,
    parallel: int = 8,
    on_item_failed: str = "skip",
) -> MapOp:
    """One graph or block per item of a list: ``map_(score_turn, over=turns["items"])``.

    Args:
        flow_or_block: a ``@graph``, or a block's function (``@op``, ``@check``). Each item
            is its input: the item itself when it takes one parameter, else a dict of its
            parameters by name.
        over: the list (a ``Ref``).
        parallel: the most items running at once.
        on_item_failed: ``"skip"`` (the default): a failed item is in ``failures`` and not
            in ``results``. ``"fail"``: the map fails once every item has run.

    Outputs ``results`` and ``failures``; see :mod:`operonx.core.ops.flow.map_op`.
    """
    name = auto_name()
    graph = get_current()
    taken = graph._ops if graph is not None else {}
    if not name or name in taken:
        name = f"map_{1 + sum(1 for op in taken.values() if isinstance(op, MapOp))}"
    return MapOp(
        flow_or_block, over=over, parallel=parallel, on_item_failed=on_item_failed, name=name
    )
