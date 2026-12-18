"""The typed failure on the error edge: ``failed`` (operonx 2, step 2).

``docs/V2_BLOCK_CONTRACTS.md`` §1.3 and ``docs/V2_SYSTEM_PLAN.md`` §8.2: an
op's exception is typed where ``BaseOp.run`` catches it, into one of nine
types; a handler wired with ``op.on_error(handler)`` may take it as
``failed``; ``"$errors"`` and the trace node gain the type. With no handler
the run behaves as in 1.57.
"""

import asyncio

import pytest

from operonx import END, FAILURE_TYPES, START, ExecOp, OpFailed, Retry, graph, op
from operonx.core.exceptions import (
    EmbeddingError,
    LLMRefusalError,
    ParserError,
    ValidatorError,
)
from operonx.core.policy import TRANSIENT, _Transient, failed_of, failure_type
from operonx.core.workflow_trace import STATUS_ERROR

# ── the map ─────────────────────────────────────────────────────────────


class _Status(Exception):
    """An error carrying an HTTP status, as httpx and openai errors do."""

    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status_code = status


class _Code:
    def __init__(self, name: str) -> None:
        self.name = name


class _Rpc(Exception):
    """A gRPC error: ``code()`` answers the status, as ``grpc.aio.AioRpcError``."""

    def __init__(self, name: str) -> None:
        super().__init__(f"rpc {name}")
        self._name = name

    def code(self) -> _Code:
        return _Code(self._name)


def _caused(outer: BaseException, cause: BaseException) -> BaseException:
    try:
        try:
            raise cause
        except BaseException as e:
            raise outer from e
    except BaseException as wrapped:
        return wrapped


@pytest.mark.parametrize(
    "error, expected",
    [
        (TimeoutError("slow"), "timeout"),
        (asyncio.TimeoutError(), "timeout"),
        (_Rpc("DEADLINE_EXCEEDED"), "timeout"),
        (ConnectionError("down"), "transport"),
        (_Status(502), "transport"),
        (_Rpc("UNAVAILABLE"), "transport"),
        (_Rpc("INTERNAL"), "transport"),
        (_Status(429), "limit"),
        (_Rpc("RESOURCE_EXHAUSTED"), "limit"),
        (_Status(401), "denied"),
        (_Status(403), "denied"),
        (_Rpc("UNAUTHENTICATED"), "denied"),
        (_Rpc("PERMISSION_DENIED"), "denied"),
        (_Status(404), "not_found"),
        (_Rpc("NOT_FOUND"), "not_found"),
        (_Status(409), "conflict"),
        (_Rpc("ALREADY_EXISTS"), "conflict"),
        (_Rpc("ABORTED"), "conflict"),
        (_Status(400), "refused"),
        (_Status(422), "refused"),
        (_Rpc("INVALID_ARGUMENT"), "refused"),
        (_Rpc("FAILED_PRECONDITION"), "refused"),
        (LLMRefusalError("no"), "refused"),
        (ParserError("bad json", input_text="x", format_type="json"), "invalid"),
        (ValidatorError("not allowed", field="f", value=1, allowed=[2]), "invalid"),
        (ValueError("mine"), "internal"),
        (KeyError("k"), "internal"),
    ],
)
def test_each_row_of_the_map(error, expected):
    assert expected in FAILURE_TYPES
    assert failure_type(error) == expected


def test_a_timeout_that_is_also_a_transport_error_is_a_timeout():
    httpx = pytest.importorskip("httpx")
    assert issubclass(httpx.ReadTimeout, httpx.TransportError)
    assert failure_type(httpx.ReadTimeout("read")) == "timeout"
    assert failure_type(httpx.ConnectError("refused")) == "transport"


def test_a_connect_timeout_is_transport_a_pool_timeout_stays_timeout():
    httpx = pytest.importorskip("httpx")
    assert failure_type(httpx.ConnectTimeout("connect")) == "transport"
    assert failure_type(httpx.ReadTimeout("read")) == "timeout"
    assert failure_type(httpx.WriteTimeout("write")) == "timeout"
    assert failure_type(httpx.PoolTimeout("pool")) == "timeout"
    wrapped = RuntimeError("wrapped")
    wrapped.__cause__ = httpx.ConnectTimeout("connect")
    assert failure_type(wrapped) == "transport"


def test_openai_timeout_and_connection_errors():
    openai = pytest.importorskip("openai")
    httpx = pytest.importorskip("httpx")
    request = httpx.Request("POST", "https://example.invalid/v1")
    assert failure_type(openai.APITimeoutError(request=request)) == "timeout"
    assert failure_type(openai.APIConnectionError(request=request)) == "transport"
    late = openai.APITimeoutError(request=request)
    late.__cause__ = httpx.ConnectTimeout("connect")
    assert failure_type(late) == "transport"


def test_a_wrapper_is_read_through_its_cause_chain():
    wrapped = _caused(
        EmbeddingError(message="backend failed", resource="bge", text_count=1),
        _Status(429),
    )
    assert failure_type(wrapped) == "limit"
    # two levels down
    twice = _caused(RuntimeError("outer"), _caused(ValueError("middle"), TimeoutError()))
    assert failure_type(twice) == "timeout"
    # a cause with no row either: internal
    assert failure_type(_caused(RuntimeError("a"), ValueError("b"))) == "internal"


def test_a_type_added_to_transient_is_transport():
    class Throttled(Exception):
        pass

    transient = _Transient()
    transient.also(Throttled)
    original = TRANSIENT._types
    TRANSIENT._types = transient._types
    try:
        assert failure_type(Throttled()) == "transport"
    finally:
        TRANSIENT._types = original
    assert failure_type(Throttled()) == "internal"


