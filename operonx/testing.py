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

``fake_embed`` and ``fake_decide`` do the same for an ``embed:`` resource (a stable vector
per text) and a ``decide:`` one (scripted answers, as ``api_type: fake`` takes them).

``fresh_app`` builds the project's ``@operon`` again for a test whose build reads its
configuration (a route's variants from a key)::

    from operonx.testing import fresh_app

    with fresh_app(resources={"auth:binance": {"key": "key", "secret": "secret"}}) as app:
        client = TestClient(app.asgi())
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional

__all__ = ["fake_decide", "fake_embed", "fake_http", "fake_model", "fresh_app"]


@contextmanager
def _swapped(configs: Any) -> Iterator[Any]:
    """The one swap behind :func:`fake_model`, :func:`fake_http` and :func:`fresh_app`.

    *configs* is called with the installed hub (one is installed for the block when there is
    none) and gives ``{key: config}``; each is registered in this process only and what was
    cached under the key is put back after, the revision moved on entry and exit so warmed
    ops take the block's resources, then the old ones.
    """
    import tempfile

    from operonx.core.registry.resource_hub import ResourceHub

    installed = ResourceHub._instance is None
    if installed:
        empty = Path(tempfile.mkdtemp(prefix="operonx-fake-")) / "resources.yaml"
        empty.write_text("{}\n")
        ResourceHub.set_instance(ResourceHub.from_yaml(empty))
    hub = ResourceHub._instance
    before: Dict[str, Any] = {}
    try:
        for key, config in configs(hub).items():
            before[key] = hub._cache.get(key)
            hub.register(config, key, persist=False)
        yield hub
    finally:
        if installed:
            ResourceHub.set_instance(None)
        else:
            for key, entry in before.items():
                if entry is not None:
                    hub._cache[key] = entry
                else:
                    hub._cache.pop(key, None)
        ResourceHub.revision += 1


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
    from operonx.providers.llms.config import FakeConfig

    key = key if key.startswith("llm:") else f"llm:{key}"
    fake = FakeConfig.model_validate({"api_type": "fake", "script": list(script) or None, **config})
    with _swapped(lambda hub: {key: fake}) as hub:
        yield hub.get(key)


@contextmanager
def fake_embed(key: str = "embed:default", dimensions: int = 8) -> Iterator[Any]:
    """Answer the ``embed:`` resource *key* inside the block with vectors made from each
    text (:mod:`operonx.providers.embeddings.fake`), then put back what it was. Yields the
    fake; its ``calls`` hold the texts of every call."""
    from operonx.providers.embeddings.config import EmbeddingConfig

    key = key if key.startswith("embed:") else f"embed:{key}"
    fake = EmbeddingConfig.model_validate({"api_type": "fake", "dimensions": dimensions})
    with _swapped(lambda hub: {key: fake}) as hub:
        yield hub.get(key)


@contextmanager
def fake_decide(*script: Any, key: str = "decide:default") -> Iterator[Any]:
    """Answer the ``decide:`` resource *key* from *script* inside the block (each entry maps
    a question to its answer's fields; ``{}`` gives every question its default), then put
    back what it was. Yields the fake; its ``calls`` hold every request."""
    from operonx.providers.decisions.config import DecisionConfig

    key = key if key.startswith("decide:") else f"decide:{key}"
    fake = DecisionConfig.model_validate({"api_type": "fake", "script": list(script) or [{}]})
    with _swapped(lambda hub: {key: fake}) as hub:
        yield hub.get(key)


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

    from operonx.providers.http.config import HttpConfig

    key = key if key.startswith("http:") else f"http:{key}"
    fake = FakeHttp(key, answers)

    def configs(hub: Any) -> Dict[str, Any]:
        config = hub._load_config(key) if hub.declares(key) else None
        return {
            key: config
            if isinstance(config, HttpConfig)
            else HttpConfig(base_url="http://fake.test")
        }

    with _swapped(configs) as hub:
        hub.get(key).transport = httpx.MockTransport(fake.handle)
        yield fake


@contextmanager
def fresh_app(
    start: Any = ".",
    *,
    env: Optional[Mapping[str, Optional[str]]] = None,
    resources: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Iterator[Any]:
    """Build the project's ``Application`` anew inside the block, as a test needs it.

    The ``@operon`` ``[project] app`` names (in the nearest ``operonx.toml`` at or above
    *start*) is built again and settled as ``Application.find`` does; the one ``find``
    keeps is not touched, so ``Application.find`` after the block gives the object it gave
    before::

        with fresh_app(resources={"auth:binance": {"key": "key", "secret": "secret"}}) as app:
            client = TestClient(app.asgi())

    *env* is variables set for the block (``None`` unsets one), put back after.
    *resources* is ``{key: {field: value}}``: each a declared resource's config with those
    fields (validated), registered in this process for the block and put back after, as
    :func:`fake_model` does; ops already warmed take them inside the block and the old ones
    after it.

    Refused: inside an ``@operon`` build (``TypeError``); a *resources* key not declared
    (``KeyError``); a field its config does not have (``ValueError``); a toml with no
    ``[project] app`` (``ManifestError``).

    Not covered: module constants read at import are not read again; building runs the
    ``@operon`` body again, so a side effect there runs twice; nothing is started
    (schedules, listeners).
    """
    import os

    from operonx.app.declare import fresh_declared
    from operonx.app.manifest import Manifest
    from operonx.core.utils.context import _current_operon

    if _current_operon.get() is not None:
        raise TypeError("fresh_app is for a test: it cannot be called inside an @operon build")
    wanted = dict(resources or {})

    def configs(hub: Any) -> Dict[str, Any]:
        made: Dict[str, Any] = {}
        for key, fields in wanted.items():
            config = hub._load_config(key) if hub.declares(key) else None
            if config is None:
                raise KeyError(
                    f"fresh_app: resource {key!r} is not declared in {hub._source_label()}"
                )
            cls = type(config)
            unknown = sorted(set(fields) - set(cls.model_fields))
            if unknown:
                raise ValueError(
                    f"fresh_app: {key!r} ({cls.__name__}) has no field {', '.join(unknown)}"
                )
            made[key] = cls.model_validate({**config.model_dump(), **dict(fields)})
        return made

    manifest = Manifest.find(start)
    if not manifest.app_entry:
        from operonx.app.manifest import ManifestError

        raise ManifestError(f'{manifest.source}: no [project] app = "module:function" to build')
    saved = {k: os.environ.get(k) for k in (env or {})}
    try:
        for k, v in (env or {}).items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        with _swapped(configs):
            yield _fresh(manifest, fresh_declared)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _fresh(manifest: Any, build: Any) -> Any:
    from operonx.app.application import Application

    app = Application(manifest)
    app.bootstrap()  # what Application.find does before it loads the declared object
    return build(manifest)
