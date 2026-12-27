"""``@check`` — a rule on the data: yes or no, and why (``V2_BLOCK_CONTRACTS.md``, ``check``).

A check is a function op of kind ``check``. Its outputs are ``ok`` and ``reason``; it does
not change its input, so the blocks after it read the data where it came from.

* ``@check def short(text: str) -> bool`` only answers. A ``branch`` on ``ok`` picks the path.
* ``@check def scope(code: str) -> Verdict`` may also end the graph it is in: a
  ``Verdict(ok=False, reason, result=...)`` ends that graph there. The graph gives ``result``
  and sets its output ``decided`` to ``True``; the graph that holds it goes on and may branch
  on ``decided`` (``V2_BLOCK_CONTRACTS.md``, ``graph``, "Ending early"). A ``Verdict`` with no
  ``result`` ends nothing. Only a check declared ``-> Verdict`` can end its graph. The graph's
  normal path may give ``result`` too; when a check ended the graph, the check's wins.

Any exception a check raises is a failure of type ``invalid`` (``operonx.core.policy``).

How it is built: when the graph is built, each check declared ``-> Verdict`` gets a hidden
exit node (:class:`_GraphEnd`). A check that ends routes only to it, the way a branch routes
to the arm it chose (``__branch_target__``); the exit node writes ``result`` and ``decided``,
and the graph's scheduler starts nothing more in that run (``GraphOp.build``,
``Scheduler``).
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from functools import wraps
from typing import Any, Callable, Optional

from operonx.core.configs.op_config import OpType
from operonx.core.ops.base import END, BaseOp
from operonx.core.states.ref import Ref
from operonx.core.utils.auto_name import register_skip
from operonx.core.utils.common import Param

__all__ = ["Verdict", "check"]

_NO_RESULT = object()

#: The outputs every check has, and the two a check that can end its graph adds. The
#: hidden ones are read by the exit node and the scheduler, never by a project.
_ANSWER = ("ok", "reason")
_ENDING = ("__result__", "__branch_target__")

#: The output of a graph that holds a check declared ``-> Verdict``: reserved there. Its
#: ``result`` may also come from the normal path; a check that ended the graph wins.
_ENDED_OUTPUTS = ("decided",)
#: The exit node's own mark that it ended its graph (not the graph's output).
_ENDED = "__ended__"


@dataclass(frozen=True)
class Verdict:
    """What a check answers: ``ok``, ``reason``, and on a no, optionally the ``result`` its
    graph gives when it ends there.

    ``Verdict(False, "out of scope", result={...})`` ends the graph the check is in;
    ``Verdict(False, "too short")`` only says no.
    """

    ok: bool
    reason: Optional[str] = None
    result: Any = _NO_RESULT


def _ends_graph(fn: Callable) -> bool:
    """True when ``fn`` is declared ``-> Verdict``: a check that may end its graph."""
    from operonx.core.ops.transform.func_op import _return_annotation

    ann = _return_annotation(fn)
    return ann is Verdict or (isinstance(ann, str) and ann.rsplit(".", 1)[-1] == "Verdict")


def _result_keys(fn: Callable) -> list:
    """The named outputs of a check declared ``-> Verdict``: the keys of each dict literal
    a ``Verdict`` that may say yes carries as its ``result`` (``Verdict(True, result={"key":
    ...})``), in their order. A ``Verdict(False, ..., result=...)`` ends the graph and names
    none; a result built at run time names none."""
    return _yes_results(fn)[0]


def _yes_results(fn: Callable) -> tuple:
    """``(keys, built)`` of a check declared ``-> Verdict``: ``keys`` as
    :func:`_result_keys` gives them; ``built``, one ``(file, line, text)`` for each
    ``Verdict(True, result=...)`` whose result is not a dict literal of named keys (a
    variable, a call, a ``**`` spread). Its keys are known only at run time, so they can
    be no output of the check: the graph refuses to build (``validation``,
    "Check result")."""
    import ast
    import textwrap

    from operonx.core.ops.transform.func_op import _NESTED_SCOPES, _source_of

    try:
        source = textwrap.dedent(_source_of(fn))
        tree = ast.parse(source)
    except (OSError, TypeError, SyntaxError):
        return [], []
    if not tree.body or not isinstance(tree.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
        return [], []
    code = getattr(fn, "__code__", None)
    first = code.co_firstlineno if code is not None else 1
    file = code.co_filename if code is not None else "?"
    keys: list = []
    built: list = []
    pending = list(tree.body[0].body)
    while pending:
        node = pending.pop(0)
        if isinstance(node, _NESTED_SCOPES):
            continue
        pending.extend(ast.iter_child_nodes(node))
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if (f.id if isinstance(f, ast.Name) else getattr(f, "attr", None)) != "Verdict":
            continue
        given = {k.arg: k.value for k in node.keywords}
        said = node.args[0] if node.args else given.get("ok")
        if isinstance(said, ast.Constant) and said.value is False:
            continue
        result = node.args[2] if len(node.args) > 2 else given.get("result")
        if isinstance(result, ast.Dict):
            for key in result.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    if key.value not in keys:
                        keys.append(key.value)
        sure_yes = isinstance(said, ast.Constant) and said.value is True
        if sure_yes and result is not None and not _named_dict(result):
            text = ast.get_source_segment(source, result) or "..."
            built.append((file, first + node.lineno - 1, text))
    return keys, built


def _named_dict(node: Any) -> bool:
    """A dict literal whose every key is a string written there (no ``**`` spread)."""
    import ast

    return isinstance(node, ast.Dict) and all(
        isinstance(k, ast.Constant) and isinstance(k.value, str) for k in node.keys
    )


def _answer(node: BaseOp, got: Any, ends: bool) -> dict:
    """A check's outputs from what its function returned."""
    if isinstance(got, bool):
        return {"ok": got, "reason": None}
    if not isinstance(got, Verdict):
        raise TypeError(
            f"check '{node.name}' returned {type(got).__name__}; a check returns a bool "
            f"or a Verdict(ok, reason, result=...)"
        )
    out = {"ok": bool(got.ok), "reason": got.reason}
    if got.ok and isinstance(got.result, dict):
        # a yes with a result: its keys are the check's named outputs (`_result_keys`)
        given = {k: v for k, v in got.result.items() if k not in _ANSWER + _ENDING}
        unnamed = [k for k in given if k not in (node.outputs or {})]
        if unnamed:
            raise TypeError(
                f"check '{node.name}' said yes with a result holding {unnamed[0]!r}, which "
                f"is not one of its outputs: a yes result's keys are read from a dict "
                f"written in the Verdict call itself. Write Verdict(True, result="
                f"{{'state': value}}) and read {node.name}['state']"
            )
        out.update(given)
    if not got.ok and got.result is not _NO_RESULT:
        if not ends:
            raise TypeError(
                f"check '{node.name}' answered no with a result, which ends its graph; a "
                f"check that can end its graph is declared `-> Verdict`"
            )
        out["__result__"] = got.result
        out["__branch_target__"] = _GraphEnd.name_for(node)
    return out


