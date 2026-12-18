"""HttpOp — call an API the project does not own, and use the answer (kind ``http``).

``docs/V2_BLOCK_CONTRACTS.md``, ``http``. The resource (``http:<name>``) holds the base URL,
the headers every call sends and a rate limit; the block says which call::

    account = HttpOp.of(resource="http:binance", method="GET", path="/api/v3/account",
                        query=signed["query"])

or, from the project's declaration of the thing outside, the same node::

    BINANCE = Outside("binance", "The exchange's API.", resource="http:binance")
    account = BINANCE.call(method="GET", path="/api/v3/account", query=signed["query"])

Fails with ``timeout``, ``transport`` (no answer, or a 5xx), ``denied`` (401, 403),
``not_found`` (404), ``limit`` (429), ``refused`` (any other 4xx), and ``invalid`` (a body
that does not parse as ``parse=`` asks). A ``GET`` (and ``HEAD``) is retried by default on a
timeout, a transport failure or a rate limit (``Retry()``); another method only when it is
declared ``idempotent=True``, and otherwise never, not even by the run's default retry.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Optional, Tuple

from operonx.core.configs import OpType
from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, split_shorthand_kwargs
from operonx.core.policy import Retry
from operonx.core.registry.resource_hub import ResourceHub
from operonx.core.utils.common import Param
from operonx.providers.http.client import PARSERS
from operonx.providers.ops._runtime_resource import RESOURCE_PARAM, per_call, take_resource
from operonx.providers.ops._utils import resolve_hub

__all__ = ["HttpOp"]

#: The methods that are idempotent without saying so.
_SAFE = ("GET", "HEAD")
_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")


class HttpOp(BaseOp):
    """One call to an API outside the project.

    Inputs:
        params (dict): fill the ``{name}`` places of ``path``.
        query (dict): the query string.
        json: the body, sent as JSON.
        body (str | bytes): the body, sent as it is.
        headers (dict): added over the resource's headers.

    Outputs:
        status (int): the answer's status.
        body: the answer's body, read as ``parse=`` says (``json``, ``text`` or ``bytes``).
        headers (dict): the answer's headers.
    """

    show_keys_default = ("body",)

    __slots__ = [
        "resource",
        "backend",
        "method",
        "path",
        "parse",
        "ok",
        "idempotent",
        "_initialized",
        "_dynamic",
        "_bound",
        "_hub_revision",
    ]

    type: OpType = "http"
    kind_default = "http"

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Dict[str, Dict[str, Param]]:
        """The ports every HttpOp has (``resource`` too when it is an input)."""
        return {
            "in": {
                "params": Param(
                    type=dict, default=None, description="Values for the {name} places of the path"
                ),
                "query": Param(type=dict, default=None, description="The query string"),
                "json": Param(default=None, description="The body, sent as JSON"),
                "body": Param(
                    type=(str, bytes), default=None, description="The body, sent as it is"
                ),
                "headers": Param(
                    type=dict, default=None, description="Headers added over the resource's"
                ),
            },
            "out": {
                "status": Param(type=int, required=True, description="The answer's status"),
                "body": Param(description="The answer's body, read as parse= says"),
                "headers": Param(type=dict, description="The answer's headers"),
            },
        }

    def __init__(
        self,
        resource: Optional[str] = None,
        method: str = "GET",
        path: str = "",
        parse: str = "json",
        ok: Optional[Iterable[int]] = None,
        idempotent: Optional[bool] = None,
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        **kwargs: Any,
    ):
        """Initialize HttpOp.

        Args:
            resource: ``"http:<name>"`` (a bare name is looked up as ``http:<name>``), or a
                graph input that names one per run.
            method: The HTTP method.
            path: Joined to the resource's ``base_url``; ``{name}`` places are filled from
                the ``params`` input.
            parse: How the answer's body is read: ``json``, ``text`` or ``bytes``.
            ok: The statuses that are success; by default any 2xx.
            idempotent: The same call twice is one call, so it may be retried. ``GET`` and
                ``HEAD`` are, unless this says ``False``.
            inputs: Input variable mappings.
            outputs: Output variable mappings.
            **kwargs: Additional keyword arguments for BaseOp (``retry=``, ``timeout=``...).
        """
        method = str(method).upper()
        if method not in _METHODS:
            raise ValueError(f"HttpOp: method is one of {', '.join(_METHODS)}, got {method!r}")
        if parse not in PARSERS:
            raise ValueError(f"HttpOp: parse= is one of {', '.join(PARSERS)}, got {parse!r}")
        safe = method in _SAFE if idempotent is None else bool(idempotent)
        if not safe:
            if kwargs.get("retry") not in (None, False):
                raise ValueError(
                    f"HttpOp {method} {path}: a call that is not idempotent is never retried; "
                    f"declare idempotent=True if the same call twice is one call"
                )
            kwargs["retry"] = False
        elif "retry" not in kwargs or kwargs["retry"] is None:
            kwargs["retry"] = Retry()  # a timeout, a transport failure, a rate limit
        kwargs.setdefault("bound", "io")
        super().__init__(**kwargs)

        resource, inputs, self._dynamic = take_resource(resource, inputs)
        self._bound = {}
        self.resource = resource
        self.method = method
        self.path = path
        self.parse = parse
        self.ok: Optional[Tuple[int, ...]] = tuple(ok) if ok is not None else None
        self.idempotent = safe

        ports = self.static_ports()
        input_schema, output_schema = ports["in"], ports["out"]
        if self._dynamic:
            input_schema = {**input_schema, "resource": RESOURCE_PARAM}
        self.inputs = self._merge_params(input_schema, inputs)
        self.outputs = self._merge_params(output_schema, outputs)

        self.backend = None
        self._initialized = False
        self._hub_revision = None  # the hub's revision when the client was taken from it
        self._set_core(per_call(self, "_process") if self._dynamic else self._process)

    def warmup(self) -> None:
        """Eagerly resolve the client on engine startup."""
        if self._dynamic:
            return
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        """The client from the hub at the first call, and again after the hub changed (a
        resource registered again: ``operonx.testing.fake_http``), as a model's is."""
        if self._initialized and self._hub_revision == ResourceHub.revision:
            return
        revision = ResourceHub.revision
        key = self.resource if ":" in (self.resource or "") else f"http:{self.resource}"
        self.backend = resolve_hub().get(key)
        self._initialized = True
        self._hub_revision = revision

    async def _process(
        self,
        params: Optional[dict] = None,
        query: Optional[dict] = None,
        json: Any = None,
        body: Any = None,
        headers: Optional[dict] = None,
    ) -> Dict[str, Any]:
        self._ensure_initialized()
        return await self.backend.request(
            self.method,
            self.path,
            params=params,
            query=query,
            json=json,
            body=body,
            headers=headers,
            parse=self.parse,
            ok=self.ok,
        )

    @shorthand
    def of(
        cls,
        resource=None,
        method: str = "GET",
        path: str = "",
        parse: str = "json",
        ok=None,
        idempotent=None,
        **kwargs,
    ) -> "HttpOp":
        """Create an HttpOp with flat kwargs.

        Example::

            account = HttpOp.of(resource="http:binance", method="GET",
                                path="/api/v3/account", query=signed["query"])
        """
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(
            resource=resource,
            method=method,
            path=path,
            parse=parse,
            ok=ok,
            idempotent=idempotent,
            inputs=input_mappings or None,
            **init_kwargs,
        )

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """The call this block makes."""
        return {"resource": self.resource, "method": self.method, "path": self.path}
