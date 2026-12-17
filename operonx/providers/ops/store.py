"""StoreOp — one operation of a project's store, as a node of a graph (kind ``store``).

A store operation is a function a project writes in its ``store.py`` and marks with its
store (``docs/V2_BLOCK_CONTRACTS.md``, ``store``)::

    LEDGER = Store("ledger", "Every transaction.", resource="store:main",
                   tables=["transactions", "accounts"])

    @LEDGER.reads
    def transactions(db, until: str | None = None) -> list[dict]:
        "Every transaction up to the day until, oldest first."
        ...

    @LEDGER.writes(idempotent=True)
    def change(db, added: list[dict] = ()) -> list[int]:
        ...

Called in a ``@graph``, ``transactions(until=...)`` is a ``StoreOp``: verb ``read`` (or
``write``), its resource the store's. A function marked by several stores on one resource
(``@LEDGER.reads @INBOX.reads``) is one operation of each, on one handle. Its inputs are the function's parameters after the
first. Its outputs are read as a transform's: a function whose every ``return`` is a dict
literal (``return {"rows": ..., "total": ...}``) gives those keys as outputs; any other gives
one output ``value``, what the function returns. The first parameter, the
backend's handle, is given by the library when the node runs: a write runs in one database
transaction, and an operation the function calls on the same resource (with keywords) runs on
that handle. The backend is looked up when the node runs, and again after the hub changed. A
plain ``def`` operation runs in a worker thread (``bound="cpu"``), never on the event loop;
an ``async def`` one on the loop, with the backend's async handle.

Policies: a read may take ``retry=`` and ``cache=``. A write is never retried (not even by
the run's default retry) unless it is declared ``idempotent=True``, and is never memoised.
A write declared ``replace=True`` empties its stores' tables first, on its own handle, so the
new content replaces the old in one transaction.
"""

from __future__ import annotations

import copy
import inspect
from functools import wraps
from typing import Any, Callable, Dict, List, Optional, Tuple

from operonx.core.configs import OpType
from operonx.core.ops.base import SCALAR_OUTPUT
from operonx.core.ops.transform.func_op import FuncOp, _return_annotation, _shape_of
from operonx.core.utils.common import Param

__all__ = ["StoreOp", "operation_signature"]

#: A store operation's verbs: the kind ``store``'s (``operonx.core.kinds``).
VERBS = ("read", "write")


def _annotation(t: Any) -> Optional[str]:
    """An annotation as text: ``"list[dict]"``, ``"str"``; None when there is none."""
    if t is None or t is inspect.Parameter.empty:
        return None
    return t if isinstance(t, str) else inspect.formatannotation(t)


def operation_signature(fn: Callable) -> Dict[str, Any]:
    """An operation's parameters (the handle left out) and return, as the IR shows them."""
    params = list(inspect.signature(fn).parameters.values())[1:]
    ret = _return_annotation(fn)
    return {
        "parameters": [
            {
                "name": p.name,
                "type": _annotation(p.annotation),
                "required": p.default is inspect.Parameter.empty,
            }
            for p in params
            if p.kind not in (p.VAR_KEYWORD, p.VAR_POSITIONAL)
        ],
        "returns": _annotation(ret),
    }