def _core(fn: Callable, node: BaseOp, ends: bool) -> Callable:
    """The op's core: ``fn``, its answer turned into the check's outputs."""
    if inspect.iscoroutinefunction(fn):

        @wraps(fn)
        async def answer_async(**inputs):
            return _answer(node, await fn(**inputs), ends)

        return answer_async

    @wraps(fn)
    def answer(**inputs):
        return _answer(node, fn(**inputs), ends)

    return answer


def check(fn: Optional[Callable] = None, **options: Any) -> Any:
    """Turn a function into a check: a block of kind ``check`` with outputs ``ok`` and
    ``reason``. Bare (``@check``) or with what ``@op`` takes (``@check(exclude={"trace":
    ["call_code"]})``, ``retry=``…) but ``door=``, ``verb=`` and ``session=``.

    ::

        @check
        def digit_count(text: str) -> bool:
            "Twelve digits, no more."
            return sum(c.isdigit() for c in text) == 12

        @check
        def in_scope(call_code: str) -> Verdict:
            "A call of a third party is not judged."
            if call_code.startswith("Ben_thu_3"):
                return Verdict(False, "third party", result={"violation": False})
            return Verdict(True)

    It does no I/O and does not change its input. Any exception it raises is a failure of
    type ``invalid``.
    """
    from operonx.core.ops.transform.func_op import op

    if fn is None:
        return lambda f: check(f, **options)
    taken = [k for k in ("door", "verb") if k in options]
    if taken:
        raise TypeError(f"@check takes no {taken[0]}=: the name says what the block is")
    if inspect.isgeneratorfunction(fn) or inspect.isasyncgenfunction(fn):
        raise TypeError(f"@check {fn.__name__}: a check answers once; it cannot be a generator")
    ends = _ends_graph(fn)
    named, built = _yes_results(fn)
    named = named if ends else []
    # read by the graph's validation ("Check result"): it refuses to build such a graph
    fn._check_yes_built = tuple(built)
    clash = [k for k in named if k in _ANSWER + _ENDING]
    if clash:
        raise TypeError(
            f"@check {fn.__name__}: a yes Verdict's result names {clash[0]!r}, which is the "
            f"check's own output; name it otherwise"
        )
    keys = list(_ANSWER) + (list(_ENDING) if ends else []) + named
    make = op(fn, _pure="check", **options)

    @wraps(fn)
    def wrapper(**kwargs):
        node = make(return_keys=keys, **kwargs)
        node.kind = "check"
        node._set_core(_core(fn, node, ends))
        return node

    register_skip(wrapper)
    wrapper.__wrapped__ = fn
    return wrapper


