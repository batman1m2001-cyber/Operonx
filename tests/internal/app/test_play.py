"""The playground bridge (`operonx.app.play`) — P6.

Gates: a door is described with the toys its codec speaks (built-in for
http and websocket, declared for anything else, none otherwise); a toy's
messages go through the service's real gate (`on_session`, which can tell
a playground session apart), its real door ops and its trace consumers;
replies come back as toy messages in order; the run is filed as
``origin=playground`` with what the toy sent, so it can be replayed; a
failing run and a refused session say why; one op re-runs with recorded
inputs and is recorded as a run of its own; startup hooks run once; and
the stdio bridge keeps its protocol stream clean of the project's prints.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import pytest

from operonx.app import Application
from operonx.app.declare import Listener, Service, describe_service
from operonx.app.play import Bridge, JsonPlayCodec, PlayCodec, TextPlayCodec, codec_for, toy_message
from operonx.telemetry.runs.files import FilesRunStore

PROJECT = """
from operonx.core import END, START, graph, op
from operonx.app.play import PlayCodec
from operonx.app.serve import RunRequest, egress, ingress

SEEN = {"startup": 0, "sessions": [], "closed": 0}


def warm():
    SEEN["startup"] += 1


def gate(session):
    SEEN["sessions"].append(dict(session.meta))
    if session.meta["query"].get("deny"):
        return None
    return RunRequest(inputs={"prefix": session.meta["query"].get("prefix", ">")})


def closed(session, handle):
    SEEN["closed"] += 1


@op(bound="sync")
def score(call: dict = None) -> dict:
    if not call.get("text"):
        raise ValueError("empty text")
    print("scoring", call["call_id"])          # must never reach the protocol stream
    return {"result": {"call_id": call["call_id"], "words": len(call["text"].split())}}


@graph
def score_flow():
    src = ingress()
    scored = score(call=src["item"])
    out = egress(item=scored["result"])
    START >> src >> scored >> out >> END


@op(bound="sync")
def shout(text: str = "", prefix: str = ">") -> dict:
    if isinstance(text, dict):
        return {"reply": {"event": "got_json", "keys": sorted(text)}}
    return {"reply": f"{prefix} {text.upper()}"}


@graph
def chat_flow(prefix: str = ">"):
    src = ingress()
    said = shout(text=src["item"], prefix=prefix)
    out = egress(item=said["reply"])
    START >> src >> said >> out >> END


@op(bound="sync")
def answer(question: str, k: int) -> dict:
    return {"answer": f"{question}?", "k": k}


@graph
def ask_flow(question, k=3):  # no doors: the form's JSON fills the parameters
    a = answer(question=question, k=k)
    START >> a >> END


class Upper(PlayCodec):
    toys = ("chat",)

    def to_door(self, message):
        return {"said": message.get("text", "")}

    def from_door(self, item):
        return {"kind": "text", "text": str(item).upper()}


@op(bound="sync")
def hear(text: str = "") -> dict:
    # an op that heard the user: its `transcript` is what they said
    return {"transcript": f"  heard {text}  ", "noise": 0.1}


@op(bound="sync")
def placeholder(text: str = "") -> dict:
    return {"transcript": "<audio 8000 Hz>"}


@graph
def hear_flow():
    src = ingress()
    h = hear(text=src["item"])
    p = placeholder(text=h["transcript"])
    out = egress(item=h["transcript"])
    START >> src >> h >> p >> out >> END


@op
def double(n: int = 0, by: int = 2) -> dict:
    return {"n": n, "result": n * by}


@graph
def tally_flow(n, by=2):  # no service: only the job below runs it
    d = double(n=n, by=by)
    START >> d >> END


from operonx.app import Application, Job, Listener, Service, http, websocket

