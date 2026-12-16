"""The ``speech`` block (``docs/V2_BLOCK_CONTRACTS.md``, ``speech``): ``SpeechOp`` with its three
verbs, each ``failed`` type it gives, and its default policies.

Its use (§10) is the call bot's STT call (educa-reminder-agent, ``src/call/stt/ops.py``,
``STTOp``): a KServe v2 model reached with the audio as one binary FP32 tensor, the text and the
noise classifier's embedding read back as binary tensors. The 1.57 request and parse are copied
below and run beside the block against one local KServe server: both read the same text and
the same embedding. Where 1.57 logs a failure and gives ``""``, the block fails with its type.

``vad`` keeps the stream's state in a session and is one hot block (§1.8): a stream of frames
goes in, one item comes out for each utterance, and ``stt`` reads each. The Silero model the
call bot ships (``models/silero_vad.onnx``) is read, never written, by the last test, which is
skipped when the call bot is not checked out beside this repository.
"""

from __future__ import annotations

import json
import struct
import textwrap
import wave
from pathlib import Path

import numpy as np
import pytest
from aiohttp import web

from operonx import END, PARENT, START, ExecOp, Session, graph, op
from operonx.cli.blocks import blocks
from operonx.core.ops import GraphOp
from operonx.core.registry import ResourceHub
from operonx.providers.ops.speech import SpeechOp
from operonx.providers.speech import SpeechConfig, SpeechType, VadState, create_speech
from operonx.providers.speech.backends import FakeSpeech, SileroVad

pytestmark = pytest.mark.unit

CALL_BOT = (
    Path(__file__).resolve().parents[4] / "educa-reminder-agent"
)  # a checkout beside this one
STREAM = Session("t5c_stream", "One audio stream: what the vad has heard.",
                 fields={"vad": VadState})  # fmt: skip


def _pcm(samples) -> bytes:
    return (np.clip(np.asarray(samples, dtype=np.float32), -1, 1) * 32767).astype("<i2").tobytes()


def _hub(tmp_path, yaml: str):
    (tmp_path / "resources.yaml").write_text(textwrap.dedent(yaml), encoding="utf-8")
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))


@pytest.fixture
def restore_hub():
    before = ResourceHub._instance
    try:
        yield
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


async def _run(g, errors="raise", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


# ─── the contract: ports by verb, policies ──────────────────────────────


def test_the_ports_by_verb():
    with GraphOp(name="g"):
        heard = SpeechOp.of(resource="speech:stt", verb="stt", audio=b"")
        said = SpeechOp.of(resource="tts", verb="tts", text="xin chào")
        found = SpeechOp.of(resource="speech:vad", verb="vad", session=STREAM, frame=b"")
    assert (heard.kind, heard.type, heard.verb, heard.resource) == (
        "speech", "speech", "stt", "speech:stt",
    )  # fmt: skip
    assert (list(heard.inputs), list(heard.outputs)) == (
        ["audio", "language"], ["text", "segments", "embedding"],
    )  # fmt: skip
    assert (list(said.inputs), list(said.outputs)) == (["text", "voice"], ["audio"])
    assert (list(found.inputs), list(found.outputs)) == (
        ["frame", "session"], ["utterance", "start", "end"],
    )  # fmt: skip
    assert found.inputs["session"].value is STREAM._ref  # by reference, as SCRATCH[...] is
    for n in (heard, said, found):
        assert all(p.description for p in [*n.inputs.values(), *n.outputs.values()])
        assert n.bound == "io"
        assert n._policy is None and not n._retry_off  # no retry of its own: the run's
    assert heard.specific_metadata == {"resource": "speech:stt", "verb": "stt"}


def test_the_verbs_and_their_session():
    with GraphOp(name="g"):
        with pytest.raises(ValueError, match="stt, tts, vad"):
            SpeechOp.of(resource="speech:x", verb="listen")
        with pytest.raises(TypeError, match="session=CALL"):
            SpeechOp.of(resource="speech:x", verb="vad", frame=b"")
        with pytest.raises(TypeError, match="for vad"):
            SpeechOp.of(resource="speech:x", verb="stt", session=STREAM, audio=b"")
        with pytest.raises(ValueError, match="cache= is for stt"):
            SpeechOp.of(resource="speech:x", verb="tts", text="a", cache=True)
        SpeechOp.of(resource="speech:x", verb="stt", audio=b"", cache=True)  # stt may be


def test_the_config_and_the_backends():
    assert SpeechConfig().api_type is SpeechType.KSERVE
    assert isinstance(create_speech(SpeechConfig(api_type="fake")), FakeSpeech)
    with pytest.raises(ValueError, match="16 kHz"):
        create_speech(SpeechConfig(api_type="onnx", sample_rate=8000))
    kserve = create_speech(SpeechConfig(api_type="kserve"))
    with pytest.raises(NotImplementedError, match="tts"):
        import asyncio

        asyncio.run(kserve.tts("a"))


def test_the_speech_kind_is_built_and_lists_its_class():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "speech"]
    assert kind["status"] == "built"
    assert (kind["resource_category"], kind["verbs"]) == ("speech", ["stt", "tts", "vad"])
    assert [c["name"] for c in kind["classes"]] == ["operonx.providers.ops.speech.SpeechOp"]
    ports = kind["classes"][0]["ports"]  # by verb
    assert list(ports) == kind["verbs"]
    assert [p["name"] for p in ports["stt"]["in"]][0] == "audio"


