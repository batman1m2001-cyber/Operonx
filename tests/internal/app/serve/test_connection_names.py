"""The transport's "session" is a "connection" in operonx 2 (``V2_SYSTEM_PLAN.md``
§9.9): only the names changed, and each 1.x name still resolves, warning once."""

from __future__ import annotations

import importlib
import warnings

import pytest

from operonx.app.serve import protocol

pytestmark = pytest.mark.unit

OLD = [
    ("operonx.app.serve", "Session", "Connection"),
    ("operonx.app.serve", "BoundedSession", "BoundedConnection"),
    ("operonx.app.serve", "MemorySession", "MemoryConnection"),
    ("operonx.app.serve", "current_session", "current_connection"),
    ("operonx.app.serve", "serve_session", "serve_connection"),
    ("operonx.app.serve", "SESSION_KEY", "CONNECTION_KEY"),
    ("operonx.app.serve.asgi", "HttpSession", "HttpConnection"),
    ("operonx.app.serve.asgi", "WebSocketSession", "WebSocketConnection"),
    ("operonx.app.serve.triggers", "QueuedSession", "QueuedConnection"),
    ("operonx.app.jobs", "JobSession", "JobConnection"),
    ("operonx.app.play", "PlaySession", "PlayConnection"),
]


@pytest.mark.parametrize("module, old, new", OLD)
def test_an_old_name_is_the_new_one_and_warns_once(module, old, new, monkeypatch):
    monkeypatch.setattr(protocol, "_WARNED", set())
    mod = importlib.import_module(module)
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        first = getattr(mod, old)
        again = getattr(mod, old)
    assert first is again is getattr(mod, new)
    notes = [str(w.message) for w in seen if issubclass(w.category, DeprecationWarning)]
    assert notes == [f"`{old}` is `{new}` in operonx 2: the transport's session is a connection"]


def test_the_values_did_not_change():
    assert protocol.CONNECTION_KEY == "__operonx_session__"
    assert hasattr(protocol.Transport, "sessions")  # a transport still yields from sessions()


def test_an_unknown_name_is_still_an_attribute_error():
    import operonx.app.serve as serve

    with pytest.raises(AttributeError):
        serve.NoSuchSession  # noqa: B018
