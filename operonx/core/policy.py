"""Failure policies: what an op does when it fails, and what the run does.

Declared, never coded into an op body::

    from operonx import ExecOp, Retry, Timeout, op

    @op(retry=Retry(max_attempts=4), timeout=Timeout(run=30))
    async def call_crm(order_id: str) -> dict: ...

    ExecOp(g, errors="raise", max_concurrency=32)

* :class:`Retry` — attempts, backoff and which errors are worth another try.
* :class:`Timeout` — a deadline per attempt (``run``) and, for a generator,
  between yields (``idle``).
* :data:`TRANSIENT` — the default ``Retry(on=...)``: timeouts, connection
  errors, HTTP 429 and 5xx.
* :class:`OpFailed` — what ``ExecOp(g, errors="raise")`` raises.

Failures the op does not retry are recorded as they always were (``"$errors"``,
the op's ``error`` cell, a failed trace node) unless the run asked to fail fast.
See ``docs/RUNTIME_R1_PLAN.md`` for the design.
"""

from __future__ import annotations

import asyncio
import random
import re
import sys
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable, NamedTuple, Optional, Tuple, Type, TypedDict, Union

__all__ = [
    "FAILURE_TYPES",
    "TRANSIENT",
    "Failed",
    "OpFailed",
    "Retry",
    "Timeout",
    "failure_type",
    "mark_retried",
    "resource_retry",
    "retry_call",
]

#: Set on an error an inner layer has already retried to exhaustion.
_RETRIED_ATTR = "__operonx_retried__"


def mark_retried(error: BaseException) -> BaseException:
    """Note that *error* already went through a retry loop, and return it.

    A layer that retries a call itself — ``LLMOp``'s transport retry, driven
    by the resource's ``max_retries`` — marks the error it finally gives up
    on, so an op's ``retry=Retry(...)`` around it does not retry it again.
    Retrying at both layers multiplies the calls (3 transport retries under
    4 op attempts is 16 requests) for an error that was already given every
    chance::

        except openai.APIConnectionError as e:
            if attempt == max_retries:
                raise mark_retried(e)
    """
    try:
        setattr(error, _RETRIED_ATTR, True)
    except AttributeError:
        # An exception type with __slots__ cannot carry the mark; it stays
        # retriable rather than becoming unraisable here.
        pass
    return error