APP = Application(
    "playdemo",
    trace=["trace_local:default"],
    on_startup=[warm],
    services=[
        Service("score", http("POST", "/score", port=8124), graph=score_flow),
        Service("ask", http("POST", "/ask", port=8124), graph=ask_flow),
        Service("chat", websocket("/chat", port=8124), graph=chat_flow, max_inflight=8,
                on_session=gate, on_close=closed),
        Service("raw", Listener("memory", "/raw"), graph=score_flow, max_inflight=4),
        Service("custom", Listener("memory", "/custom"), graph=score_flow, max_inflight=4,
                playground=Upper),
        Service("hear", websocket("/hear", port=8124), graph=hear_flow, max_inflight=4),
    ],
    jobs=[Job("nightly", graph=score_flow, items=[{"call_id": "j1", "text": "a b"}],
              key="call_id"),
          Job("tally", graph=tally_flow, items=[{"n": 4}, {"n": 5}], inputs={"by": 3})],
)
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    name = f"play_{uuid.uuid4().hex[:6]}"
    (tmp_path / f"{name}.py").write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    (tmp_path / "resources.yaml").write_text("trace_local:\n  default: {}\n", encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        f'[project]\nname = "playdemo"\napp = "{name}:APP"\n', encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPERONX_RUNS_DIR", raising=False)
    yield name, tmp_path
    sys.modules.pop(name, None)
    from operonx.core.registry import ResourceHub

    ResourceHub.reset_instance()


def _bridge(root):
    app = Application.find(root)
    app.bootstrap()
    events = []
    return Bridge(app, events.append), events


async def _until(events, pred, timeout=10.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        hit = [e for e in events if pred(e)]
        if hit:
            return hit[0]
        await asyncio.sleep(0.01)
    raise AssertionError(f"timed out; events: {events}")


def _store(root):
    return FilesRunStore(root=root / ".operonx" / "runs", refresh_every=0)


def test_doors_are_described_with_their_toys(project):
    name, root = project
    bridge, _ = _bridge(root)
    doors = {d["service"]: d for d in bridge.describe()["doors"]}
    assert doors["score"]["toys"] == ["form"] and doors["score"]["codec"] == "JsonPlayCodec"
    assert doors["chat"]["toys"] == ["chat", "form"] and doors["chat"]["inputs"] == ["prefix"]
    assert doors["chat"]["custom_hook"] and doors["chat"]["session"] == "per_connection"
    assert doors["raw"]["toys"] == [] and doors["raw"]["codec"] is None  # no codec, no toy
    assert doors["custom"]["toys"] == ["chat"] and doors["custom"]["codec"] == "Upper"


def test_a_form_request_runs_the_real_door_and_is_filed_as_playground(project):
    name, root = project
    bridge, events = _bridge(root)

    async def go():
        payload = {"call_id": "c1", "text": "one two three"}
        await bridge.handle(
            {
                "op": "open",
                "sid": "f1",
                "service": "score",
                "toy": "form",
                "send": [{"kind": "json", "value": payload}],
                "end": True,
            }
        )
        return await _until(events, lambda e: e["t"] == "ended")

    ended = asyncio.run(go())
    opened = next(e for e in events if e["t"] == "opened")
    (out,) = [e for e in events if e["t"] == "out"]
    assert out["msg"] == {"kind": "json", "value": {"call_id": "c1", "words": 3}}
    assert (
        ended["status"] == "ok" and ended["trace_id"] == opened["trace_id"] and ended["sent"] == 1
    )

    run = _store(root).get_run(opened["trace_id"])
    meta = run.summary.metadata
    assert meta["origin"] == "playground" and meta["service"] == "score" and meta["toy"] == "form"
    (sent,) = meta["playground_script"]
    assert (
        sent["kind"] == "json"
        and sent["value"] == {"call_id": "c1", "text": "one two three"}
        and sent["at"] > 0
    )
    assert "origin:playground" in meta["tags"] and meta.get("project") == "playdemo"
    assert (root / ".operonx" / "runs" / "playground").is_dir()


def test_a_doorless_service_answers_the_form_with_its_outputs(project):
    """The playground drives a graph without doors the way its door does: the
    form's JSON fills the parameters, the run's outputs are the one reply, and
    a message that does not fit starts no run."""
    name, root = project
    bridge, events = _bridge(root)

    async def go(sid, value):
        await bridge.handle(
            {
                "op": "open",
                "sid": sid,
                "service": "ask",
                "toy": "form",
                "send": [{"kind": "json", "value": value}],
                "end": True,
            }
        )
        return await _until(events, lambda e: e["t"] == "ended" and e["sid"] == sid)

    ended = asyncio.run(go("d1", {"question": "hi"}))
    (out,) = [e for e in events if e["t"] == "out" and e["sid"] == "d1"]
    assert out["msg"] == {"kind": "json", "value": {"answer": "hi?", "k": 3}}
    assert ended["status"] == "ok" and ended["sent"] == 1

    refused = asyncio.run(go("d2", {"nope": 1}))
    assert refused["status"] == "error" and "refused" in refused["error"]
    assert "'nope' is not a parameter" in refused["error"]
    assert not [e for e in events if e["t"] == "out" and e["sid"] == "d2"]


def test_a_flow_no_service_serves_is_played_through_a_door_of_its_own(project):
    """Any flow can be played: a graph only a job runs gets ``flow:<graph>`` —
    one request per run, its parameters filled from the JSON — with the job's
    first item as the example. A graph a service serves gets none."""
    name, root = project
    bridge, events = _bridge(root)
    doors = {d["service"]: d for d in bridge.describe()["doors"]}
    flow = doors["flow:tally_flow"]
    assert flow["flow"] and flow["graph"] == "tally_flow" and flow["job"] == "tally"
    assert flow["toys"] == ["form"] and flow["inputs"] == ["n", "by"] and flow["required"] == ["n"]
    assert flow["example"] == {"by": 3, "n": 4}
    assert "flow:score_flow" not in doors and "flow" not in doors["score"]

    async def go():
        await bridge.handle(
            {
                "op": "open",
                "sid": "f1",
                "service": "flow:tally_flow",
                "toy": "form",
                "send": [{"kind": "json", "value": {"n": 4, "by": 3}}],
                "end": True,
            }
        )
        return await _until(events, lambda e: e["t"] == "ended" and e["sid"] == "f1")

    ended = asyncio.run(go())
    (out,) = [e for e in events if e["t"] == "out" and e["sid"] == "f1"]
    assert (
        out["msg"] == {"kind": "json", "value": {"n": 4, "result": 12}} and ended["status"] == "ok"
    )
    md = _store(root).get_run(ended["trace_id"]).summary.metadata
    assert md["origin"] == "playground" and md["service"] == "flow:tally_flow"


def test_a_session_streams_its_ops_as_they_finish(project):
    """A canvas follows a playground session live: every op execution the
    run records arrives in an ``ops`` batch (op, status, ms), and all of
    them before ``ended``."""
    name, root = project
    bridge, events = _bridge(root)

    async def go():
        await bridge.handle(
            {
                "op": "open",
                "sid": "o1",
                "service": "score",
                "toy": "form",
                "send": [{"kind": "json", "value": {"call_id": "c1", "text": "a b"}}],
                "end": True,
            }
        )
        return await _until(events, lambda e: e["t"] == "ended")

    ended = asyncio.run(go())
    batches = [e for e in events if e["t"] == "ops"]
    assert batches and all(b["sid"] == "o1" and b["trace_id"] == ended["trace_id"] for b in batches)
    assert events.index(batches[-1]) < events.index(ended)
    ops = [o for b in batches for o in b["ops"]]
    recorded = _store(root).get_run(ended["trace_id"]).nodes
    assert sorted(o["op"] for o in ops) == sorted(n["op_name"] for n in recorded)
    assert all(o["status"] == "ok" and o["ms"] >= 0 for o in ops)


def test_a_failing_on_start_never_stops_the_run():
    """serve_session's follower is a courtesy: if it raises, the run runs."""
    from operonx.app.serve.runner import serve_session

    class Handle:
        trace = None

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    class Engine:
        def start(self, **kw):
            return Handle()

    class Session:
        async def close(self):
            pass

    def boom(handle):
        raise RuntimeError("follower fell over")

    got = asyncio.run(serve_session(Engine(), Session(), on_start=boom))
    assert isinstance(got, Handle)


def test_a_chat_session_goes_through_the_gate_and_answers_in_order(project):
    name, root = project
    bridge, events = _bridge(root)

    async def go():
        await bridge.handle(
            {"op": "open", "sid": "c1", "service": "chat", "query": {"prefix": "bot:"}}
        )
        for text in ("hello", "how are you"):
            await bridge.handle({"op": "send", "sid": "c1", "msg": {"kind": "text", "text": text}})
        await bridge.handle(
            {"op": "send", "sid": "c1", "msg": {"kind": "json", "value": {"a": 1, "b": 2}}}
        )
        await _until(events, lambda e: e["t"] == "out" and e["msg"]["kind"] == "json")
        await bridge.handle({"op": "end", "sid": "c1"})
        return await _until(events, lambda e: e["t"] == "ended")

    ended = asyncio.run(go())
    mod = sys.modules[name]
    outs = [e["msg"] for e in events if e["t"] == "out"]
    assert outs == [
        {"kind": "text", "text": "bot: HELLO"},
        {"kind": "text", "text": "bot: HOW ARE YOU"},
        {"kind": "json", "value": {"event": "got_json", "keys": ["a", "b"]}},
    ]
    assert ended["status"] == "ok"
    # the service's own hook saw a playground session, and its on_close ran
    assert mod.SEEN["sessions"][-1]["playground"] is True and mod.SEEN["closed"] == 1
    assert next(e for e in events if e["t"] == "opened")["inputs"] == {"prefix": "bot:"}
    run = _store(root).get_run(ended["trace_id"])
    assert [m.get("text") for m in run.summary.metadata["playground_script"]] == [
        "hello",
        "how are you",
        None,
    ]
    assert run.summary.metadata["playground_query"] == {"prefix": "bot:"}


def test_refusals_and_failures_say_why(project):
    name, root = project
    bridge, events = _bridge(root)

    async def go():
        await bridge.handle({"op": "open", "sid": "no", "service": "chat", "query": {"deny": "1"}})
        await bridge.handle({"op": "open", "sid": "raw", "service": "raw"})
        await bridge.handle(
            {
                "op": "open",
                "sid": "bad",
                "service": "score",
                "send": [{"kind": "json", "value": {"call_id": "c2", "text": ""}}],
                "end": True,
            }
        )
        await bridge.handle({"op": "send", "sid": "ghost", "msg": {"kind": "text", "text": "x"}})
        await bridge.handle({"id": 9, "op": "fly"})
        return await _until(events, lambda e: e["t"] == "ended" and e["sid"] == "bad")

    ended = asyncio.run(go())
    refused = {e["sid"]: e["reason"] for e in events if e["t"] == "refused"}
    assert "on_session refused" in refused["no"] and "no playground codec" in refused["raw"]
    assert ended["status"] == "error" and ended["error"] == "scored: ValueError: empty text"
    errors = [e for e in events if e["t"] == "error"]
    assert errors[0]["sid"] == "ghost" and errors[1] == {
        "t": "error",
        "text": "unknown op 'fly'",
        "id": 9,
    }


def test_a_door_with_no_consumers_is_still_recorded(project, tmp_path, monkeypatch):
    """No `trace` anywhere: the playground records locally, as a job does."""
    name, root = project
    toml = root / "operonx.toml"
    toml.write_text(toml.read_text().replace('trace = ["trace_local:default"]\n', ""))
    bridge, events = _bridge(root)

    async def go():
        await bridge.handle(
            {
                "op": "open",
                "sid": "n",
                "service": "score",
                "end": True,
                "send": [{"kind": "json", "value": {"call_id": "n1", "text": "a"}}],
            }
        )
        return await _until(events, lambda e: e["t"] == "ended")

    ended = asyncio.run(go())
    assert _store(root).get_run(ended["trace_id"]).summary.origin == "playground"


def test_a_declared_codec_translates_both_ways(project):
    name, root = project
    app = Application.find(root)
    app.bootstrap()  # the project importable, as the bridge makes it
    codec = codec_for(app.service("custom"))
    assert codec.to_door({"kind": "text", "text": "hi"}) == {"said": "hi"}
    assert codec.from_door("ok") == {"kind": "text", "text": "OK"}


def test_one_op_reruns_with_recorded_inputs_as_its_own_run(project):
    name, root = project
    bridge, _ = _bridge(root)

    async def go():
        ok = await bridge.rerun(
            {
                "service": "score",
                "op_name": "scored",
                "inputs": {"call": {"call_id": "c3", "text": "a b c d"}},
                "of": "run-1",
            }
        )
        bad = await bridge.rerun(
            {
                "service": "score",
                "op_name": "scored",
                "inputs": {"call": {"call_id": "c3", "text": ""}},
                "of": "run-1",
            }
        )
        ghost = await bridge.rerun({"service": "score", "op_name": "nope", "inputs": {}})
        job = await bridge.rerun(
            {
                "job": "nightly",
                "op_name": "scored",
                "inputs": {"call": {"call_id": "j1", "text": "x y"}},
                "of": "job-run",
            }
        )
        return ok, bad, ghost, job

    ok, bad, ghost, job = asyncio.run(go())
    assert job["status"] == "ok" and job["outputs"] == {"result": {"call_id": "j1", "words": 2}}
    assert _store(root).get_run(job["trace_id"]).summary.metadata["job"] == "nightly"
    assert ok["status"] == "ok" and ok["outputs"] == {"result": {"call_id": "c3", "words": 4}}
    assert bad["status"] == "error" and bad["error"] == "scored: ValueError: empty text"
    assert ghost["status"] == "error" and "no op 'nope'" in ghost["error"]
    run = _store(root).get_run(ok["trace_id"])
    assert (
        run.summary.metadata["toy"] == "rerun"
        and run.summary.metadata["rerun_of"] == "run-1"
        and run.summary.metadata["op"] == "scored"
    )
    # recorded as the graph records it: this input is fed from the door's
    # transient stream, so its value is summarised, never kept
    assert [n["op_name"] for n in run.nodes] == ["scored"] and "transient" in run.nodes[0][
        "inputs"
    ]["call"]
    assert _store(root).get_run(bad["trace_id"]).nodes[0]["status"] == "error"


def test_startup_hooks_run_once_however_many_sessions(project):
    name, root = project
    bridge, events = _bridge(root)

    async def go():
        for i in range(3):
            await bridge.handle(
                {
                    "op": "open",
                    "sid": f"s{i}",
                    "service": "score",
                    "send": [{"kind": "json", "value": {"call_id": f"c{i}", "text": "x"}}],
                    "end": True,
                }
            )
        await bridge.handle(
            {"op": "open", "sid": "chat", "service": "chat", "send": [], "end": True}
        )
        await _until(events, lambda e: e["t"] == "ended" and e["sid"] == "chat")
        await bridge.drain()

    asyncio.run(go())
    assert sys.modules[name].SEEN["startup"] == 1
    assert len([e for e in events if e["t"] == "ended"]) == 4


def test_toy_messages_for_any_item():
    assert toy_message("hi") == {"kind": "text", "text": "hi"}
    assert toy_message(b"\x00\x01") == {"kind": "bytes", "size": 2, "b64": "AAE="}
    assert toy_message({"a": [1]}) == {"kind": "json", "value": {"a": [1]}}
    assert toy_message({1, 2})["kind"] == "json"  # not JSON: shown as its repr
    assert PlayCodec().to_door({"kind": "bytes", "b64": "AAE="}) == b"\x00\x01"
    with pytest.raises(ValueError, match="text, json, bytes or audio"):
        TextPlayCodec().to_door({"kind": "video"})
    assert JsonPlayCodec.toys == ("form",) and TextPlayCodec.toys == ("chat", "form")


def test_service_declares_its_playground_codec():
    spec = Service(
        "door", Listener(kind="memory"), graph="m:g", max_inflight=2, playground="m:PlayCodec"
    )
    assert spec.options["playground"] == "m:PlayCodec"
    assert describe_service(spec)["playground"] == "m:PlayCodec"
    assert (
        describe_service(Service("h", Listener(kind="http", path="/h"), graph="m:g"))["playground"]
        is None
    )


def test_the_stdio_bridge_keeps_its_stream_clean(project):
    """The graph prints; the protocol stream must still be one JSON object
    per line, and the print must land on stderr."""
    name, root = project
    requests = [
        {"id": 1, "op": "describe"},
        {
            "op": "open",
            "sid": "a",
            "service": "score",
            "send": [{"kind": "json", "value": {"call_id": "c1", "text": "a b"}}],
            "end": True,
        },
    ]
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, time, threading\n"
            "from operonx.app.play import main\n"
            "sys.exit(main(['--root', '.']))",
        ],
        input="".join(json.dumps(r) + "\n" for r in requests),
        capture_output=True,
        text=True,
        timeout=60,
        cwd=root,
    )
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    events = [json.loads(ln) for ln in lines]  # every line is protocol
    kinds = [e["t"] for e in events]
    assert kinds[0] == "ready" and "doors" in kinds and "ended" in kinds, (proc.stdout, proc.stderr)
    assert next(e for e in events if e["t"] == "out")["msg"]["value"] == {
        "call_id": "c1",
        "words": 2,
    }
    assert "scoring c1" in proc.stderr and "scoring" not in proc.stdout


