"""A pooled listener ends with the process that started it.

Real processes: a project served with ``workers=2``, and the serving
process killed at once, so that none of its cleanup runs. The supervisor
of the workers, and the workers, must end by themselves; without a watch
on its parent the supervisor stays, and goes on starting workers.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

MAIN = """
import os
from operonx.app import ServiceOp, http, operon
from operonx.core import END, START, graph, op


@op
def which() -> dict:
    return {"worker": os.getpid(), "supervisor": os.getppid()}


@graph
def pids():
    w = which()
    START >> w >> END


@operon("orphan", resources=None, src=["."])
def orphan():
    ServiceOp("pid", http("GET", "/pid", port=PORT, workers=2), graph=pids)
"""

MANIFEST = """
[project]
name = "orphan"
src = ["."]
app = "main:orphan"
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = Path(f"/proc/{pid}/stat")
    # ended, not yet reaped by whoever adopted it
    return not (stat.exists() and stat.read_text().rsplit(")", 1)[1].split()[0] == "Z")


def _end(pid: int) -> None:
    """What the test started and is still there."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _kill_the_server_and_look(tmp_path: Path, balance: str) -> None:
    port = _free_port()
    root = tmp_path / "orphan"
    root.mkdir()
    (root / "main.py").write_text(MAIN.replace("PORT", str(port)), encoding="utf-8")
    (root / "operonx.toml").write_text(MANIFEST, encoding="utf-8")
    # the serving process writes its own pid: a venv's python can be a launcher
    code = (
        "import os, pathlib; from operonx.app import Application; "
        "pathlib.Path('main.pid').write_text(str(os.getpid())); "
        f"Application.find({str(root)!r}).serve()"
    )
    log = root / "serve.log"
    with log.open("wb") as err:
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            cwd=root,
            env={**os.environ, "OPERONX_SERVE_BALANCE": balance},
            stdout=subprocess.DEVNULL,
            stderr=err,
            start_new_session=True,  # one group to end, off Windows
        )
    started: list = []
    try:
        deadline = time.time() + 60
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/pid", timeout=5) as r:
                    pids = json.loads(r.read())
                break
            except OSError:
                assert time.time() < deadline, log.read_text(errors="replace")[-3000:]
                time.sleep(0.2)
        main = int((root / "main.pid").read_text())
        supervisor, worker = pids["supervisor"], pids["worker"]
        started = [supervisor, worker, main]

        # at once: TerminateProcess on Windows, SIGKILL elsewhere
        os.kill(main, getattr(signal, "SIGKILL", signal.SIGTERM))

        deadline = time.time() + 15
        while time.time() < deadline and (_alive(supervisor) or _alive(worker)):
            time.sleep(0.2)
        assert not _alive(supervisor), "the supervisor outlived the server"
        assert not _alive(worker), "a worker outlived the server"
        with pytest.raises(OSError):  # no other worker serves the port either
            socket.create_connection(("127.0.0.1", port), timeout=2).close()
    finally:
        for pid in started:
            if _alive(pid):
                _end(pid)
        # a server that never answered told no pids: end all it started
        if sys.platform != "win32":
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
        elif proc.poll() is None:
            _end(proc.pid)
        proc.kill()
        proc.wait(timeout=15)


def test_a_killed_server_leaves_no_supervisor_or_workers(tmp_path: Path):
    _kill_the_server_and_look(tmp_path, "on")


def test_a_killed_server_with_plain_workers_leaves_none_either(tmp_path: Path):
    _kill_the_server_and_look(tmp_path, "off")
