"""``Session``: state shared by the blocks of one run and gone when it ends (kind ``session``).

``docs/V2_BLOCK_CONTRACTS.md``, ``session``. A session is declared once, with its fields; each
field is a type, made with no arguments when a run first touches the session::

    CALL = Session("call", "The live state of one call.", fields={"clock": CallClock,
                                                                  "gate": ChainGate})

**Operations**, as on a store: a function marked ``@CALL.reads`` or ``@CALL.writes`` *is* an
operation; its first parameter is the session's live object (``s.clock``, ``s.gate``)::

    @CALL.writes
    async def claim_turn(s, transcript: str, kind: str = "audio") -> dict:
        ...

In a ``@graph``, ``claim_turn(transcript=...)`` is a node of kind ``session`` (verb ``get`` for a
read, ``set`` for a write, :class:`SessionOp`). Its outputs are a store operation's: the keys of
the dict literals it returns when its every ``return`` is one, else one output, ``value``. One
operation is one node: it may wait, read again and write. Called with the live object first, it runs on it;
called with keywords only inside a run (from an op's body), on that run's session.

**By reference.** A block that declares ``session=CALL`` (``@op``, ``@trigger`` or ``@reply``,
on the decorator or where it is called) gets the live object as its parameter ``session``.
No node and no dispatch are added: the input is bound to the run's object, as
``SCRATCH[...]`` is, and the IR shows the edge (the node's ``session``).

The live object belongs to the run: one per run, made when it is first touched, gone with
the run. A job's items are each a run of their own. A ``@transform`` or a ``@check`` takes
no session.
"""

from __future__ import annotations

import copy
import functools
import inspect
import sys
import types
from functools import wraps
from typing import Any, Callable, Dict, List, Optional, Tuple

from operonx.core.configs import OpType
from operonx.core.ops.base import SCALAR_OUTPUT
from operonx.core.ops.transform.func_op import (
    FuncOp,
    _return_annotation,
    _shape_of,
    _snapshot_source,
)
from operonx.core.states.scratch_ref import ScratchRef
from operonx.core.utils.auto_name import register_skip
from operonx.core.utils.common import Param
from operonx.stores import _Declared

__all__ = ["Session", "SessionOp"]

#: A session operation's verbs: the kind ``session``'s (``operonx.core.kinds``).
VERBS = ("get", "set")


class _SessionRef(ScratchRef):
    """An input bound to a run's session: resolved where ``SCRATCH[...]`` is, and made the
    first time a run reads it (``BaseOp.get_inputs``)."""

    __slots__ = ("make", "session")

    def __init__(self, session: "Session") -> None:
        super().__init__(f"$session:{session.name}")
        self.session = session
        self.make = session._new

    def __repr__(self) -> str:
        return f"Session({self.session.name!r})"