# ─── the fake backend: each failure type on the error edge ──────────────

FAILURES = [("timeout", "timeout"), ("transport", "transport")]


@pytest.mark.parametrize("error,expected", FAILURES + [(None, "invalid")])
async def test_each_failure_type_on_the_error_edge(tmp_path, restore_hub, error, expected):
    _hub(
        tmp_path,
        f"""
        speech:t5c_fake:
          api_type: fake
          script: [{{error: {error or "none"}, text: "a"}}]
    """,
    )
    seen = []

    @op
    def handler(failed: dict = None):
        seen.append(failed)
        return {"ok": True}

    @graph
    def g(audio: bytes):
        heard = SpeechOp.of(resource="speech:t5c_fake", verb="stt", audio=audio)
        heard.on_error(handler())
        START >> heard >> END

    await _run(g, audio=b"\x01" if error is None else b"\x01\x00")  # an odd length: not PCM
    assert [(f["type"], f["kind"], f["block"]) for f in seen] == [(expected, "speech", "heard")]


async def test_tts_and_stt_on_the_fake(tmp_path, restore_hub):
    _hub(
        tmp_path,
        """
        speech:t5c_fake:
          api_type: fake
          script: [{text: "da vang", audio: "PCM", segments: [{start: 0, end: 1, text: "da vang"}]}]
    """,
    )

    @graph
    def g(text: str):
        said = SpeechOp.of(resource="speech:t5c_fake", verb="tts", text=text, voice="ngoc")
        heard = SpeechOp.of(resource="speech:t5c_fake", verb="stt", audio=b"\x00\x01")
        said["audio"] >> PARENT["audio"]
        heard["text"] >> PARENT["text"]
        heard["segments"] >> PARENT["segments"]
        START >> said >> heard >> END

    out = await _run(g, text="xin chào")
    assert (out["audio"], out["text"]) == (b"PCM", "da vang")
    assert out["segments"] == [{"start": 0, "end": 1, "text": "da vang"}]
    calls = ResourceHub.instance().get("speech:t5c_fake").calls
    assert [(c["verb"], c.get("text"), c.get("voice")) for c in calls] == [
        ("tts", "xin chào", "ngoc"), ("stt", None, None),
    ]  # fmt: skip


# ─── the use: the call bot's STT call, 1.57 beside the block ────────────

TEXT_NAME, EMB_NAME, AUDIO_NAME = "TRANSCRIPT", "EMBEDDING", "AUDIO_SIGNAL"
SEEN: list = []