class _GraphEnd(BaseOp):
    """Hidden: where a check declared ``-> Verdict`` ends its graph.

    Added by ``GraphOp.build`` for each such check, on an edge from it. It runs when the
    check ends the graph and writes the graph's ``result`` (the ``Verdict``'s) and
    ``decided`` (``True``); when the check let the graph go on, it writes nothing, and the
    graph's ``decided`` is ``False`` (``GraphOp.run``, ``ExecOp.run``): with two such
    checks, two exit nodes writing ``False`` would give the graph two answers.
    Once a check ended the graph, no other check's exit node runs there; one already
    running beside it when it ended (two checks side by side) writes nothing: the first
    result stands (``peers``, the graph's exit nodes). The one that ended it also marks
    itself (``__ended__``, its own cell), so the graph gives that check's result even when a
    block of its normal path, running beside, wrote ``result`` after it (:func:`ended_result`).
    """

    type: OpType = "code"
    kind_default = "check"

    __slots__ = ["of", "peers"]

    def __init__(self, of: BaseOp, graph: Any):
        super().__init__(name=self.name_for(of))
        self.of = of
        self._init_io(
            {
                "__result__": Param(value=Ref(of, "__result__", optional=True)),
                "__target__": Param(value=Ref(of, "__branch_target__", optional=True)),
            },
            {"result": Param(), "decided": Param(type=bool), _ENDED: Param(type=bool)},
            None,
            {"result": Ref(graph, "result"), "decided": Ref(graph, "decided")},
        )
        self._set_core(self._end)
        self.description = f"Where {of.name} ends the graph"
        self.peers: tuple = ()

    @staticmethod
    def name_for(of: BaseOp) -> str:
        return f"{of.name}__end"

    @property
    def hidden(self) -> dict:
        """How the IR marks it: the exit of the check it belongs to."""
        return {"role": "exit", "of": self.of.name}

    def _end(self, __result__: Any = None, __target__: Optional[str] = None) -> dict:
        if __target__ != self.name:
            return {}  # `decided` is False when no exit wrote it (`GraphOp.run`)
        return {"result": __result__, "decided": True, _ENDED: True}

    async def run(self, state: Any, context_id: Any = None):
        """As any op's, unless another check already ended the graph here: then it gives
        nothing, and the graph keeps that check's ``result`` and one ``decided``."""
        if any(state[p.full_name, "decided", context_id] for p in self.peers if p is not self):
            yield context_id, {}
            return
        async for item in super().run(state, context_id):
            yield item


def ended_result(graph: Any, state: Any, context_id: Any) -> Any:
    """The ``result`` of the check that ended *graph* at *context_id* (read once the graph
    said ``decided``): the exit node that marked itself gives its check's ``__result__``."""
    for op in graph._ops.values():
        if isinstance(op, _GraphEnd) and state[op.full_name, _ENDED, context_id]:
            return state[op.of.full_name, "__result__", context_id]
    return None


def wire_ends(graph: Any) -> bool:
    """Give each check of *graph* declared ``-> Verdict`` its exit node; True if any.

    Called by ``GraphOp.build`` once the graph's children are built. ``result`` and
    ``decided`` are then the graph's outputs, written by the exit nodes only.
    """
    from operonx.core.utils.context import _current_graph

    # A check in the chain after END ends nothing: the run is over; its no stops the chain
    # (`Scheduler._run_finals`).
    finals = set(getattr(graph, "_finals", ()) or ())
    enders = [
        op
        for op in list(graph._ops.values())
        if op.kind == "check" and "__result__" in (op.outputs or {}) and op.name not in finals
    ]
    if not enders:
        return False
    if getattr(graph, "_synthetic", False):
        raise TypeError(
            f"check {enders[0].name!r} can end its graph and sits in a loop; a check in a "
            f"loop only answers: declare it `-> bool`"
        )
    # an output an op of the graph writes (`op["x"] >> PARENT["result"]`)
    taken = [name for name in _ENDED_OUTPUTS if (graph._output_writers or {}).get(name)]
    if taken:
        raise ValueError(
            f"graph {graph.name!r} holds check {enders[0].name!r}, which can end it, and "
            f"declares its own output {taken[0]!r}: `decided` is the output an ending check "
            f"gives (`result` may come from both)"
        )
    for of in enders:
        # `check >> END` forwards every output of the check to the graph; the two
        # the exit node reads are not the graph's, and a `__branch_target__` among
        # the graph's outputs would route the graph that holds it.
        for key in _ENDING:
            param = of.outputs[key]
            if isinstance(param.value, Ref) and param.value.raw_source is graph:
                param.value = None
            (graph.outputs or {}).pop(key, None)
    token = _current_graph.set(graph)
    ends = []
    try:
        for of in enders:
            end = _GraphEnd(of, graph)
            ends.append(end)
            graph.add_edge(of.name, end.name)
            if graph.exits:  # else found as one: it has no successor
                graph.add_edge(end.name, END.name)
    finally:
        _current_graph.reset(token)
    for end in ends:
        end.peers = tuple(ends)
    return True
