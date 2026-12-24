"""Re-running an op whose recorded input is a ``$clip``: the op gets the part's
audio, or the ``Clip`` where it declares one, or the rerun says why it cannot;
and the rerun's own trace names the clip again, with no copy of the audio."""

from __future__ import annotations

import asyncio
import io
import json
import sys
import textwrap
import uuid
import wave

import pytest

from operonx.app import Application
from operonx.app.play import Bridge
from operonx.core.recording_store import Part
from operonx.core.registry import ResourceHub
from operonx.telemetry.runs.files import FilesRunStore

pytest.importorskip("soundfile")

PROJECT = """
from operonx.app import JobOp, operon
from operonx.core import END, START, Clip, graph, op


@op
def listen(audio: bytes = b"", more: dict = None) -> dict:
    return {"kind": type(audio).__name__, "size": len(audio), "nested": type((more or {}).get("a")).__name__}


@op
def mark(clip: Clip = None) -> dict:
    return {"clip": clip}


@graph
def flow(audio, clip=None):
    a = listen(audio=audio)
    b = mark(clip=clip)
    START >> a >> b >> END


@operon("clips", trace=[TRACE])
def clips():
    JobOp("calls", graph=flow, items=[{"audio": ""}])
"""

REF = {"$clip": "call-1", "part": "turn-1", "mime": "audio/wav", "duration_s": 0.5}


def wav(frames):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(8000)
        w.writeframes(frames)
    return buf.getvalue()


@pytest.fixture
def project(tmp_path, monkeypatch, request):
    sink = getattr(request, "param", "trace_local:default")
    name = f"clips_{uuid.uuid4().hex[:6]}"
    source = textwrap.dedent(PROJECT).replace("TRACE", repr(sink), 1)
    (tmp_path / f"{name}.py").write_text(source, encoding="utf-8")
    (tmp_path / "resources.yaml").write_text(
        f"trace_local:\n  default: {{}}\nrun_store:\n  db:\n    backend: sqlite\n"
        f"    path: {(tmp_path / 'runs.sqlite').as_posix()}\n",
        encoding="utf-8",
    )
    (tmp_path / "operonx.toml").write_text(
        f'[project]\nname = "clips"\napp = "{name}:clips"\n', encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPERONX_RUNS_DIR", raising=False)
    ResourceHub.reset_instance()  # one another test left would win
    yield tmp_path
    sys.modules.pop(name, None)
    ResourceHub.reset_instance()


def _rerun(root, op_name, inputs):
    app = Application.find(root)
    app.bootstrap()
    bridge = Bridge(app, lambda event: None)
    return asyncio.run(bridge.rerun({"job": "calls", "op_name": op_name, "inputs": inputs}))


def test_the_op_gets_the_cut_and_the_trace_names_the_clip(project):
    store = FilesRunStore(root=project / ".operonx" / "runs", refresh_every=0)
    store.recordings.save("call-1", wav(b"\x01\x02" * 8000), {"turn-1": Part(0, [(100, 4000)])})
    want = len(store.recordings.read("call-1", "turn-1"))
    got = _rerun(project, "a", {"audio": REF, "more": {"a": REF}})
    assert got["status"] == "ok", got
    assert got["outputs"] == {"kind": "bytes", "size": want, "nested": "bytes"}
    store.refresh()
    rec = store.get_run(got["trace_id"])
    assert rec.nodes[0]["inputs"] == {"audio": REF, "more": {"a": REF}}
    run_dir = next(p for p in store.root.rglob(got["trace_id"]) if p.is_dir())
    assert not list((run_dir / "media").glob("*"))


def test_an_op_that_declares_a_clip_gets_the_marker(project):
    got = _rerun(project, "b", {"clip": REF})  # nothing saved: nothing to read
    assert got["status"] == "ok" and got["outputs"] == {"clip": REF}


def test_a_clip_that_cannot_be_had_is_said_and_the_op_not_run(project):
    got = _rerun(project, "a", {"audio": REF})
    assert got["status"] == "error" and "not saved yet" in got["error"]
    assert "outputs" not in got and "trace_id" not in got
    store = FilesRunStore(root=project / ".operonx" / "runs", refresh_every=0)
    store.recordings.save("call-1", wav(b"\x01\x02" * 80), {})
    assert "PartNotFound" in _rerun(project, "a", {"audio": REF})["error"]
    assert "non-empty" in _rerun(project, "a", {"audio": {"$clip": "call-1"}})["error"]


@pytest.mark.parametrize("project", ["run_store:db"], indirect=True)
def test_a_store_that_keeps_no_recordings_says_so(project):
    got = _rerun(project, "a", {"audio": REF})
    assert got["status"] == "error" and "not supported" in got["error"]
