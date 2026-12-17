"""Helpers for a project's tests.

``fake_model`` scripts one ``llm:`` resource for the length of a ``with``
block: a test that needs the model to fail, stall or answer something in
particular says so where it runs, whatever ``conftest.py`` installed::

    from operonx.testing import fake_model

    def test_one_503_is_retried():
        with fake_model({"status": 503}, "a summary", retry={"max_attempts": 3, "initial": 0.01}) as model:
            ...  # run the job or call the route
        assert len(model.calls) == 2  # the messages of every call

A turn is what ``script:`` takes in ``resources.yaml`` (see
:mod:`operonx.providers.llms.fake`): a string, ``{"status": 503}``,
``{"delay": 0.5, "text": ...}``, ``{"tool_calls": [...]}``,
``{"echo": "Echo: "}``. The last turn repeats. Other keywords are the
resource's own (``retry=``, ``chunk_size=``).

``fake_http`` does the same for one ``http:`` resource: recorded answers by method and path,
and the requests sent kept, signed as they would go out::

    from operonx.testing import fake_http

    def test_the_account_is_read_signed():
        with fake_http("binance", {"GET /api/v3/account": {"balances": []}}) as api:
            ...  # run the graph
        assert "signature=" in str(api.requests[0].url)
"""

from __future__ import annotations

import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping

__all__ = ["fake_http", "fake_model"]


@contextmanager
def fake_model(*script: Any, key: str = "llm:assistant", **config: Any) -> Iterator[Any]:
    """Answer *key* from *script* inside the block, then put back what it was.

    It swaps the resource in the installed hub (one is installed for the
    block when there is none), in this process only: ``resources.yaml`` is
    not touched. Ops that already ran (an engine warmed up by a session
    fixture) take the fake inside the block and what was there after it.
    Yields the fake model; its ``calls`` hold the messages of every call it
    answered.
    """
    from operonx.core.registry.resource_hub import ResourceHub
    from operonx.providers.llms.config import FakeConfig

    key = key if key.startswith("llm:") else f"llm:{key}"
    installed = ResourceHub._instance is None
    if installed:
        empty = Path(tempfile.mkdtemp(prefix="operonx-fake-")) / "resources.yaml"
        empty.write_text("{}\n")
        ResourceHub.set_instance(ResourceHub.from_yaml(empty))
    hub = ResourceHub._instance
    before = hub._cache.get(key)
    fake = FakeConfig.model_validate({"api_type": "fake", "script": list(script) or None, **config})
    hub.register(fake, key, persist=False)
    try:
        yield hub.get(key)
    finally:
        if installed:
            ResourceHub.set_instance(None)
        elif before is not None:
            hub._cache[key] = before
        else:
            hub._cache.pop(key, None)
        ResourceHub.revision += 1


class FakeHttp:
    """The answers of a :func:`fake_http` block and the requests it was sent."""

    def __init__(self, key: str, answers: Mapping[str, Any]) -> None:
        self.key = key
        self.answers: Dict[str, Any] = {self._route(k): v for k, v in answers.items()}
        #: Every request sent, as ``httpx.Request`` (headers, signed query, body), in order.
        self.requests: List[Any] = []

    @staticmethod
    def _route(key: str) -> str:
        method, _, path = key.strip().partition(" ")
        return f"{method.upper()} {path.strip()}"

    def handle(self, request: Any) -> Any:
        """Answer one request from the recorded answers (``httpx.MockTransport``'s handler)."""
        import json

        import httpx

        request.read()
        self.requests.append(request)
        route = f"{request.method} {request.url.path}"
        if route not in self.answers:
            return httpx.Response(404, text=f"fake_http {self.key}: no answer recorded for {route}")
        answer: Any = self.answers[route]
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, httpx.Response):
            return answer
        status = 200
        if isinstance(answer, tuple):
            status, answer = answer
        if isinstance(answer, (bytes, str)):
            return httpx.Response(status, content=answer)
        return httpx.Response(
            status, content=json.dumps(answer), headers={"content-type": "application/json"}
        )


@contextmanager
def fake_http(key: str, answers: Mapping[str, Any]) -> Iterator[FakeHttp]:
    """Answer the ``http:`` resource *key* from *answers* inside the block, then put back
    what it was.

    *answers* maps ``"METHOD /path"`` (the path without its query) to the answer: a JSON
    value (status 200), ``(status, value)``, ``str`` or ``bytes`` for a body as it is, an
    ``httpx.Response``, or a function of the request giving any of these. A request with no
    answer gets a 404 that names it. When the hub declares *key*, its config is kept
    (``base_url``, headers, ``auth:``), so the requests are signed as they would be; else it
    is ``http://fake.test``. Nothing goes over the network. Ops that already ran (an engine
    built before the block warms them) take the fake inside the block and what was there
    after it, as with :func:`fake_model`. Yields a :class:`FakeHttp`
    whose ``requests`` are the requests sent.
    """
    import httpx

    from operonx.core.registry.resource_hub import ResourceHub
    from operonx.providers.http.config import HttpConfig

    key = key if key.startswith("http:") else f"http:{key}"
    installed = ResourceHub._instance is None
    if installed:
        empty = Path(tempfile.mkdtemp(prefix="operonx-fake-")) / "resources.yaml"
        empty.write_text("{}\n")
        ResourceHub.set_instance(ResourceHub.from_yaml(empty))
    hub = ResourceHub._instance
    before = hub._cache.get(key)
    config = hub._load_config(key) if hub.declares(key) else None
    if not isinstance(config, HttpConfig):
        config = HttpConfig(base_url="http://fake.test")
    fake = FakeHttp(key, answers)
    hub.register(config, key, persist=False)
    hub.get(key).transport = httpx.MockTransport(fake.handle)
    try:
        yield fake
    finally:
        if installed:
            ResourceHub.set_instance(None)
        elif before is not None:
            hub._cache[key] = before
        else:
            hub._cache.pop(key, None)
        ResourceHub.revision += 1