def _kserve_answer(samples: np.ndarray, binary: bool) -> web.Response:
    """What the gateway answers: the transcript names the samples it got; the embedding is
    [1, 4, 3] (the call bot's is [1, 512, T])."""
    text = f"nghe {samples.size} mẫu, đỉnh {float(np.abs(samples).max()):.2f}".encode()
    emb = np.arange(12, dtype="<f4").reshape(1, 4, 3) / 10
    if not binary:
        body = json.dumps({"outputs": [
            {"name": TEXT_NAME, "datatype": "BYTES", "shape": [1], "data": [text.decode()]},
            {"name": EMB_NAME, "datatype": "FP32", "shape": [1, 4, 3],
             "data": emb.reshape(-1).tolist()},
        ]}).encode()  # fmt: skip
        return web.Response(body=body, content_type="application/json")
    tbytes = struct.pack("<I", len(text)) + text
    ebytes = emb.tobytes()
    head = json.dumps({"outputs": [
        {"name": TEXT_NAME, "datatype": "BYTES", "shape": [1],
         "parameters": {"binary_data_size": len(tbytes)}},
        {"name": EMB_NAME, "datatype": "FP32", "shape": [1, 4, 3],
         "parameters": {"binary_data_size": len(ebytes)}},
    ]}).encode()  # fmt: skip
    return web.Response(
        body=head + tbytes + ebytes,
        headers={"inference-header-content-length": str(len(head)),
                 "content-type": "application/octet-stream"},
    )  # fmt: skip


async def _gateway(request: web.Request) -> web.Response:
    """A KServe v2 gateway: ``/v2/models/fastconformer_asr/infer`` reads the binary request;
    the model ``json`` answers plain JSON; ``status_<n>`` answers ``n``; ``slow`` takes a
    second; ``drop`` closes with no answer; ``garbled`` answers what is not an inference."""
    import asyncio

    model = request.match_info["model"]
    body = await request.read()
    SEEN.append((request.path, request.headers.get("x-api-key"), request.content_type))
    if model.startswith("status_"):
        return web.Response(status=int(model.split("_")[1]), text="no")
    if model == "slow":
        await asyncio.sleep(1.0)
    if model == "drop":  # the connection closed with no answer
        request.transport.close()
        return web.Response()
    if model == "garbled":
        return web.Response(body=b"\x00\x01 not kserve", content_type="application/octet-stream")
    size = int(request.headers["inference-header-content-length"])
    head = json.loads(body[:size])
    (audio,) = head["inputs"]
    assert (audio["name"], audio["datatype"]) == (AUDIO_NAME, "FP32")
    assert [o["name"] for o in head["outputs"]] == [TEXT_NAME, EMB_NAME]
    samples = np.frombuffer(body[size:], dtype="<f4")
    assert samples.size == audio["shape"][1] == audio["parameters"]["binary_data_size"] // 4
    return _kserve_answer(samples, binary=model != "json")


@pytest.fixture
async def gateway():
    app = web.Application()
    app.router.add_post("/v2/models/{model}/infer", _gateway)
    app.router.add_post("/v2/models/{model}/versions/{version}/infer", _gateway)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    SEEN.clear()
    try:
        yield f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    finally:
        await runner.cleanup()


async def stt_157(url: str, model: str, api_key: str, speech_audio: bytes) -> dict:
    """The call bot's ``STTOp._process`` (1.57), copied: the request and the parse; the
    endpoint lookup and logging dropped, the client made here."""
    import httpx

    audio = np.frombuffer(speech_audio, dtype="<i2").astype(np.float32) / 32768.0
    if audio.size == 0:
        return {"transcript": "", "embedding": None}
    raw = np.ascontiguousarray(audio, dtype="<f4").tobytes()
    req_outputs = [{"name": TEXT_NAME, "parameters": {"binary_data": True}},
                   {"name": EMB_NAME, "parameters": {"binary_data": True}}]  # fmt: skip
    header = json.dumps({
        "inputs": [{"name": AUDIO_NAME, "shape": [1, int(audio.size)], "datatype": "FP32",
                    "parameters": {"binary_data_size": len(raw)}}],
        "outputs": req_outputs,
    }).encode()  # fmt: skip
    try:
        async with httpx.AsyncClient(timeout=0.3) as client:
            resp = await client.post(
                f"{url}/v2/models/{model}/infer", content=header + raw,
                headers={"x-api-key": api_key, "content-type": "application/octet-stream",
                         "inference-header-content-length": str(len(header))},
            )  # fmt: skip
    except Exception:
        return {"transcript": "", "embedding": None}
    if resp.status_code != 200:
        return {"transcript": "", "embedding": None}
    try:
        ihl = int(resp.headers.get("inference-header-content-length", 0))
        return _parse_binary_response_157(resp.content, ihl)
    except Exception:
        return {"transcript": "", "embedding": None}