def test_the_value_and_its_message():
    failed = failed_of(_Status(429), attempts=2, block="ask", kind="llm")
    assert failed == {
        "type": "limit",
        "message": "HTTP 429",
        "attempts": 2,
        "block": "ask",
        "kind": "llm",
    }
    # internal names the class; an empty message is the class alone
    assert failed_of(ValueError("bad"), attempts=1, block="b", kind=None)["message"] == (
        "ValueError: bad"
    )
    assert failed_of(TimeoutError(), attempts=1, block="b", kind=None)["message"] == (
        "TimeoutError"
    )


def test_an_error_that_cannot_be_read_is_internal():
    class Odd(Exception):
        @property
        def status_code(self):
            raise RuntimeError("no status here")

    assert failure_type(Odd()) == "internal"


# ── the handler ─────────────────────────────────────────────────────────

SEEN = []


@op(retry=Retry(max_attempts=3, initial=0.01, jitter=False))
async def lookup(order: int) -> dict:
    if order < 0:
        raise ConnectionError("crm down")
    if order == 0:
        raise ValueError("order 0 does not exist")
    return {"status": f"order {order} shipped"}


@op
def apologise(failed: dict) -> dict:
    SEEN.append(failed)
    return {"status": f"sorry ({failed['type']})"}


@graph
def answer(order):
    look = lookup(order=order)
    sorry = apologise()
    START >> look >> END
    look.on_error(sorry)
    sorry >> END


async def test_the_handler_gets_failed():
    SEEN.clear()
    engine = ExecOp(answer, params={"order": None})
    out = await engine.run({"order": -1})
    assert out["status"] == "sorry (transport)"
    assert SEEN == [
        {
            "type": "transport",
            "message": "crm down",
            "attempts": 3,  # the op's own retry=, after the last attempt
            "block": "look",
            "kind": "transform",
        }
    ]


async def test_a_handled_failure_is_still_recorded_as_handled():
    SEEN.clear()
    engine = ExecOp(answer, params={"order": None})
    out = await engine.run({"order": 0})
    assert out["status"] == "sorry (internal)"
    assert SEEN[0]["message"] == "ValueError: order 0 does not exist"
    assert SEEN[0]["attempts"] == 1  # a ValueError is not retried
    entry = out["$errors"][f"{engine.name}.look"]
    assert entry["handled"] is True
    assert entry["failed"] == "internal"
    assert entry["type"] == "ValueError"


async def test_a_handled_failure_does_not_fail_a_raise_run():
    out = await ExecOp(answer, params={"order": None}, errors="raise").run({"order": -1})
    assert out["status"] == "sorry (transport)"


@op
def old_handler(error: str, op: str, inputs: dict) -> dict:
    return {"status": f"{error} in {op} with {inputs}"}


@graph
def answer_1_57(order):
    look = lookup(order=order)
    sorry = old_handler()
    START >> look >> END
    look.on_error(sorry)
    sorry >> END


async def test_a_1_57_handler_without_failed_still_works():
    engine = ExecOp(answer_1_57, params={"order": None})
    out = await engine.run({"order": -1})
    assert out["status"] == (
        f"ConnectionError: crm down in {engine.name}.look with {{'order': -1}}"
    )


@op
def both(error: str, failed: dict) -> dict:
    return {"status": f"{error} / {failed['type']}"}


@graph
def answer_both(order):
    look = lookup(order=order)
    h = both()
    START >> look >> END
    look.on_error(h)
    h >> END


async def test_a_handler_may_take_error_and_failed():
    out = await ExecOp(answer_both, params={"order": None}).run({"order": -1})
    assert out["status"] == "ConnectionError: crm down / transport"


# ── no handler: as in 1.57 ──────────────────────────────────────────────


@op
async def fetch(order: int) -> dict:
    if order < 0:
        raise TimeoutError("crm too slow")
    return {"row": order}


@op
def after(row: int) -> dict:
    return {"done": row}


@graph
def plain(order):
    f = fetch(order=order)
    a = after(row=f["row"])
    START >> f >> a >> END


async def test_errors_record_without_a_handler_is_unchanged():
    engine = ExecOp(plain, params={"order": None})
    handle = engine.start(inputs={"order": -1})
    out = await handle.result()
    assert "done" not in out or out["done"] is None  # what depends on it did not run
    entry = out["$errors"][f"{engine.name}.f"]
    assert entry["type"] == "TimeoutError"
    assert entry["count"] == 1 and "handled" not in entry
    assert entry["failed"] == "timeout"  # the one key added
    node = next(n for n in handle.trace.nodes if n.status == STATUS_ERROR)
    assert node.failed == "timeout"
    ok = [n for n in handle.trace.nodes if n.status != STATUS_ERROR]
    assert all(n.failed is None for n in ok)


async def test_errors_raise_without_a_handler_is_unchanged():
    engine = ExecOp(plain, params={"order": None}, errors="raise")
    with pytest.raises(OpFailed) as caught:
        await engine.run({"order": -1})
    assert caught.value.op == f"{engine.name}.f"
    assert "TimeoutError: crm too slow" in caught.value.error
    assert isinstance(caught.value.__cause__, TimeoutError)


async def test_success_is_untouched():
    engine = ExecOp(plain, params={"order": None})
    handle = engine.start(inputs={"order": 4})
    out = await handle.result()
    assert out["done"] == 4 and "$errors" not in out
    assert all(n.failed is None for n in handle.trace.nodes)
