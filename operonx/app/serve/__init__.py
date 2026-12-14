"""The serve layer: transports, sessions, and the ops that bind them.

`operonx.toml` already declared what puts work into a graph. Nothing read
it. This package is the other half — the declaration becomes what boots.

The transport is an extension point, not a wrapper around one web
framework. See :mod:`operonx.app.serve.protocol`.
"""

from .memory import MemoryConnection, MemoryTransport
from .ops import egress, ingress
from .protocol import (
    CONNECTION_KEY,
    BoundedConnection,
    Connection,
    RunRequest,
    Transport,
    current_connection,
    json_object,
)
from .registry import (
    load_object,
    register_transport,
    resolve_transport,
    transport_names,
)
from .runner import RunTimeout, ServeRunner, serve_connection

__all__ = [
    "BoundedConnection",
    "build_app",
    "serve_manifest",
    "MemoryConnection",
    "MemoryTransport",
    "RunRequest",
    "RunTimeout",
    "CONNECTION_KEY",
    "ServeRunner",
    "Connection",
    "Transport",
    "current_connection",
    "egress",
    "ingress",
    "json_object",
    "load_object",
    "register_transport",
    "resolve_transport",
    "serve_connection",
    "transport_names",
]


def __getattr__(name):
    """`build_app` / `serve_manifest` need the serve extra; import them lazily.

    Keeps `import operonx.app.serve` working — and the protocol, registry
    and in-memory transport usable — on an install with no web stack. A
    project bringing its own transport should not have to install FastAPI.
    """
    if name in ("build_app", "build_apps", "serve_manifest", "engine_for", "compile_graph"):
        from . import app as _app

        return getattr(_app, name)
    from .protocol import _renamed  # the 1.x names of the connection

    return _renamed(__name__, globals(), name)


# The built-ins register here rather than in their own module, so importing
# them has no side effect and a project can shadow a name deliberately.
def _register_builtins() -> None:
    def _http(spec):
        from .asgi import HttpTransport

        return HttpTransport(spec)

    def _websocket(spec):
        from .asgi import WebSocketTransport

        return WebSocketTransport(spec)

    def _webhook(spec):
        from .triggers import WebhookTransport

        return WebhookTransport(spec)

    def _schedule(spec):
        from .triggers import ScheduleTransport

        return ScheduleTransport(spec)

    register_transport("http", _http)
    register_transport("websocket", _websocket)
    register_transport("webhook", _webhook)
    register_transport("schedule", _schedule)


_register_builtins()

# The in-memory transport is registered here rather than by its own
# module, so that importing it has no side effect and a test can choose to
# register it under another name.
register_transport("memory", lambda spec: MemoryTransport(spec.max_inflight))