def _parse_binary_response_157(content: bytes, header_len: int) -> dict:
    hdr = json.loads(content[:header_len]) if header_len else json.loads(content)
    out = {"transcript": "", "embedding": None}
    offset = header_len
    for o in hdr.get("outputs", []):
        size = int((o.get("parameters") or {}).get("binary_data_size") or 0)
        chunk = content[offset : offset + size]
        offset += size
        if o.get("name") == TEXT_NAME:
            if size >= 4:
                (n,) = struct.unpack_from("<I", chunk, 0)
                out["transcript"] = chunk[4 : 4 + n].decode("utf-8", errors="replace").strip()
            else:
                data = o.get("data") or [""]
                out["transcript"] = str(data[0]).strip()
        elif o.get("name") == EMB_NAME:
            if size:
                out["embedding"] = np.squeeze(np.frombuffer(chunk, dtype="<f4").reshape(o["shape"]))
            elif o.get("data") and o.get("shape"):
                arr = np.asarray(o["data"], dtype=np.float32).reshape(o["shape"])
                out["embedding"] = np.squeeze(arr)
    return out


def _stt_resources(tmp_path, url):
    _hub(
        tmp_path,
        f"""
        speech:t5c_stt:
          api_type: kserve
          base_url: {url}
          model: fastconformer_asr
          headers: {{X-Api-Key: the-key}}
          timeout: 0.3
        speech:t5c_json:
          api_type: kserve
          base_url: {url}
          model: json
        speech:t5c_versioned:
          api_type: kserve
          base_url: {url}
          model: fastconformer_asr
          version: "2"
    """,
    )


@graph
def transcribe(speech_audio: bytes, which: str):
    heard = SpeechOp.of(resource=which, verb="stt", audio=speech_audio)
    heard["text"] >> PARENT["transcript"]
    heard["embedding"] >> PARENT["embedding"]
    START >> heard >> END


UTTERANCE = _pcm(0.5 * np.sin(np.linspace(0, 400, 8000)))  # half a second at 16 kHz


@pytest.mark.parametrize("which", ["speech:t5c_stt", "speech:t5c_json", "speech:t5c_versioned"])
async def test_the_call_bot_s_stt_call_reads_as_1_57_did(tmp_path, restore_hub, gateway, which):
    _stt_resources(tmp_path, gateway)
    model = "json" if which == "speech:t5c_json" else "fastconformer_asr"
    then = await stt_157(gateway, model, "the-key", UTTERANCE)
    now = await _run(transcribe, speech_audio=UTTERANCE, which=which)
    assert now["transcript"] == then["transcript"] == "nghe 8000 mẫu, đỉnh 0.50"
    assert now["embedding"].shape == then["embedding"].shape == (4, 3)  # squeezed, as 1.57
    assert np.array_equal(now["embedding"], then["embedding"])
    path, key, kind = SEEN[-1]
    assert (key, kind) == ("the-key" if which == "speech:t5c_stt" else None,
                           "application/octet-stream")  # fmt: skip
    assert path.endswith("/versions/2/infer") == (which == "speech:t5c_versioned")


async def test_nothing_said_is_not_sent(tmp_path, restore_hub, gateway):
    _stt_resources(tmp_path, gateway)
    now = await _run(transcribe, speech_audio=b"", which="speech:t5c_stt")
    assert (now["transcript"], now["embedding"]) == ("", None)
    assert await stt_157(gateway, "fastconformer_asr", "k", b"") == {
        "transcript": "", "embedding": None,
    }  # fmt: skip
    assert SEEN == []


