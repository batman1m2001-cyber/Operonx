"""The backend of an ``http:`` resource: one ``httpx.AsyncClient`` per event loop."""

from __future__ import annotations

import asyncio
import json as _json
import weakref
from typing import Any, Dict, Iterable, Optional
from urllib.parse import quote

from operonx.core.exceptions import ParserError
from operonx.providers.http.config import HttpConfig

__all__ = ["HttpClient", "PARSERS"]

#: What ``parse=`` takes: how the answer's body is read.
PARSERS = ("json", "text", "bytes")


class HttpClient:
    """Calls one API: the resource's ``base_url``, headers, timeout and ``auth`` (an ``auth:``
    resource whose ``apply(request)`` is called on every request: a bearer token, a signature).

    A status the call does not count as success (by default anything but 2xx) raises
    ``httpx.HTTPStatusError``, whose status the failure map reads (``401`` is ``denied``,
    ``429`` ``limit``, ``5xx`` ``transport``...); a body that does not parse as asked raises
    ``ParserError`` (``invalid``). The client is made on first use in each event loop.
    """

    bound = "io"

    def __init__(self, config: HttpConfig, transport: Any = None):
        self.config = config
        #: An ``httpx`` transport in place of the network (``operonx.testing.fake_http``).
        self.transport = transport
        self._clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Any]" = (
            weakref.WeakKeyDictionary()
        )

    def _client(self) -> Any:
        import httpx

        loop = asyncio.get_running_loop()
        client = self._clients.get(loop)
        if client is None:
            limits: Dict[str, Any] = {}
            if self.transport is not None:
                limits["transport"] = self.transport
            if self.config.keepalive is not None:
                limits["limits"] = httpx.Limits(
                    max_connections=max(100, self.config.keepalive),
                    max_keepalive_connections=self.config.keepalive,
                )
            if self.config.follow_redirects and self.config.auth:
                limits["event_hooks"] = {"request": [self._same_host]}
            client = httpx.AsyncClient(
                base_url=self.config.base_url,
                timeout=self.config.timeout,
                verify=self.config.verify_ssl,
                follow_redirects=self.config.follow_redirects,
                **limits,
            )
            self._clients[loop] = client
        return client

    async def _same_host(self, request: Any) -> None:
        """Runs before every request of a resource with ``auth:``, a followed redirect's
        included: one to a host other than ``base_url``'s is refused (``TooManyRedirects``,
        type ``invalid``), so a signed query or a token header is not re-sent elsewhere."""
        import httpx

        home = httpx.URL(self.config.base_url)
        if (request.url.host, request.url.port) != (home.host, home.port):
            raise httpx.TooManyRedirects(
                f"redirect to {request.url.host} refused: the resource has auth: and "
                f"only calls {home.host}",
                request=request,
            )

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        query: Optional[Dict[str, Any]] = None,
        json: Any = None,
        body: Any = None,
        headers: Optional[Dict[str, str]] = None,
        parse: str = "json",
        ok: Optional[Iterable[int]] = None,
    ) -> Dict[str, Any]:
        """One call: ``{"status", "body", "headers"}``.

        ``params`` fill the ``{name}`` places of ``path`` (each value quoted); ``query`` is the
        query string; ``json`` or ``body`` the request's body. An empty ``path`` is ``base_url``
        itself, as written (httpx would add a ``/`` to it)."""
        import httpx

        url = path.format_map({k: quote(str(v), safe="") for k, v in (params or {}).items()})
        if not url:
            url = self.config.base_url
        client = self._client()
        request = client.build_request(
            method.upper(),
            url,
            params=query,
            json=json,
            content=body,
            headers={**self.config.headers, **(headers or {})},
        )
        if self.config.auth:
            request = self._auth().apply(request)
        response = await client.send(request)
        status = response.status_code
        good = (status in set(ok)) if ok is not None else 200 <= status < 300
        if not good:
            raise httpx.HTTPStatusError(
                f"{method.upper()} {url}: {status} {response.reason_phrase}: {response.text[:300]}",
                request=response.request,
                response=response,
            )
        return {"status": status, "body": _read(response, parse), "headers": dict(response.headers)}

    def _auth(self) -> Any:
        """The resource's ``auth:`` backend, from the hub (it gives ``apply(request)``)."""
        from operonx.core.registry import ResourceHub

        backend = ResourceHub.instance().get(self.config.auth)
        if not getattr(backend, "name", None):
            backend.name = self.config.auth  # for its error messages
        return backend

    async def aclose(self) -> None:
        """Close the client of the running loop."""
        client = self._clients.pop(asyncio.get_running_loop(), None)
        if client is not None:
            await client.aclose()


def _read(response: Any, parse: str) -> Any:
    if parse == "bytes":
        return response.content
    if parse == "text":
        return response.text
    if not response.content:
        return None
    try:
        return _json.loads(response.content)
    except ValueError as e:
        raise ParserError(
            message=f"the answer is not JSON: {e}",
            input_text=response.text[:500],
            format_type="json",
            original_error=e,
        ) from e
