"""A balanced worker's copy of the listening socket is the same socket the
other workers accept on. On POSIX that includes its blocking mode, so making
a copy must not set one: a worker already listening would then wait inside
`accept`, and its event loop with it."""

from __future__ import annotations

import os
import socket
import sys

import uvicorn

from operonx.app.serve.balance import BalancedServer


def test_a_workers_copy_sets_no_blocking_mode(monkeypatch):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.setblocking(False)  # as a worker that is already listening left it
    # what a spawned worker is handed: the same socket, its object saying "blocking"
    shared = socket.socket(
        listener.family, listener.type, listener.proto, fileno=socket.dup(listener.fileno())
    )
    server = BalancedServer(uvicorn.Config("unused:app"), table=None)
    server._shared = [shared]
    copies: list = []
    modes: list = []
    try:
        with monkeypatch.context() as patch:
            for name in ("settimeout", "setblocking"):
                patch.setattr(socket.socket, name, lambda self, value: modes.append(value))
            copies = server._copies()

        assert modes == [], "a copy set the blocking mode of the shared socket"
        assert copies[0].getsockname() == listener.getsockname()
        if sys.platform != "win32":
            assert not os.get_blocking(listener.fileno())
    finally:
        for sock in [*copies, shared, listener]:
            sock.close()