GATEWAY_FAILURES = [
    ("status_401", "denied"), ("status_429", "limit"), ("status_503", "transport"),
    ("slow", "timeout"), ("garbled", "invalid"), ("drop", "transport"),
]  # fmt: skip


@pytest.mark.parametrize("model,expected", GATEWAY_FAILURES, ids=[m for m, _ in GATEWAY_FAILURES])
async def test_where_1_57_heard_nothing_the_block_fails_with_its_type(
    tmp_path, restore_hub, gateway, model, expected
):
    _hub(
        tmp_path,
        f"""
        speech:t5c_bad:
          api_type: kserve
          base_url: {gateway}
          model: {model}
          timeout: 0.3
    """,
    )
    then = await stt_157(gateway, model, "k", UTTERANCE)
    assert (then["transcript"], then["embedding"]) == ("", None)  # 1.57: as if nothing was said
    out = await _run(transcribe, errors="record", speech_audio=UTTERANCE, which="speech:t5c_bad")
    assert [e["failed"] for e in out["$errors"].values()] == [expected]


# ─── vad: a stream in, one item for each utterance, stt on each ─────────


@op
def packets(chunks: list):
    for c in chunks:
        yield {"frame": c}


@graph
def listen(chunks: list, vad: str, stt: str):
    p = packets(chunks=chunks)
    turn = SpeechOp.of(resource=vad, verb="vad", session=STREAM, frame=p["frame"], transient=True)
    heard = SpeechOp.of(resource=stt, verb="stt", audio=turn["utterance"])
    turn["start"] >> PARENT["start"]
    turn["end"] >> PARENT["end"]
    heard["text"] >> PARENT["text"]
    START >> p >> turn >> heard >> END


def _flat(value):
    if isinstance(value, list):
        return [x for v in value for x in _flat(v)]
    return [] if value is None else [value]


async def test_vad_gives_one_item_per_utterance_and_stt_reads_each(tmp_path, restore_hub):
    _hub(
        tmp_path,
        """
        speech:t5c_vad:
          api_type: fake
        speech:t5c_ear:
          api_type: fake
          script: [{text: "mot"}, {text: "hai"}]
    """,
    )
    loud, quiet = b"\x10\x00" * 160, b"\x00\x00" * 160  # 10 ms packets at 16 kHz
    chunks = [quiet, loud, loud, quiet, quiet, loud, quiet]
    out = await _run(listen, chunks=chunks, vad="speech:t5c_vad", stt="speech:t5c_ear")
    assert (_flat(out["start"]), _flat(out["end"]), _flat(out["text"])) == (
        [10, 50], [30, 60], ["mot", "hai"],
    )  # fmt: skip
    ear = ResourceHub.instance().get("speech:t5c_ear").calls
    assert [c["audio"] for c in ear] == [loud * 2, loud]  # each utterance, whole
    built = listen(chunks=[], vad="x", stt="y")
    assert built._ops["turn"].transient  # hot (§1.8): nothing put between it and the stream


async def test_each_run_has_its_own_stream_state(tmp_path, restore_hub):
    _hub(
        tmp_path,
        """
        speech:t5c_vad:
          api_type: fake
        speech:t5c_ear:
          api_type: fake
          script: [{text: "a"}]
    """,
    )
    loud, quiet = b"\x10\x00" * 160, b"\x00\x00" * 160
    first = await _run(listen, chunks=[loud, loud], vad="speech:t5c_vad", stt="speech:t5c_ear")
    second = await _run(listen, chunks=[quiet], vad="speech:t5c_vad", stt="speech:t5c_ear")
    # the first run's utterance never ended; the second run does not inherit it
    assert (_flat(first.get("start")), _flat(second.get("start"))) == ([], [])


def test_the_vad_needs_one_vad_state_in_its_session():
    from operonx.providers.ops.speech import _vad_state

    with pytest.raises(TypeError, match="one VadState"):
        _vad_state(type("Live", (), {})(), "turn")