def _http_status(error: BaseException) -> Optional[int]:
    """The HTTP status an error carries, by the attribute names clients use."""
    for attr in ("status_code", "status"):  # openai/httpx-style, aiohttp
        value = getattr(error, attr, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    value = getattr(getattr(error, "response", None), "status_code", None)  # httpx.HTTPStatusError
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


#: gRPC codes worth another attempt. Each says "this request did not get an
#: answer", never "the server refused this request": retrying an
#: INVALID_ARGUMENT or a NOT_FOUND only burns the deadline again.
_GRPC_CODES = frozenset(
    {"DEADLINE_EXCEEDED", "UNAVAILABLE", "RESOURCE_EXHAUSTED", "ABORTED", "INTERNAL"}
)

_GRPC_RE = re.compile(r"StatusCode\.([A-Z_]+)")


def _grpc_code(error: BaseException) -> Optional[str]:
    """The gRPC status name *error* carries, if any.

    ``grpc.aio.AioRpcError.code()`` first; ``tritonclient`` wraps the error
    in an ``InferenceServerException`` whose text embeds the code
    (``[StatusCode.DEADLINE_EXCEEDED] Deadline Exceeded``), so the text is
    the last resort, not a contract.
    """
    getter = getattr(error, "code", None)
    if callable(getter):
        try:
            name = getattr(getter(), "name", None)
            if isinstance(name, str):
                return name
        except Exception:  # noqa: BLE001 — fall through to the text
            pass
    match = _GRPC_RE.search(str(error))
    return match.group(1) if match else None


def _chain(error: Optional[BaseException]):
    """*error*, then the error it was raised from, and so on down its ``__cause__``
    chain (each once). The one walk every reading of an error takes:
    :data:`TRANSIENT`, :func:`failure_type`, the retried mark and ``Retry-After``.
    A wrapper (``EmbeddingError``, ``RerankError``) raised ``from`` a 503 is read
    as the 503."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = error.__cause__


def _first(error: BaseException, row: Callable[[BaseException], Any]) -> Any:
    """The first answer *row* gives along *error*'s chain (:func:`_chain`), or None.
    A row that raises on a strange error is no answer."""
    for link in _chain(error):
        try:
            found = row(link)
        except Exception:  # noqa: BLE001 — a strange error is still a failure
            found = None
        if found is not None:
            return found
    return None


class _Transient:
    """Is this error worth another attempt? The one answer every retry asks.

    Yes for a timeout, a connection failure, an HTTP 429 or 5xx, a gRPC
    status that means "no answer" (``UNAVAILABLE``, ``DEADLINE_EXCEEDED``…),
    and whatever the project added with :meth:`also` (``[retry] transient``
    in ``operonx.toml``). No for everything else: a ``ValueError`` or a 400
    fails the same way every time, and retrying it only spends the quota.

    ``httpx`` and ``openai`` transport errors count as connection failures
    when those packages are already imported; this module never imports
    them. An error none of these decide is read again through its
    ``__cause__`` chain, as :func:`failure_type` reads it (:func:`_chain`).
    Asked on the failure path only.
    """

    __slots__ = ("_types", "_names")

    def __init__(self) -> None:
        self._types: Tuple[type, ...] = ()
        self._names: Tuple[str, ...] = ()  # "module:Name", imported when first needed

    def also(self, *errors: Union[Type[BaseException], str]) -> None:
        """Count these errors as transient too, for every retry of this process.

        An exception class, or ``"module:Name"``, imported the first time it
        is needed (``[retry] transient = ["crm.errors:Throttled"]``)::

            TRANSIENT.also(crm.errors.Throttled)
        """
        for error in errors:
            if isinstance(error, str):
                if ":" not in error:
                    raise ValueError(f"TRANSIENT.also({error!r}): write it as 'module:Name'")
                if error not in self._names:
                    self._names += (error,)
            elif _is_exception_type(error):
                if error not in self._types:
                    self._types += (error,)
            else:
                raise TypeError(
                    f"TRANSIENT.also takes exception classes or 'module:Name', not {error!r}"
                )

    def check(self) -> None:
        """Import every ``"module:Name"`` added; a name that is not an
        exception class fails here, at start, rather than on a failure."""
        names, self._names = self._names, ()
        import importlib

        for i, name in enumerate(names):
            module, _, attr = name.partition(":")
            try:
                found = getattr(importlib.import_module(module), attr)
            except (ImportError, AttributeError) as e:
                self._names = names[i + 1 :]  # reported once; the rest for the next look
                raise ValueError(f"[retry] transient {name!r}: {e}") from None
            if not _is_exception_type(found):
                self._names = names[i + 1 :]
                raise ValueError(f"[retry] transient {name!r} is not an exception class")
            if found not in self._types:
                self._types += (found,)

    def added(self, error: BaseException) -> bool:
        """Is *error* one of the types the project added with :meth:`also`?"""
        if self._names:
            try:
                self.check()
            except ValueError as e:
                from operonx.core.loggings import LOGGER

                LOGGER.error("%s; it is not counted as transient", e)
        return bool(self._types) and isinstance(error, self._types)

    def __call__(self, error: BaseException) -> bool:
        return bool(_first(error, self._row))

    def _row(self, error: BaseException) -> Optional[bool]:
        """The answer for *error* itself; None when nothing here decides it."""
        if isinstance(error, (TimeoutError, asyncio.TimeoutError, ConnectionError)):
            return True
        if self.added(error):
            return True
        status = _http_status(error)
        if status is not None:
            return status == 429 or 500 <= status <= 599
        httpx = sys.modules.get("httpx")
        if httpx is not None and isinstance(error, httpx.TransportError):
            return True
        openai = sys.modules.get("openai")
        if openai is not None and isinstance(error, openai.APIConnectionError):
            return True
        code = _grpc_code(error)
        return code in _GRPC_CODES if code else None

    def __repr__(self) -> str:
        return "TRANSIENT"


#: The default ``Retry(on=...)``, and what every transport retry asks: timeouts,
#: connection errors, HTTP 429 and 5xx, gRPC "no answer", the project's own.
TRANSIENT: Callable[[BaseException], bool] = _Transient()

RetryOn = Union[
    Type[BaseException], Tuple[Type[BaseException], ...], Callable[[BaseException], bool]
]

#: The nine types of failure (``docs/V2_BLOCK_CONTRACTS.md`` §1.3), the same
#: for every kind of block. ``failed["type"]`` is one of them.
FAILURE_TYPES = (
    "timeout",
    "transport",
    "refused",
    "denied",
    "limit",
    "not_found",
    "conflict",
    "invalid",
    "internal",
)

# gRPC status -> failure type. DEADLINE_EXCEEDED is a timeout, tried first.
_GRPC_TYPES = {
    "DEADLINE_EXCEEDED": "timeout",
    "UNAVAILABLE": "transport",
    "INTERNAL": "transport",
    "RESOURCE_EXHAUSTED": "limit",
    "UNAUTHENTICATED": "denied",
    "PERMISSION_DENIED": "denied",
    "NOT_FOUND": "not_found",
    "ALREADY_EXISTS": "conflict",
    "ABORTED": "conflict",
    "INVALID_ARGUMENT": "refused",
    "FAILED_PRECONDITION": "refused",
}

# HTTP status -> failure type; any other 4xx is "refused", any 5xx "transport".
_HTTP_TYPES = {
    429: "limit",
    401: "denied",
    403: "denied",
    404: "not_found",
    409: "conflict",
}


def _row(error: BaseException) -> Optional[str]:
    """The type of *error* itself, by the rows of the map tried from the top;
    None when no row matches. The same reading :data:`TRANSIENT` does."""
    if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
        return "timeout"
    httpx = sys.modules.get("httpx")
    openai = sys.modules.get("openai")
    # A timeout that is also a transport error is a timeout, except one while
    # connecting: the request never reached the other side, as with a refusal.
    if httpx is not None and isinstance(error, httpx.ConnectTimeout):
        return "transport"
    if httpx is not None and isinstance(error, httpx.TimeoutException):
        return "timeout"
    if openai is not None and isinstance(error, openai.APITimeoutError):
        # the openai client wraps the httpx timeout; the cause says where it passed
        if httpx is not None and isinstance(error.__cause__, httpx.ConnectTimeout):
            return "transport"
        return "timeout"
    status = _http_status(error)
    code = None if status is not None else _grpc_code(error)
    if code == "DEADLINE_EXCEEDED":
        return "timeout"
    if (
        isinstance(error, ConnectionError)
        or (status is not None and 500 <= status <= 599)
        or (httpx is not None and isinstance(error, httpx.TransportError))
        or (openai is not None and isinstance(error, openai.APIConnectionError))
        or TRANSIENT.added(error)
    ):
        return "transport"
    if status is not None:
        if 400 <= status <= 499:
            return _HTTP_TYPES.get(status, "refused")
    elif code is not None:
        found = _GRPC_TYPES.get(code)
        if found is not None:
            return found
    found = _sqlite_type(error) or _postgres_type(error) or _redis_type(error)
    if found is not None:
        return found
    from operonx.core.exceptions import LLMRefusalError, ParserError, ValidatorError

    if isinstance(error, LLMRefusalError):
        return "refused"
    if isinstance(error, (ParserError, ValidatorError)):
        return "invalid"
    registry = sys.modules.get("operonx.core.registry.errors")
    if registry is not None and isinstance(error, registry.ResourceConfigError):
        return "invalid"  # a resources.yaml value of the wrong type
    # httpx's own: a redirect loop, too many hops, or one the client refused
    if httpx is not None and isinstance(error, httpx.TooManyRedirects):
        return "invalid"
    # operonx-agents' model errors, read only when it is loaded: an answer that never
    # validated, and every model refusing (a model that failed is raised from its error)
    agents = sys.modules.get("operonx_agents.errors")
    if agents is not None:
        if isinstance(error, agents.OutputInvalid):
            return "invalid"
        if isinstance(error, agents.ModelRefused):
            return "refused"
    return None


def _sqlite_type(error: BaseException) -> Optional[str]:
    """The type of an error a ``store:`` resource's sqlite backend raises: a unique key or
    another constraint is a ``conflict``; a lock not given in time a ``timeout``; a write on
    a read's connection (``query_only``) or a read-only file ``denied``; a file that cannot
    be opened ``transport``. ``sqlite3`` is read only when already imported."""
    sqlite3 = sys.modules.get("sqlite3")
    if sqlite3 is None:
        return None
    if isinstance(error, sqlite3.IntegrityError):
        return "conflict"
    if isinstance(error, sqlite3.OperationalError):
        text = str(error).lower()
        if "locked" in text or "busy" in text:
            return "timeout"
        if "readonly" in text:
            return "denied"
        if "unable to open" in text:
            return "transport"
        if "no such table" in text:
            return "not_found"
    return None


#: A postgres error's SQLSTATE (or its class, the first two characters) -> failure type.
_PG_STATES = {
    "42P01": "not_found",  # undefined_table
    "40001": "conflict",  # serialization_failure: a concurrent write won
    "40P01": "conflict",  # deadlock_detected
    "23": "conflict",  # integrity: a unique key, a foreign key, a check
    "55P03": "timeout",  # lock_not_available: a lock wait past lock_timeout
    "57014": "timeout",  # query_canceled: past statement_timeout
    "42501": "denied",  # insufficient_privilege
    "25006": "denied",  # read_only_sql_transaction: a read that writes
    "28": "denied",  # invalid authorization
    "08": "transport",  # connection exception
}


def _postgres_type(error: BaseException) -> Optional[str]:
    """The type of an error a ``store:`` resource's postgres backend raises (psycopg 3),
    by its SQLSTATE: a missing table ``not_found``, a unique key or a lost race
    ``conflict``, a lock wait past the timeout ``timeout``, a privilege ``denied``; no
    connection (the pool gave none in time, the server did not answer) ``transport``.
    ``psycopg`` is read only when already imported."""
    psycopg = sys.modules.get("psycopg")
    if psycopg is None or not isinstance(error, psycopg.Error):
        return None
    pool = sys.modules.get("psycopg_pool")
    if pool is not None and isinstance(error, pool.PoolTimeout):
        return "transport"
    state = getattr(error, "sqlstate", None) or ""
    found = _PG_STATES.get(state) or _PG_STATES.get(state[:2])
    if found is not None:
        return found
    if isinstance(error, psycopg.OperationalError):
        return "transport"
    return None


def _redis_type(error: BaseException) -> Optional[str]:
    """The type of an error a ``store:`` resource's redis backend raises (redis-py): a
    refused login or a command the user may not run ``denied``; a command past its time
    ``timeout``; no connection, a cluster down or moving (a slot not served, a replica that
    took a write while failing over) ``transport``. A cluster's "cannot be connected" is
    read through its ``__cause__``. ``redis`` is read only when already imported."""
    redis = sys.modules.get("redis.exceptions")
    if redis is None:
        return None
    if isinstance(error, (redis.AuthenticationError, redis.AuthorizationError)):
        return "denied"
    if isinstance(error, redis.NoPermissionError):
        return "denied"
    if isinstance(error, redis.TimeoutError):
        return "timeout"
    if isinstance(
        error,
        (
            redis.ConnectionError,
            redis.ClusterDownError,
            redis.TryAgainError,
            redis.SlotNotCoveredError,
            redis.ReadOnlyError,
        ),
    ):
        return "transport"
    return None


def failure_type(error: BaseException) -> str:
    """Which of :data:`FAILURE_TYPES` *error* is.

    Asked on the failure path only, once an op has given up. The rows are
    the ones :data:`TRANSIENT` reads (the HTTP status, the gRPC status, the
    connection errors, ``TRANSIENT.also``), tried from the top. An error that
    matches none is looked up again through its ``__cause__`` chain: a
    wrapper (``EmbeddingError``, ``RerankError``) raised ``from`` a timeout
    is a timeout. Nothing matches: ``"internal"``.
    """
    return _first(error, _row) or "internal"


class Failed(TypedDict):
    """What an error edge's handler gets as ``failed`` (``block.on_error(handler)``).

    ``type`` is one of :data:`FAILURE_TYPES`; ``message`` the error's text
    (for ``internal``, ``"TypeName: text"``); ``attempts`` the attempts the
    op made under its own ``retry=`` (a resource's call retries inside one
    attempt are not counted); ``block`` the op's name in its graph, as its
    error record has it; ``kind`` the op's kind of block (``"llm"``).
    """

    type: str
    message: str
    attempts: int
    block: str
    kind: Optional[str]


#: The kinds whose backend is a file on disk: a ``blob``'s local folder, a job's record read
#: as a ``store`` (``runs:<job>``), a ``memory`` kept in its store's file, and a ``decide``
#: classifier's ONNX file. For them, and only them, a file error is typed.
_FILE_KINDS = ("blob", "store", "memory", "decide")


def _file_type(error: BaseException) -> Optional[str]:
    """The type of a file error a ``blob`` or ``store`` block's backend raises: a file that is
    not there is ``not_found``, one the process may not touch ``denied``, any other ``OSError``
    (a disk gone, a share that does not answer) ``transport``. Read only for those kinds, so
    a ``transform`` that opens a missing file stays ``internal``."""
    if isinstance(error, FileNotFoundError):
        return "not_found"
    if isinstance(error, PermissionError):
        return "denied"
    if isinstance(error, OSError):
        return "transport"
    return None


def failed_of(error: BaseException, *, attempts: int, block: str, kind: Optional[str]) -> Failed:
    """The :class:`Failed` value of *error*, which ended op *block*.

    Any exception a ``check`` raises is ``invalid``: a check judges data, and a
    rule that cannot be applied to it is the data's fault
    (``V2_BLOCK_CONTRACTS.md``, ``check``). A file error of a ``blob`` or ``store``
    block is typed by :func:`_file_type`, read from the error or the one it was raised from
    (the hub's, when a backend's file is missing as it is built)."""
    found = "invalid" if kind == "check" else failure_type(error)
    if found == "internal" and kind in _FILE_KINDS:
        found = _file_type(error) or _file_type(error.__cause__) or found
    text = str(error)
    name = type(error).__name__
    if found == "internal" or not text:
        message = f"{name}: {text}" if text else name
    else:
        message = text
    return Failed(type=found, message=message, attempts=attempts, block=block, kind=kind)


def _is_exception_type(value: Any) -> bool:
    return isinstance(value, type) and issubclass(value, BaseException)


def _retry_after(error: BaseException) -> Optional[float]:
    """Seconds a rate-limited server asked to wait, from the error's response
    (``retry-after-ms`` or ``retry-after`` in seconds), or None."""
    headers = _first(error, lambda e: getattr(getattr(e, "response", None), "headers", None))
    if headers is None:
        return None
    try:
        ms = headers.get("retry-after-ms")
        if ms is not None:
            return max(0.0, float(ms) / 1000)
        seconds = headers.get("retry-after")
        if seconds is not None:
            return max(0.0, float(seconds))
    except (TypeError, ValueError, AttributeError):  # an HTTP date, a stranger
        pass
    return None


@dataclass(frozen=True)
class Retry:
    """Run a failed op again, after a growing pause.

    ``@op(retry=Retry(...))`` or, for one use of the op, ``my_op(x=..., retry=Retry(...))``.

    Args:
        max_attempts: attempts in all, the first included (``1`` = no retry).
        initial: seconds to wait after the first failed attempt.
        backoff: each later wait is this many times the one before.
        max_interval: no wait is longer than this.
        min_interval: no wait is shorter than this, jitter and ``Retry-After``
            included.
        jitter: wait a random time between half the computed wait and all
            of it, so many runs failing together do not retry together.

    A rate limit that says when to come back (a ``Retry-After`` header on
    the error's response) is waited out as asked, up to ``max_interval``.
        on: which errors to retry: an exception class, a tuple of them, or a
            predicate ``error -> bool``. Defaults to :data:`TRANSIENT`.

    Never retried, whatever ``on`` says:

    * a generator that has already yielded — its items have been handed on,
      and a second attempt would hand them on again; the error is recorded;
    * an error an inner layer already retried (see :func:`mark_retried`);
    * cancellation, and other ``BaseException``\\ s.
    """

    max_attempts: int = 3
    initial: float = 0.5
    backoff: float = 2.0
    max_interval: float = 30.0
    jitter: bool = True
    on: RetryOn = TRANSIENT
    min_interval: float = 0.0

    def __post_init__(self) -> None:
        if isinstance(self.max_attempts, bool) or not isinstance(self.max_attempts, int):
            raise TypeError(f"Retry(max_attempts=...) takes an int, got {self.max_attempts!r}")
        if self.max_attempts < 1:
            raise ValueError(
                f"Retry(max_attempts={self.max_attempts}): it counts the first attempt too, "
                f"so it is at least 1"
            )
        for name in ("initial", "backoff", "max_interval", "min_interval"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                raise ValueError(f"Retry({name}=...) takes a number >= 0, got {value!r}")
        if self.min_interval > self.max_interval:
            raise ValueError(
                f"Retry(min_interval={self.min_interval}) is longer than "
                f"max_interval={self.max_interval}"
            )
        if self.backoff < 1:
            raise ValueError(
                f"Retry(backoff={self.backoff}): waits must not shrink; use 1 for a fixed wait"
            )
        on = self.on
        valid = (
            _is_exception_type(on)
            or (isinstance(on, tuple) and on and all(_is_exception_type(t) for t in on))
            or (callable(on) and not isinstance(on, type))
        )
        if not valid:
            raise TypeError(
                f"Retry(on=...) takes an exception class, a tuple of them, or a function "
                f"error -> bool; got {on!r}"
            )

    def retries(self, error: BaseException) -> bool:
        """Is *error* one this policy retries (attempts left aside)?"""
        if _first(error, lambda e: getattr(e, _RETRIED_ATTR, None) or None):
            return False  # an inner layer (or one it wraps) already retried it
        on = self.on
        if isinstance(on, (type, tuple)):
            return isinstance(error, on)
        return bool(on(error))

    def delay(self, attempt: int, error: Optional[BaseException] = None) -> float:
        """Seconds to wait after failed attempt number *attempt* (1-based).

        *error*'s ``Retry-After`` (a rate limit saying when to come back),
        when it has one, else the backoff.
        """
        after = _retry_after(error) if error is not None else None
        if after is not None:
            return max(self.min_interval, min(self.max_interval, after))
        wait = min(self.max_interval, self.initial * self.backoff ** (attempt - 1))
        if self.jitter:
            wait = random.uniform(wait / 2, wait)
        return max(self.min_interval, wait)


@dataclass(frozen=True)
class Timeout:
    """A deadline for one attempt of an op.

    Args:
        run: seconds an attempt may take, start to end. For a generator the
            clock keeps running while the consumer holds an item, but it can
            only stop the generator while the generator is working.
        idle: generators only: seconds the generator may take to produce
            its next item.

    An attempt past its deadline is cancelled and fails with
    ``TimeoutError``, recorded like any failure: the op's outputs are
    missing and the ops after it do not run. ``TimeoutError`` is
    :data:`TRANSIENT`, so a ``retry=`` tries again.

    An op that runs on a worker thread (``bound="cpu"``) is abandoned at the
    deadline: the run moves on, the thread finishes in the background.
    A plain ``def`` op runs on the event loop itself, where nothing can stop
    it, so it takes a timeout only with ``bound="cpu"``.
    """

    run: Optional[float] = None
    idle: Optional[float] = None

    def __post_init__(self) -> None:
        if self.run is None and self.idle is None:
            raise ValueError("Timeout() needs run=, idle=, or both")
        for name in ("run", "idle"):
            value = getattr(self, name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ValueError(f"Timeout({name}=...) takes seconds > 0, got {value!r}")


#: What a resource's ``retry:`` table takes (``resources.yaml``).
RESOURCE_RETRY_KEYS = (
    "max_attempts",
    "initial",
    "backoff",
    "max_interval",
    "min_interval",
    "jitter",
)

#: The old per-resource keys, still read: ``max_retries`` counts the extra
#: attempts (``max_retries: 2`` is ``max_attempts: 3``).
LEGACY_RETRY_KEYS = ("max_retries", "retry_base_delay", "retry_max_delay", "retry_min_delay")


def resource_retry(
    cfg: Any,
    *,
    attempts: int,
    initial: float,
    max_interval: float,
    min_interval: float = 0.0,
) -> Retry:
    """The call retry a resource config asks for, as a ``Retry``.

    Its ``retry:`` table when it has one (``retry: {max_attempts: 3,
    initial: 1}``), else the old keys (``max_retries``, ``retry_base_delay``,
    ``retry_max_delay``, ``retry_min_delay``), else the given defaults, which
    are the resource kind's: an LLM's is one attempt (no retry), Triton's
    three. Only ``TRANSIENT`` errors are retried.
    """
    table = getattr(cfg, "retry", None)
    if isinstance(table, Retry):
        return table
    # A typed config checked its `retry:` as it loaded (`check_resource_retry`);
    # anything else here (a stand-in config, a mock) is not a table, and is
    # read like a config without one.
    if isinstance(table, dict):
        unknown = sorted(set(table) - set(RESOURCE_RETRY_KEYS))
        if unknown:
            raise ValueError(
                f"retry: takes {', '.join(RESOURCE_RETRY_KEYS)}; not {', '.join(unknown)}"
            )
        base = {
            "max_attempts": attempts,
            "initial": initial,
            "max_interval": max_interval,
            "min_interval": min_interval,
        }
        return Retry(**{**base, **{k: _retry_value(k, v) for k, v in table.items()}})

    def number(name: str, default: float) -> float:
        value = getattr(cfg, name, None)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return default
        return value

    return Retry(
        max_attempts=int(number("max_retries", attempts - 1)) + 1,
        initial=number("retry_base_delay", initial),
        max_interval=number("retry_max_delay", max_interval),
        min_interval=number("retry_min_delay", min_interval),
    )


_TRUE, _FALSE = ("true", "yes", "on", "1"), ("false", "no", "off", "0")


def _retry_value(key: str, value: Any) -> Any:
    """A ``retry:`` value as its ``Retry`` field's type. A string is what a ``${VAR}``
    leaves (``max_attempts: ${QC_MAX_ATTEMPTS}``), read as the field's number or bool;
    one that is not fails naming the field. Anything else is checked by ``Retry``."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    try:
        if key == "max_attempts":
            return int(text)
        if key == "jitter":
            if text.lower() in _TRUE + _FALSE:
                return text.lower() in _TRUE
            raise ValueError(text)
        return float(text)
    except ValueError:
        kind = {"max_attempts": "a whole number", "jitter": "true or false"}.get(key, "a number")
        raise ValueError(f"retry: {key} takes {kind}; got {value!r}") from None


def check_resource_retry(cfg: Any, *, attempts: int, initial: float, max_interval: float) -> None:
    """Refuse, as a resource loads, a ``retry:`` table that will not build, or
    one set beside the old keys (two answers, one of them silently ignored)."""
    if getattr(cfg, "retry", None) is None:
        return
    both = sorted(set(LEGACY_RETRY_KEYS) & set(getattr(cfg, "model_fields_set", ()) or ()))
    if both:
        raise ValueError(f"set retry: or {', '.join(both)}, not both: retry: replaces them")
    resource_retry(cfg, attempts=attempts, initial=initial, max_interval=max_interval)


async def retry_call(
    fn: Callable[[], Any],
    retry: Retry,
    *,
    again: Optional[Callable[[Any], bool]] = None,
    label: str = "",
) -> Any:
    """``await fn()``, called again on a failure ``retry`` retries.

    The call retry of a resource: one request sent again, where an op's
    ``retry=`` runs the whole op again. An op that makes many calls (an
    agent: model, tools, model) needs this one, or a 429 in its fifth turn
    would run its first four again.

    * Retried: an error ``retry.retries`` says is worth it (``TRANSIENT`` by
      default), and a result ``again(result)`` rejects (an empty answer).
      The last such result is returned, not raised.
    * The wait is ``retry.delay`` (a ``Retry-After`` honoured). Inside an op
      it gives the run's concurrency slot back, as an op's retry does.
    * An error it gives up on after retrying is marked (:func:`mark_retried`)
      so an op's ``retry=`` around the call does not retry it again.
    """
    attempt = 1
    while True:
        try:
            result = await fn()
        except Exception as error:
            if not retry.retries(error):
                raise
            if attempt >= retry.max_attempts:
                if retry.max_attempts > 1:
                    mark_retried(error)
                raise
            delay = retry.delay(attempt, error)
            status = _http_status(error)
            why = f"{type(error).__name__}{f' {status}' if status else ''}"
        else:
            if again is None or attempt >= retry.max_attempts or not again(result):
                return result
            delay = retry.delay(attempt)
            why = "an empty answer"
        from operonx.core.loggings import LOGGER
        from operonx.core.runtime import _current_frame

        LOGGER.warning(
            "[%s] %s. Attempt %d/%d. Retrying in %.2fs",
            label or "call",
            why,
            attempt,
            retry.max_attempts,
            delay,
        )
        frame = _current_frame.get(None)
        if frame is not None:
            # On the trace node of the op (or child step) that sent it.
            note = {"call": label or "call", "attempt": attempt, "error": why, "waited": delay}
            if frame.retries is None:
                frame.retries = [note]
            else:
                frame.retries.append(note)
        await _call_backoff(delay, frame)
        attempt += 1


async def _call_backoff(delay: float, frame: Any) -> None:
    """A call retry's wait: inside an op, its slot given back (``backoff``)."""
    op = getattr(frame, "op", None)
    if op is None:
        await asyncio.sleep(delay)
    else:
        await backoff(delay, op.name, frame.ctx)


class OpPolicy(NamedTuple):
    """An op's ``retry=`` and ``timeout=``, as one value (``None`` when neither is set)."""

    retry: Optional[Retry]
    timeout: Optional[Timeout]


def op_policy(retry: Any, timeout: Any) -> Optional[OpPolicy]:
    """Check ``retry=`` / ``timeout=`` as given to an op, and pair them."""
    if retry is not None and retry is not False and not isinstance(retry, Retry):
        hint = f"Retry(max_attempts={retry})" if isinstance(retry, int) else "Retry(...)"
        raise TypeError(f"retry= takes a Retry, as in retry={hint}; got {retry!r}")
    if timeout is not None and not isinstance(timeout, Timeout):
        hint = (
            f"Timeout(run={timeout})"
            if isinstance(timeout, (int, float)) and not isinstance(timeout, bool)
            else "Timeout(run=...)"
        )
        raise TypeError(f"timeout= takes a Timeout, as in timeout={hint}; got {timeout!r}")
    if retry is False:
        retry = None  # the op opts out of a default; kept as `op._retry_off`
    if retry is None and timeout is None:
        return None
    return OpPolicy(retry, timeout)


class OpFailed(Exception):
    """An op failed in a run started with ``ExecOp(g, errors="raise")``.

    ``op`` is the op's full name (its key in ``"$errors"``) and ``error``
    the message recorded for it there (``"$errors"[op]["message"]``); the
    original exception is ``__cause__``.
    The run was stopped: the ops still running were cancelled.
    """

    def __init__(self, op: str, error: str) -> None:
        self.op = op
        self.error = error
        super().__init__(f"{op} failed: {error_line(error) if error else error}")


class _FailFast(BaseException):
    """Carries an op failure out of a ``errors="raise"`` run.

    A ``BaseException`` so the ``except Exception`` of every enclosing op —
    a subgraph records its own failures there — lets it through to the
    scheduler, whose ``fatal`` path cancels the run. The engine turns it
    into :class:`OpFailed` for the caller.
    """

    def __init__(self, failure: OpFailed) -> None:
        super().__init__(str(failure))
        self.failure = failure


def fail_fast(state: Any, op: str, cause: Optional[BaseException]) -> _FailFast:
    """The carrier to raise for *op*'s failure in a ``errors="raise"`` run.

    Called right after ``state.record_op_error``: ``OpFailed.error`` is the
    message that record holds, the same text as ``"$errors"[op]["message"]``.
    """
    failure = OpFailed(op, state._op_errors[op]["message"])
    failure.__cause__ = cause
    return _FailFast(failure)


@dataclass
class RunPolicy:
    """What a run does on failure and how many ops it runs at once.

    Created by ``ExecOp.start`` for each run and kept on its
    ``MemoryState``; ``None`` there (an op called directly) means the
    defaults: record and carry on, no shared limit.
    """

    errors: str = "record"
    limiter: Optional[asyncio.Semaphore] = None
    #: The default ``Retry`` of every op without one of its own
    #: (``ExecOp(retry=)``, ``[retry]`` in ``operonx.toml``).
    retry: Optional["Retry"] = None

    @property
    def fail_fast(self) -> bool:
        return self.errors == "raise"


ERRORS_MODES = ("record", "raise")


class _Slots:
    """The concurrency one scheduler run's ops hold, for a retry's backoff to give back.

    A scheduler's pump takes its graph's slot (``sem``) and, for a leaf op,
    one of the run's shared ``max_concurrency`` limiter (``shared``) before
    it runs an op. An op waiting out ``Retry``'s backoff is not running, so
    holding them would let a provider outage fill every slot with sleepers
    while healthy ops queue behind them.

    One per scheduler run, made only when its graph has ops with ``retry=``,
    and nothing per op: everything below runs on the failure path only.
    ``away`` maps a pump task waiting out a backoff to ``[graph, shared]``,
    what it holds again so far; the pump reads it if it ends mid-wait.
    """

    __slots__ = ("sem", "shared", "tasks", "away", "main")

    def __init__(
        self, sem: asyncio.Semaphore, shared: Optional[asyncio.Semaphore], tasks: dict
    ) -> None:
        self.sem = sem
        self.shared = shared
        self.tasks = tasks  # the scheduler's tasks_by_ctx: ctx -> {op name: pump task}
        self.away: dict = {}
        # The task of the scheduler's main loop, which runs plain `def` ops
        # inline: one of those waiting out a default retry is handed to a
        # task. Set by the scheduler only then (`current_task()` costs ~1.6 µs).
        self.main: Optional[asyncio.Task] = None

    async def wait(self, task: asyncio.Task, delay: float) -> None:
        """Sleep *delay* seconds without the slots; take them back after,
        in the order the pump takes them (graph, then shared)."""
        held = self.away[task] = [False, False]
        self.sem.release()
        if self.shared is not None:
            self.shared.release()
        await asyncio.sleep(delay)
        await self.sem.acquire()
        held[0] = True
        if self.shared is not None:
            await self.shared.acquire()
        held[1] = True
        del self.away[task]


#: The running scheduler's slots; set per scheduler run, inherited by its pumps.
_SLOTS: ContextVar[Optional[_Slots]] = ContextVar("operonx_slots", default=None)

#: Set by a job while it runs an attempt of an item that it tries again if this one fails
#: (``operonx.app.jobs.runner``): how the one line a failure is logged with says so.
TRIED_AGAIN: ContextVar[Optional[str]] = ContextVar("operonx_tried_again", default=None)


def handled_how(op: Any) -> Optional[str]:
    """How *op*'s failure is taken care of, when it is: its ``on_error`` handler takes it,
    or the job tries the item again (:data:`TRIED_AGAIN`). Such a failure is logged in one
    line, its traceback kept in the trace node; ``None``, an unhandled failure, keeps the
    traceback in the log."""
    if getattr(op, "_error_routes", False):
        return "its on_error handler takes it"
    return TRIED_AGAIN.get()


#: An op error's own line: ``[EMBEDDING] ...``, bare or after ``Type: ``.
_OP_ERROR_HEAD = re.compile(r"(?:^|: )\[[A-Z][A-Z_ ]*\] ")


def error_line(text: str) -> str:
    """The one line that says what failed, from a recorded error (a traceback, or an
    error's message): the last exception's own line, ``Type: message``, and when that
    error's message names its cause on an indented ``Error:`` line (an op error's
    ``[EMBEDDING] Embedding backend failed`` / ``  Error: ...``), the cause after it.
    Never an op error's context line (``  text_count: 1``) nor a traceback frame. Another
    error's message of several lines gives its first and its last: what failed, then what
    the author put last, which is where a message says what to do
    (``... is empty.`` / ``  Fix: operonx run ingest --set seed=true``)."""
    lines = (text or "").strip().splitlines()
    if not lines:
        return ""
    frames = [i for i, line in enumerate(lines) if line.startswith("  File ")]
    at = frames[-1] + 1 if frames else 0
    # past the last frame's own source lines (indented) to the exception's line
    while at < len(lines) and (not lines[at].strip() or lines[at][0].isspace()):
        at += 1
    if at >= len(lines):
        return lines[-1].strip()
    head = lines[at].strip()
    for line in lines[at + 1 :]:
        if line.strip() and not line[0].isspace():
            break  # the message's own lines end here
        said = line.strip()
        if said.startswith("Error: "):
            return f"{head}: {said[len('Error: ') :]}"
    if _OP_ERROR_HEAD.search(head):
        return head
    rest = [line.strip() for line in lines[at + 1 :] if line.strip()]
    return f"{head} {rest[-1]}" if rest else head


def one_line(error: Any) -> str:
    """``Type: message``, the message's first line."""
    text = str(error).strip().splitlines()
    head = text[0] if text else ""
    return f"{type(error).__name__}: {head}" if isinstance(error, BaseException) else head


def _handed_off(name: str, ctx: tuple) -> bool:
    """Is op *name* at *ctx* run inline by its scheduler's main loop?

    Asked on the failure path only, before a retry's backoff: such an op is
    handed to a task of its own (``HandOff``) rather than sleep there.
    """
    slots = _SLOTS.get()
    if slots is None or slots.main is None or slots.main is not asyncio.current_task():
        return False
    bucket = slots.tasks.get(ctx)
    return bucket is None or bucket.get(name) is None


async def backoff(delay: float, name: str, ctx: tuple) -> None:
    """Wait *delay* seconds between two attempts of op *name* at *ctx*, slots given back.

    Only the pump running that op gives them back. Anywhere else this is a
    plain sleep: an op called directly, or one in a task an op body started
    (such a task inherits the context, but the slots are not its to give
    back, and two of them doing it would over-release them).
    """
    slots = _SLOTS.get()
    if slots is not None:
        task = asyncio.current_task()
        # A call inside a child step has the step's ctx, the op's plus its
        # own segments: the pump is filed under the op's, a prefix of it.
        for end in range(len(ctx), 0, -1):
            bucket = slots.tasks.get(ctx[:end])
            if bucket is not None and bucket.get(name) is task:
                await slots.wait(task, delay)
                return
    await asyncio.sleep(delay)


class _Deadline:
    """``async with _Deadline(at, message)`` — ``asyncio.timeout`` for 3.10 too.

    Cancels the current task at loop time *at* and turns that cancellation
    into ``TimeoutError(message)``. On Python 3.11+ ``Task.uncancel`` tells
    the deadline's own cancellation from one requested by someone else,
    which then propagates as it should.
    """

    __slots__ = ("_at", "_message", "_task", "_handle", "_expired")

    def __init__(self, at: float, message: str) -> None:
        self._at = at
        self._message = message
        self._expired = False
        self._task = None
        self._handle = None

    async def __aenter__(self) -> "_Deadline":
        loop = asyncio.get_running_loop()
        if self._at <= loop.time():
            raise TimeoutError(self._message)
        self._task = asyncio.current_task()
        self._handle = loop.call_at(self._at, self._expire)
        return self

    def _expire(self) -> None:
        self._expired = True
        self._task.cancel()

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        self._handle.cancel()
        if not self._expired:
            return False
        uncancel = getattr(self._task, "uncancel", None)
        if uncancel is not None and uncancel() > 0:
            # Cancelled from outside as well: that one wins.
            return False
        if exc_type is None or issubclass(exc_type, asyncio.CancelledError):
            raise TimeoutError(self._message) from None
        return False