class Session(_Declared):
    """State shared by the blocks of one run: ``CALL = Session("call", fields={...})``.

    ``fields`` names each field and its type; the type is called with no arguments when a run
    first touches the session. ``@CALL.reads`` / ``@CALL.writes`` make its operations;
    ``session=CALL`` on a block gives the block the live object."""

    kind = "session"
    __slots__ = ("fields", "_ref")

    def __init__(self, name: str, description: str = "", *, fields: Dict[str, Any]) -> None:
        super().__init__(name, description)
        self.file = sys._getframe(1).f_code.co_filename  # the project's file, not this one
        if not isinstance(fields, dict) or not fields:
            raise TypeError(f"Session({self.name!r}): fields= is a dict of name to type")
        for key, kind in fields.items():
            if not (isinstance(key, str) and key.isidentifier()) or not callable(kind):
                raise TypeError(
                    f"Session({self.name!r}): each field is a name and a type made with no "
                    f"arguments, got {key!r}: {kind!r}"
                )
        self.fields: Dict[str, Any] = dict(fields)
        self._ref = _SessionRef(self)

    def _new(self) -> types.SimpleNamespace:
        """A fresh live object: each field's type, made with no arguments."""
        return types.SimpleNamespace(**{k: make() for k, make in self.fields.items()})

    def _live(self, state: Any) -> types.SimpleNamespace:
        """The run's live object, made the first time the run touches it."""
        scratch = state._scratch
        live = scratch.get(self._ref.key)
        if live is None:
            live = scratch[self._ref.key] = self._new()
        return live

    def _current(self) -> types.SimpleNamespace:
        """The live object of the run this code is in."""
        from operonx.core.states._scratch_var import _current_state_var

        try:
            state = _current_state_var.get()
        except LookupError:
            raise TypeError(
                f"session {self.name!r} lives in a run: outside one, give an operation the live "
                "object first"
            ) from None
        return self._live(state)

    # -- the operations ----------------------------------------------------

    def reads(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        """The function is an operation that reads this session."""
        return self._operation(fn, "reads", idempotent=False)

    def writes(self, fn: Optional[Callable[..., Any]] = None, *, idempotent: bool = False) -> Any:
        """The function is an operation that writes this session: ``@CALL.writes`` or
        ``@CALL.writes(idempotent=True)`` when the same call twice is one change (only then is
        it retried)."""
        if fn is None:
            return lambda f: self._operation(f, "writes", idempotent=idempotent)
        return self._operation(fn, "writes", idempotent=idempotent)

    def _operation(self, fn: Callable[..., Any], how: str, *, idempotent: bool) -> Any:
        from operonx.core.ops._shortcuts import split_shorthand_kwargs

        if not isinstance(fn, types.FunctionType):
            raise TypeError(f"@{self.name}.{how} takes a function, got {fn!r}")
        params = list(inspect.signature(fn).parameters.values())
        if not params or params[0].kind not in (
            params[0].POSITIONAL_ONLY,
            params[0].POSITIONAL_OR_KEYWORD,
        ):
            raise TypeError(
                f"session operation {fn.__name__}() takes the session's live object as its "
                f"first parameter: def {fn.__name__}(s, ...)"
            )
        _snapshot_source(fn)
        own = frozenset(
            p.name for p in params[1:] if p.kind not in (p.VAR_KEYWORD, p.VAR_POSITIONAL)
        )
        session, verb = self, ("get" if how == "reads" else "set")

        def node(kwargs: Dict[str, Any]) -> Any:
            mappings, settings = split_shorthand_kwargs(kwargs, None, own=own)
            return SessionOp(
                code_fn=fn,
                session=session,
                verb=verb,
                idempotent=idempotent,
                _mappings=mappings or None,
                **settings,
            )

        @functools.wraps(fn)
        def operation(*args: Any, **kwargs: Any) -> Any:
            if args:  # the live object given: another operation, or a test
                return fn(*args, **kwargs)
            from operonx.core.ops.graph.graph_op import GraphOp

            if GraphOp.get_current_graph() is not None:
                return node(kwargs)
            return fn(session._current(), **kwargs)

        register_skip(operation)
        register_skip(node)
        return operation


class SessionOp(FuncOp):
    """A node that runs one operation of a session on the run's live object.

    Made by calling a function marked ``@<session>.reads`` / ``.writes`` in a graph; not made
    by hand.

    Inputs:
        The operation's parameters after the first (the live object).

    Outputs:
        value: What the operation returns.
    """

    type: OpType = "code"
    kind_default = "session"

    __slots__ = ["session", "idempotent", "_named"]  # `verb`: FuncOp's

    def __init__(
        self,
        code_fn: Callable,
        session: Session,
        verb: str,
        idempotent: bool = False,
        **kwargs: Any,
    ):
        if verb not in VERBS:
            raise ValueError(f"a session operation's verb is 'get' or 'set', got {verb!r}")
        name = getattr(code_fn, "__name__", "operation")
        if kwargs.get("cache"):
            raise ValueError(
                f"session operation {name}() is never memoised: the session changes during the run"
            )
        if verb == "set" and not idempotent:
            if kwargs.get("retry") not in (None, False):
                raise ValueError(
                    f"session operation {name}() writes {session.name!r} and is not idempotent: "
                    f"it is never retried. Declare it @{session.name}.writes(idempotent=True) if "
                    f"the same call twice is one change"
                )
            kwargs["retry"] = False
        self.session = session
        self.verb = verb
        self.idempotent = bool(idempotent)
        kwargs.setdefault("name_hint", name)
        super().__init__(code_fn=code_fn, **kwargs)
        self._set_core(self._core_of(code_fn))

    def _parse_function(
        self, code_fn: Optional[Callable], return_keys: Optional[List[str]]
    ) -> Tuple[Dict[str, Param], Dict[str, Param], frozenset]:
        """The function's parameters after the live object are the inputs; its outputs are the
        keys of the dict literals it returns, when its every return is one, else ``value``
        (a store operation's rule, ``providers/ops/store.py``)."""
        shape = _shape_of(code_fn)
        inputs = {
            name: Param(type=ann, required=required, default=default)
            for name, ann, required, default in shape.inputs[1:]
        }
        # read where the code is, before `__init__` sets the rest: the core needs it
        self._named = bool(shape.static_outputs)
        if self._named:
            outputs = {
                key: copy.copy(shape.outputs[key]) if key in shape.outputs else Param()
                for key in sorted(shape.static_outputs)
            }
            return inputs, outputs, shape.static_outputs
        ret = _return_annotation(code_fn)
        outputs = {SCALAR_OUTPUT: Param(type=None if ret is inspect.Signature.empty else ret)}
        return inputs, outputs, frozenset({SCALAR_OUTPUT})

    def _core_of(self, fn: Callable) -> Callable:
        """The op's core: the run's live object, the operation on it, its dict (named
        outputs) or ``value``."""
        session = self.session

        if self._named:
            if inspect.iscoroutinefunction(fn):

                @wraps(fn)
                async def named_async(**inputs: Any) -> Dict[str, Any]:
                    return await fn(session._current(), **inputs) or {}

                return named_async

            @wraps(fn)
            def named(**inputs: Any) -> Dict[str, Any]:
                return fn(session._current(), **inputs) or {}

            return named

        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def run_async(**inputs: Any) -> Dict[str, Any]:
                return {SCALAR_OUTPUT: await fn(session._current(), **inputs)}

            return run_async

        @wraps(fn)
        def run(**inputs: Any) -> Dict[str, Any]:
            return {SCALAR_OUTPUT: fn(session._current(), **inputs)}

        return run

    @property
    def operation(self) -> Dict[str, Any]:
        """What the IR says of the operation: its session, name, verb, parameters, return."""
        from operonx.providers.ops.store import operation_signature

        return {
            "session": self.session.name,
            "name": self.code_fn.__name__,
            "verb": self.verb,
            "idempotent": self.idempotent,
            **operation_signature(self.code_fn),
        }

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        return {**super().specific_metadata, "session": self.session.name, "verb": self.verb}


def _session_of(value: Any) -> Optional[Session]:
    """The ``Session`` an input is bound to, or None."""
    return value.session if isinstance(value, _SessionRef) else None