class _ScriptedSilero(SileroVad):
    """The Silero state machine with the model's answer scripted: a frame whose first sample is
    not zero is speech (0.9), else silence (0.1)."""

    def probability(self, samples, state):
        return 0.9 if samples[0] != 0 else 0.1


def test_the_silero_state_machine():
    vad = _ScriptedSilero(SpeechConfig(api_type="onnx", min_silence_ms=100, min_speech_ms=100))
    state = VadState()
    frame = 512 * 2
    speech, silence = b"\x10\x00" * 512, b"\x00\x00" * 512
    stream = silence + speech * 4 + silence * 5 + speech + silence * 5  # 32 ms frames
    ended = []
    for at in range(0, len(stream), 320 * 2):  # 20 ms packets, not frame-aligned
        got = vad.vad(stream[at : at + 640], state)
        if got:
            ended.append(got)
    # frames 1-4 are speech; the silence is counted from the end of the first silent frame
    # (Silero's own VADIterator, the call bot's too), so the utterance ends there
    (first,) = ended  # the second, 64 ms, is shorter than min_speech_ms: dropped
    assert (first["start"], first["end"]) == (32, 192)
    assert first["utterance"] == speech * 4 + silence
    assert len(state.pending) < frame


def test_silero_ends_an_utterance_at_max_speech():
    vad = _ScriptedSilero(SpeechConfig(api_type="onnx", max_speech_ms=320))
    state = VadState()
    got = vad.vad(b"\x10\x00" * 512 * 12, state)
    assert (got["start"], got["end"]) == (0, 320)


@pytest.mark.skipif(not (CALL_BOT / "models" / "silero_vad.onnx").exists(),
                    reason="the call bot's Silero model is not on this machine")  # fmt: skip
def test_the_call_bot_s_silero_model_finds_the_one_utterance_of_a_recording():
    pytest.importorskip("onnxruntime")
    with wave.open(str(CALL_BOT / "tests" / "call" / "audio" / "03_confirm.wav"), "rb") as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (8000, 1, 2)
        at_8k = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32)
    at_16k = np.interp(np.arange(at_8k.size * 2) / 2, np.arange(at_8k.size), at_8k)
    pad = np.zeros(16000, dtype=np.float32)
    pcm = np.concatenate([pad, at_16k, pad]).astype("<i2").tobytes()
    vad = create_speech(SpeechConfig(api_type="onnx",
                                     model_path=str(CALL_BOT / "models" / "silero_vad.onnx")))  # fmt: skip
    state, ended = VadState(), []
    for at in range(0, len(pcm), 640):  # 20 ms packets, as the call bot's
        got = vad.vad(pcm[at : at + 640], state)
        if got:
            ended.append(got)
    assert len(ended) == 1
    (said,) = ended
    assert 900 <= said["start"] <= 1300 and said["end"] <= 1000 + 4644 * 1000 // 8000 + 600


@pytest.mark.parametrize("given, verify", [({}, True), ({"verify_ssl": False}, False)])
async def test_verify_ssl_reaches_the_speech_client_and_checks_by_default(
    monkeypatch, given, verify
):
    """``verify_ssl`` on a ``speech:`` resource, as on ``http:`` and ``auth:``."""
    made = []

    class Client:
        def __init__(self, **kwargs):
            made.append(kwargs)

    monkeypatch.setattr("httpx.AsyncClient", Client)
    config = SpeechConfig(api_type=SpeechType.KSERVE, base_url="https://asr.internal",
                          model="asr", **given)  # fmt: skip
    create_speech(config)._client()
    assert made == [{"timeout": 30.0, "verify": verify}]


