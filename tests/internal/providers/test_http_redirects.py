"""``follow_redirects`` on an ``http:`` resource: httpx's mock transport, no network."""

from __future__ import annotations

import httpx
import pytest

from operonx.core.policy import failure_type
from operonx.providers.http import HttpConfig
from operonx.providers.http.client import HttpClient

pytestmark = pytest.mark.unit

HOME = "https://api.example.com"


def _handler(seen: list):
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path, host = request.url.path, request.url.host
        if path == "/old":
            return httpx.Response(302, headers={"Location": "/new"})
        if path == "/away":
            return httpx.Response(302, headers={"Location": "https://other.example.org/new"})
        if path == "/loop":
            return httpx.Response(302, headers={"Location": "/loop"})
        return httpx.Response(200, json={"host": host, "path": path})

    return handle


def _client(seen: list, **config) -> HttpClient:
    return HttpClient(
        HttpConfig(base_url=HOME, **config), transport=httpx.MockTransport(_handler(seen))
    )


class _Signer:
    """What ``auth:`` gives: ``apply(request)`` adds a key header and a signed query."""

    def apply(self, request: httpx.Request) -> httpx.Request:
        request.headers["X-Key"] = "k"
        request.url = request.url.copy_merge_params({"signature": "s"})
        return request


async def test_a_redirect_on_the_same_host_is_followed():
    seen: list = []
    got = await _client(seen).request("GET", "/old")
    assert got["status"] == 200 and got["body"] == {"host": "api.example.com", "path": "/new"}
    assert [r.url.path for r in seen] == ["/old", "/new"]


async def test_follow_redirects_false_gives_the_302():
    seen: list = []
    with pytest.raises(httpx.HTTPStatusError) as caught:
        await _client(seen, follow_redirects=False).request("GET", "/old")
    assert caught.value.response.status_code == 302 and len(seen) == 1
    got = await _client([], follow_redirects=False).request("GET", "/old", ok=[302])
    assert got["status"] == 302 and got["headers"]["location"] == "/new"


async def test_a_redirect_loop_fails_as_invalid():
    with pytest.raises(httpx.TooManyRedirects) as caught:
        await _client([]).request("GET", "/loop")
    assert failure_type(caught.value) == "invalid"


async def test_with_auth_a_redirect_to_another_host_is_refused():
    seen: list = []
    client = _client(seen, auth="auth:x")
    client._auth = lambda: _Signer()
    with pytest.raises(httpx.TooManyRedirects, match="other.example.org") as caught:
        await client.request("GET", "/away")
    assert failure_type(caught.value) == "invalid"
    assert [r.url.host for r in seen] == ["api.example.com"]  # nothing went to the other host


async def test_with_auth_a_redirect_on_the_same_host_is_followed():
    seen: list = []
    client = _client(seen, auth="auth:x")
    client._auth = lambda: _Signer()
    got = await client.request("GET", "/old")
    assert got["body"]["path"] == "/new" and len(seen) == 2


async def test_without_auth_another_host_is_followed():
    seen: list = []
    got = await _client(seen).request("GET", "/away")
    assert got["body"]["host"] == "other.example.org"