def test_a_session_whose_only_failure_is_a_record_is_an_error():
    """A structured LLM step that returned `error` leaves its node `ok`;
    the run's record (`trace.errors`, C12) still makes the session fail,
    and names the cause."""
    from operonx.app.play import _status
    from operonx.core.workflow_trace import OpExecution, WorkflowTrace

    node = OpExecution(
        op_id="g.ex#main",
        op_name="ex",
        op_full_name="g.ex",
        ctx=("main",),
        start_time=1.0,
        end_time=1.1,
        inputs={},
        outputs={"error": "Parse error"},
    )
    trace = WorkflowTrace(
        trace_id="t",
        workflow_name="g",
        started_at=1.0,
        ended_at=1.1,
        nodes=[node],
        errors={
            "g.ex": {
                "type": "ParserError",
                "count": 1,
                "first_ctx": "main",
                "message": "ParserError: Parse error (json): x",
            }
        },
    )
    assert _status(trace) == ("error", "ex: ParserError: Parse error (json): x")
    trace.errors = {}
    assert _status(trace) == ("ok", None)


def test_an_op_that_heard_the_user_says_so_in_its_ops_event(project):
    """A voice toy writes down what the caller said as it is heard: the ops
    event of an execution whose output ``transcript`` is text carries it
    (stripped) as ``said``, and every event carries its wall-clock end; a
    recorded placeholder is not words."""
    import time

    name, root = project
    bridge, events = _bridge(root)
    t0 = time.time()

    async def go():
        await bridge.handle({"op": "open", "sid": "h1", "service": "hear"})
        await bridge.handle({"op": "send", "sid": "h1", "msg": {"kind": "text", "text": "hello"}})
        await _until(events, lambda e: e["t"] == "out")
        await bridge.handle({"op": "end", "sid": "h1"})
        return await _until(events, lambda e: e["t"] == "ended")

    asyncio.run(go())
    ops = [o for e in events if e["t"] == "ops" for o in e["ops"]]
    by = {o["op"]: o for o in ops}
    assert by["h"]["said"] == "heard hello"
    assert "said" not in by["p"] and "said" not in by["out"]
    assert all(t0 - 1 <= o["at"] <= time.time() + 1 for o in ops if "ms" in o)