@pytest.mark.parametrize("ask", [True, False])
async def test_ask_embedding_false_asks_the_model_for_the_text_alone(monkeypatch, ask):
    """The call bot's ``STT_NEED_EMBEDDING=false``: the request lists the text output only."""
    sent = []

    class Answer:
        headers = {}
        content = json.dumps({"outputs": [
            {"name": TEXT_NAME, "datatype": "BYTES", "shape": [1], "data": ["vâng"]},
        ]}).encode()  # fmt: skip

        def raise_for_status(self):
            return None

    class Client:
        def __init__(self, **kwargs):
            pass

        async def post(self, url, content=b"", headers=None):
            sent.append((content, headers))
            return Answer()

    monkeypatch.setattr("httpx.AsyncClient", Client)
    config = SpeechConfig(api_type=SpeechType.KSERVE, base_url="https://asr.internal",
                          model="asr", ask_embedding=ask)  # fmt: skip
    heard = await create_speech(config).stt(UTTERANCE)
    body, headers = sent[0]
    head = json.loads(body[: int(headers["inference-header-content-length"])])
    assert [o["name"] for o in head["outputs"]] == ([TEXT_NAME, EMB_NAME] if ask else [TEXT_NAME])
    assert (heard["text"], heard["embedding"]) == ("vâng", None)


@pytest.mark.parametrize(
    "embedding",
    [
        {"name": EMB_NAME, "datatype": "FP32", "shape": [1, 4, 3], "data": [0.5] * 5},
        {"name": EMB_NAME, "datatype": "FP32", "data": [0.5] * 5},
        {"name": EMB_NAME, "datatype": "FP32", "shape": "x", "data": [0.5]},
    ],
    ids=["five-for-twelve", "no-shape", "shape-not-a-shape"],
)
async def test_a_badly_shaped_embedding_is_none_and_the_transcript_is_kept(
    monkeypatch, caplog, embedding
):
    """A model that answers an embedding its shape does not hold: a warning, ``None``, and the
    text, as when it gives none (V2_SYSTEM_PLAN.md §13.2 G)."""

    class Answer:
        headers = {}
        content = json.dumps({"outputs": [
            {"name": TEXT_NAME, "datatype": "BYTES", "shape": [1], "data": ["vâng"]},
            embedding,
        ]}).encode()  # fmt: skip

        def raise_for_status(self):
            return None

    class Client:
        def __init__(self, **kwargs):
            pass

        async def post(self, url, content=b"", headers=None):
            return Answer()

    monkeypatch.setattr("httpx.AsyncClient", Client)
    config = SpeechConfig(api_type=SpeechType.KSERVE, base_url="https://asr.internal", model="asr")
    with caplog.at_level("WARNING"):
        heard = await create_speech(config).stt(UTTERANCE)
    assert (heard["text"], heard["embedding"]) == ("vâng", None)
    if "shape" in embedding:
        assert "the transcript is kept" in caplog.text


async def test_keepalive_reaches_the_speech_client(monkeypatch):
    made = []

    class Client:
        def __init__(self, **kwargs):
            made.append(kwargs)

    monkeypatch.setattr("httpx.AsyncClient", Client)
    config = SpeechConfig(api_type=SpeechType.KSERVE, base_url="https://asr.internal",
                          model="asr", keepalive=50)  # fmt: skip
    create_speech(config)._client()
    limits = made[0]["limits"]
    assert (limits.max_connections, limits.max_keepalive_connections) == (100, 50)

async def test_float_samples_are_sent_as_they_are(monkeypatch):
    """The call bot scales its PCM by 32767: it hands the kserve backend its float samples."""
    sent = []

    class Answer:
        headers = {}
        content = json.dumps({"outputs": []}).encode()

        def raise_for_status(self):
            return None

    class Client:
        def __init__(self, **kwargs):
            pass

        async def post(self, url, content=b"", headers=None):
            sent.append((content, headers))
            return Answer()

    monkeypatch.setattr("httpx.AsyncClient", Client)
    samples = (np.arange(-4, 4, dtype=np.float32) / 32767.0)
    config = SpeechConfig(api_type=SpeechType.KSERVE, base_url="https://asr.internal", model="asr")
    await create_speech(config).stt(samples)
    body, headers = sent[0]
    n = int(headers["inference-header-content-length"])
    assert body[n:] == samples.astype("<f4").tobytes()
    assert json.loads(body[:n])["inputs"][0]["shape"] == [1, 8]