class StoreOp(FuncOp):
    """A node that runs one operation of a store on its backend.

    Made by calling a function marked ``@<store>.reads`` / ``@<store>.writes`` in a graph,
    on a ``Store`` declared with ``resource=``; not made by hand.

    Inputs:
        The operation's parameters after the first (the handle).

    Outputs:
        The keys of the dict literals the operation returns, when every ``return`` is one;
        else value: what the operation returns.
    """

    type: OpType = "code"
    kind_default = "store"

    __slots__ = ["stores", "resource", "idempotent", "replace", "_named"]  # `verb`: FuncOp's

    def __init__(
        self,
        code_fn: Callable,
        stores: Tuple[Any, ...],
        verb: str,
        idempotent: bool = False,
        replace: bool = False,
        **kwargs: Any,
    ):
        if verb not in VERBS:
            raise ValueError(f"a store operation's verb is 'read' or 'write', got {verb!r}")
        name = getattr(code_fn, "__name__", "operation")
        store, names = stores[0], " and ".join(repr(s.name) for s in stores)
        if verb == "write":
            if kwargs.get("cache"):
                raise ValueError(
                    f"store operation {name}() writes {names}: a write is never memoised; "
                    f"cache= is for a read"
                )
            if not idempotent:
                if kwargs.get("retry") not in (None, False):
                    raise ValueError(
                        f"store operation {name}() writes {names} and is not idempotent: it is "
                        f"never retried. Declare it @{store.name}.writes(idempotent=True) if the same "
                        f"call twice is one change"
                    )
                kwargs["retry"] = False
        if replace and verb != "write":
            raise ValueError(f"store operation {name}(): replace= is for a write")
        self.stores = tuple(stores)
        self.verb = verb
        self.resource = store.resource
        self.replace = bool(replace)
        self.idempotent = bool(idempotent)
        if not inspect.iscoroutinefunction(code_fn):
            kwargs.setdefault("bound", "cpu")  # a worker thread: a plain def never holds the loop
        kwargs.setdefault("name_hint", name)
        super().__init__(code_fn=code_fn, **kwargs)
        self._set_core(self._core_of(code_fn))

    def _parse_function(
        self, code_fn: Optional[Callable], return_keys: Optional[List[str]]
    ) -> tuple:
        """The function's parameters after the handle are the inputs; its outputs are the keys
        of the dict literals it returns, when its every return is one, else ``value``."""
        shape = _shape_of(code_fn)
        if not shape.inputs:
            raise TypeError(
                f"store operation {code_fn.__name__}() takes the backend's handle as its first "
                f"parameter: def {code_fn.__name__}(db, ...)"
            )
        inputs = {
            name: Param(type=ann, required=required, default=default)
            for name, ann, required, default in shape.inputs[1:]
        }
        # read where the code is, before `__init__` sets the rest: the core needs it
        self._named = bool(shape.static_outputs)
        if self._named:
            # with their `# (type) description` comments, as a transform's
            outputs = {
                key: copy.copy(shape.outputs[key]) if key in shape.outputs else Param()
                for key in sorted(shape.static_outputs)
            }
            return inputs, outputs, shape.static_outputs
        ret = _return_annotation(code_fn)
        outputs = {SCALAR_OUTPUT: Param(type=None if ret is inspect.Signature.empty else ret)}
        return inputs, outputs, frozenset({SCALAR_OUTPUT})

    def _core_of(self, fn: Callable) -> Callable:
        """The op's core: open the handle, run the operation on it, give its dict (named
        outputs) or ``value``. An
        operation the function calls on the same resource runs on that handle. Nothing is
        looked up before the node runs: a project whose runs never open the store needs no
        location for it (``${PG_DSN}``)."""
        from operonx.stores import _aempty, _ahandle, _empty, _handle

        write, name, resource = self.verb == "write", fn.__name__, self.resource
        emptied = (
            tuple(dict.fromkeys(t for s in self.stores for t in s.tables)) if self.replace else ()
        )

        if inspect.iscoroutinefunction(fn):
            if self._named:

                @wraps(fn)
                async def named_async(**inputs: Any) -> Dict[str, Any]:
                    async with _ahandle(resource, write, name) as db:
                        if emptied:
                            await _aempty(resource, db, emptied, name)
                        return await fn(db, **inputs) or {}

                return named_async

            @wraps(fn)
            async def run_async(**inputs: Any) -> Dict[str, Any]:
                async with _ahandle(resource, write, name) as db:
                    if emptied:
                        await _aempty(resource, db, emptied, name)
                    return {SCALAR_OUTPUT: await fn(db, **inputs)}

            return run_async

        if self._named:

            @wraps(fn)
            def named(**inputs: Any) -> Dict[str, Any]:
                with _handle(resource, write, name) as db:
                    if emptied:
                        _empty(resource, db, emptied, name)
                    return fn(db, **inputs) or {}

            return named

        @wraps(fn)
        def run(**inputs: Any) -> Dict[str, Any]:
            with _handle(resource, write, name) as db:
                if emptied:
                    _empty(resource, db, emptied, name)
                return {SCALAR_OUTPUT: fn(db, **inputs)}

        return run

    @property
    def operation(self) -> Dict[str, Any]:
        """What the IR says of the operation: its stores, name, verb, tables (the stores'
        together), parameters, return."""
        return {
            "stores": [s.name for s in self.stores],
            "name": self.code_fn.__name__,
            "verb": self.verb,
            "tables": list(dict.fromkeys(t for s in self.stores for t in s.tables)),
            "idempotent": self.idempotent,
            **({"replace": True} if self.replace else {}),
            **operation_signature(self.code_fn),
        }

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        return {
            **super().specific_metadata,
            "stores": [s.name for s in self.stores],
            "verb": self.verb,
        }
