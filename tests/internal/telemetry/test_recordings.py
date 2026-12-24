"""Clips and recordings: a trace names a part of a long recording, and the
part is read back from it.

* a ``Clip`` an op returns is the same ``$clip`` reference in every store,
  and no audio is kept for it;
* ``save`` writes blobs before the index, raises on any failure, and may be
  called again; ``read`` gives a part's exact samples, or says which of
  "no recording", "no such part" and "damaged" it is;
* ClickHouse: one new table at schema version 8, expiry by the run store's
  rule, and ``prune_media`` keeps what a recording needs.

The ClickHouse here is a fake; the ``live`` tests need a throwaway server
(``_clickhouse.py``) and skip without one.
"""

from __future__ import annotations

import asyncio
import io
import json
import time
import wave

import numpy as np
import pytest

from operonx.core import END, PARENT, START, Clip, ExecOp, graph, op
from operonx.core.media_store import LocalMediaStore
from operonx.core.recording_store import (
    LocalRecordingStore,
    Part,
    PartNotFound,
    Recording,
    RecordingCorrupt,
    RecordingNotFound,
)
from operonx.durable import codec
from operonx.telemetry.consumers.langfuse import LangfuseConsumer
from operonx.telemetry.media import json_default, offload_to_store
from operonx.telemetry.runs.clickhouse import FOREVER, RECORDING_COLUMNS, ClickHouseRunStore
from tests.internal.telemetry._clickhouse import open_store
from tests.internal.telemetry._stores import open_backend
from tests.internal.telemetry.test_clickhouse_store import FakeClient, _ddl_columns, _Result
from tests.internal.telemetry.test_langfuse_consumer import FakeLangfuseClient

sf = pytest.importorskip("soundfile")

DAY = 86400.0
RATE = 8000
REF = {"$clip": "call-1", "part": "turn-1", "mime": "audio/wav", "duration_s": 1.5}


def samples(seconds=4.0, channels=2, bits=16, seed=0):
    top = 1 << (bits - 1)
    shape = (int(seconds * RATE), channels)
    x = np.random.default_rng(seed).integers(-top, top, shape, dtype=np.int64)
    return x.astype(np.int16) if bits == 16 else (x << (32 - bits)).astype(np.int32)


def encode(x, fmt="FLAC", bits=16):
    buf = io.BytesIO()
    sf.write(buf, x, RATE, format=fmt, subtype=f"PCM_{bits}")
    return buf.getvalue()


def pcm(wav_bytes):
    """A WAV's ``(channels, sample width, rate, frames)``, read by the stdlib."""
    with wave.open(io.BytesIO(wav_bytes)) as w:
        return w.getnchannels(), w.getsampwidth(), w.getframerate(), w.readframes(w.getnframes())


class Tables(FakeClient):
    """The fake client, answering for ``media`` and ``recordings`` as their
    engines do: the longest-lived blob, the newest recording."""

    fail_table = None

    def insert(self, table, rows, column_names=None, settings=None):
        if self.fail_table and table.endswith(self.fail_table):
            raise ConnectionError(f"{table} is down")
        super().insert(table, rows, column_names, settings)

    def rows(self, table):
        return [r for t, _, rows, _ in self.inserts if t == f"ox.{table}" for r in rows]

    def recordings(self):
        return {r[0]: r for r in self.rows("recordings")}

    def query(self, sql, parameters=None, column_formats=None):
        media = self.media_rows()
        if "max(expires_at)" in sql:
            return _Result([[max((r[4] for r in media if r[0] == parameters["s"]), default=0)]])
        if "SELECT sha, toFloat64(max(created))" in sql:
            return _Result([[sha, 0.0] for sha in dict.fromkeys(r[0] for r in media)])
        if "arrayJoin(blobs)" in sql:
            return _Result([[b] for r in self.recordings().values() for b in r[2]])
        if "FROM ox.recordings FINAL WHERE recording_id" in sql:
            r = self.recordings().get(parameters["r"])
            return _Result([[r[1], r[3]]] if r else [])
        return super().query(sql, parameters, column_formats)


def ch(tmp_path, client=None, **kw):
    kw.setdefault("media", "clickhouse")
    return ClickHouseRunStore(
        database="ox", media_dir=tmp_path / "blobs", client=client or Tables(), live=False, **kw
    )


@pytest.fixture(params=["local", "clickhouse", "clickhouse, local media"])
def store(request, tmp_path):
    if request.param == "local":
        return LocalRecordingStore(LocalMediaStore(tmp_path / "blobs"))
    run_store = ch(tmp_path, media="local" if "local" in request.param else "clickhouse")
    request.addfinalizer(run_store.close)
    return run_store.recordings


# ── the marker ──────────────────────────────────────────────────────────


def test_a_clip_is_names_only():
    clip = Clip("call-1", "turn-1", duration_s=1.5)
    assert clip.ref() == REF and Clip.from_ref(REF) == clip
    assert "duration_s" not in Clip("call-1", "turn-1").ref()
    assert codec.loads(codec.dumps(clip)) == clip  # a durable run journals it
    for bad in (("", "a"), ("a", ""), (None, "a")):
        with pytest.raises(ValueError, match="non-empty"):
            Clip(*bad)


def test_the_store_walks_write_the_reference_and_no_blob(tmp_path):
    media = LocalMediaStore(tmp_path)
    value = {"a": [Clip("call-1", "turn-1", duration_s=1.5)]}
    assert offload_to_store(value, media) == {"a": [REF]}
    assert json.loads(json.dumps(value, default=json_default(media))) == {"a": [REF]}
    assert list(media.keys()) == []


# ── in a trace ──────────────────────────────────────────────────────────

SEEN = []


@op
def hear():
    return {"heard": Clip("call-1", "turn-1", duration_s=1.5), "log": [Clip("call-1", "turn-1")]}


@op
def note(heard: Clip = None):
    SEEN.append(heard)
    return {"ok": True}


@graph
def call_flow():
    h = hear()
    n = note(heard=h["heard"])
    h["heard"] >> PARENT["heard"]
    START >> h >> n >> END


def _run(trace):
    async def go():
        handle = ExecOp(call_flow, trace=trace).start(inputs={}, trace_id="t-clip")
        await handle.result()
        return handle.trace

    return asyncio.run(go())


@pytest.mark.parametrize("kind", ["files", "sqlite", "mongo", "clickhouse"])
def test_every_run_store_keeps_the_same_reference(kind, request, tmp_path):
    if kind != "clickhouse":
        run_store = open_backend(kind, request, tmp_path)
        run_store.put_trace(_run([]))
        rec = run_store.get_run("t-clip")
        nodes, output = rec.nodes, rec.summary.output
    else:
        client = Tables()
        run_store = ch(tmp_path, client)
        run_store.put_trace(_run([]))
        from operonx.telemetry.runs.clickhouse import NODE_COLUMNS, RUN_COLUMNS

        nodes = [dict(zip(NODE_COLUMNS, r)) for r in client.rows("nodes")]
        for n in nodes:
            n["inputs"], n["outputs"] = (json.loads(n[k] or "null") for k in ("inputs", "outputs"))
        output = dict(zip(RUN_COLUMNS, client.rows("runs")[0]))["output"]
        assert client.media_rows() == []
    run_store.close()
    by = {n["op_name"]: n for n in nodes}
    assert by["h"]["outputs"]["heard"] == REF
    assert by["h"]["outputs"]["log"] == [{k: v for k, v in REF.items() if k != "duration_s"}]
    assert by["n"]["inputs"]["heard"] == REF
    assert "[clip turn-1 of call-1 1.5 s]" in output
    assert SEEN[-1] == Clip("call-1", "turn-1", duration_s=1.5)  # the op got the marker


def test_the_local_view_and_langfuse_take_a_clip(tmp_path):
    trace = _run([])
    files = open_backend("files", None, tmp_path)
    files.put_trace(trace)
    (view,) = (tmp_path / "runs").rglob("view.txt")
    assert "clip turn-1 of call-1" in view.read_text(encoding="utf-8")
    fake = FakeLangfuseClient()
    LangfuseConsumer(config={"client": fake, "media_dir": str(tmp_path / "lf")}).consume(trace)
    assert json.dumps(REF) in json.dumps(fake.calls)


# ── save and read ───────────────────────────────────────────────────────


@pytest.mark.parametrize("bits", [16, 24])
@pytest.mark.parametrize("fmt", ["FLAC", "WAV"])
def test_a_part_reads_back_sample_for_sample(store, fmt, bits):
    x = samples(bits=bits)
    store.save(
        "call-1",
        encode(x, fmt, bits),
        {
            "turn-1": Part(0, [(0, 8000), (12345, 4001)]),
            "reply-1": Part(1, [(31999, 1)]),
            "whole": Part(1, [(0, len(x))]),
        },
    )
    for name, want in {
        "turn-1": np.concatenate([x[0:8000, 0], x[12345:16346, 0]]),
        "reply-1": x[31999:, 1],
        "whole": x[:, 1],
    }.items():
        channels, width, rate, frames = pcm(store.read("call-1", name))
        assert (channels, width, rate) == (1, bits // 8, RATE)
        if bits == 24:
            want = (want >> 8).astype("<i4").view(np.uint8).reshape(-1, 4)[:, :3]
        assert frames == want.tobytes()


def test_a_part_kept_whole_is_its_own_audio(store):
    own = samples(1.0, channels=1, seed=3)
    rec = store.save("call-1", encode(samples()), {"reply": encode(own, "WAV")})
    assert rec.parts["reply"].sha and rec.parts["reply"].sha != rec.sha
    assert pcm(store.read("call-1", "reply"))[3] == own.tobytes()
    # a blob already kept can be named by its sha
    store.save("call-2", encode(samples()), {"same": Part(sha=rec.parts["reply"].sha)})
    assert store.read("call-2", "same") == store.read("call-1", "reply")


def test_a_blob_named_by_its_sha_lives_as_long_as_the_recording(tmp_path):
    client = Tables()
    store = ch(tmp_path, client, ttl_days=30)
    own = encode(samples(1.0), "WAV")
    sha = store.media.keep(own, None, int(time.time() + 5 * DAY))  # a run's, soon gone
    store.recordings.save("call-1", encode(samples()), {"own": Part(sha=sha)})
    assert max(r[4] for r in client.media_rows() if r[0] == sha) > time.time() + 29 * DAY
    store.close()


def _streamed(flac):
    """The same FLAC as an encoder writing to a pipe leaves it: no length."""
    b = bytearray(flac)
    v = int.from_bytes(b[18:26], "big") & ~((1 << 36) - 1)
    b[18:26] = v.to_bytes(8, "big")
    return bytes(b)


def test_a_flac_that_does_not_say_its_length_reads_the_same(store):
    x = samples()
    own = samples(1.0, channels=1, seed=3)
    parts = {
        "a": Part(1, [(100, 900)]),
        "end": Part(0, [(31000, 1000)]),
        "own": _streamed(encode(own)),
        "past": Part(0, [(0, 32001)]),
    }
    store.save("call-1", _streamed(encode(x)), parts)
    assert pcm(store.read("call-1", "a"))[3] == x[100:1000, 1].tobytes()
    assert pcm(store.read("call-1", "end"))[3] == x[31000:, 0].tobytes()
    assert pcm(store.read("call-1", "own"))[3] == own.tobytes()
    with pytest.raises(RecordingCorrupt, match="cut short"):  # it could not be checked on save
        store.read("call-1", "past")


def test_each_way_a_read_fails_says_which(store):
    with pytest.raises(RecordingNotFound, match="no recording 'call-1'") as e:
        store.read("call-1", "turn-1")
    assert (e.value.recording, e.value.part) == ("call-1", "turn-1")
    rec = store.save("call-1", encode(samples()), {"turn-1": Part(0, [(0, 10)])})
    with pytest.raises(PartNotFound, match="no part 'turn-9'"):
        store.read("call-1", "turn-9")
    # an index that does not fit its audio (written around save)
    store.put(Recording("bad", rec.sha, {"far": Part(0, [(32000, 5)]), "ch": Part(7, [(0, 5)])}))
    with pytest.raises(RecordingCorrupt, match="of 32000 samples"):
        store.read("bad", "far")
    with pytest.raises(RecordingCorrupt, match="channel 7 of 2"):
        store.read("bad", "ch")
    store.put(Recording("lost", "0" * 64, {"a": Part(0, [(0, 5)])}))
    with pytest.raises(RecordingCorrupt, match="blob 0+ is missing"):
        store.read("lost", "a")


def test_altered_audio_is_corrupt_not_silence(tmp_path):
    store = LocalRecordingStore(tmp_path)
    rec = store.save("call-1", encode(samples()), {"a": Part(0, [(20000, 100)])})
    path = store.media.path(rec.sha)
    path.write_bytes(path.read_bytes()[:-20000])
    with pytest.raises(RecordingCorrupt, match="altered"):
        store.read("call-1", "a")
    # one that was damaged before it was saved does not decode
    broken = bytearray(encode(samples()))
    broken[60000:70000] = bytes(10000)
    store.save("call-2", bytes(broken), {"a": Part(0, [(0, 32000)])})
    with pytest.raises(RecordingCorrupt):
        store.read("call-2", "a")


@pytest.mark.parametrize(
    "audio, parts, match",
    [
        (b"not audio", {}, "must be FLAC or WAV"),
        (None, {"a": Part(2, [(0, 1)])}, "channel 2 of 2"),
        (None, {"a": Part(0, [(31999, 2)])}, "ends at sample 32001 of 32000"),
        (None, {"a": b"\x00" * 100}, "part 'a': audio must be FLAC or WAV"),
        (None, {"a": Part(sha="0" * 64)}, "no blob"),
        (None, {"": Part(0, [(0, 1)])}, "non-empty"),
    ],
)
def test_save_checks_everything_before_writing(store, audio, parts, match):
    with pytest.raises(ValueError, match=match):
        store.save("call-1", audio or encode(samples()), parts)
    assert store.get("call-1") is None and list(store.media.keys()) == []


def test_parts_are_checked():
    for args in ((0, []), (None, [(0, 1)]), (0, [(0, 0)]), (0, [(-1, 5)]), (-1, [(0, 1)])):
        with pytest.raises(ValueError):
            Part(*args)
    with pytest.raises(ValueError, match="not both"):
        Part(0, ((0, 1),), "0" * 64)


def test_saving_again_keeps_one_copy_and_the_newest_index_wins(store):
    flac = encode(samples())
    first = store.save("call-1", flac, {"a": Part(0, [(0, 10)])})
    assert store.save("call-1", flac, {"a": Part(0, [(0, 10)])}) == first
    assert len(list(store.media.keys())) == 1
    store.save("call-1", encode(samples(seed=9)), {"b": Part(1, [(0, 10)])})
    assert list(store.get("call-1").parts) == ["b"]
    assert pcm(store.read("call-1", "b"))[3] == samples(seed=9)[:10, 1].tobytes()


def test_ids_are_any_text(store, tmp_path):
    flac = encode(samples())
    ids = ["../../escape", "CON", "a/b:c?", "Call", "call", "cuộc gọi " + "x" * 400]
    for n, rid in enumerate(ids):
        store.save(rid, flac, {"đoạn": Part(0, [(n, 5)])})
    for n, rid in enumerate(ids):
        assert store.get(rid).parts["đoạn"].segments == ((n, 5),)
    assert not list(tmp_path.parent.glob("escape*"))


def test_a_local_index_that_does_not_parse_is_corrupt(tmp_path):
    store = LocalRecordingStore(tmp_path)
    store.save("call-1", encode(samples()), {"a": Part(0, [(0, 10)])})
    (path,) = store.root.iterdir()
    for text in ("{", "[]", '{"sha": "x", "index": {"parts": {}}}'):
        path.write_text(text, encoding="utf-8")
        with pytest.raises(RecordingCorrupt, match="index cannot be read"):
            store.read("call-1", "a")


# ── ClickHouse ──────────────────────────────────────────────────────────


def test_version_8_adds_one_table_and_touches_no_other(tmp_path):
    client = Tables(databases={"ox"}, grants_db=False)
    client.versions = [7]
    store = ch(tmp_path, client)
    assert store.schema_version() == 8 and client.versions == [7, 8]
    made = [c for c in client.commands if "schema_version" not in c]
    assert len(made) == 1 and made[0].startswith("CREATE TABLE IF NOT EXISTS ox.recordings ")
    assert "ReplacingMergeTree(written_at)" in made[0] and "TTL expires_at" in made[0]
    assert "PARTITION" not in made[0]
    assert set(RECORDING_COLUMNS) < set(_ddl_columns(client, "recordings"))
    store.close()


def test_blobs_go_before_the_index_and_a_failure_raises(tmp_path):
    client = Tables()
    store = ch(tmp_path, client)
    flac, parts = encode(samples()), {"a": Part(0, [(0, 10)]), "own": encode(samples(1.0), "WAV")}
    client.fail_table = ".media"
    with pytest.raises(ConnectionError):
        store.recordings.save("call-1", flac, parts)
    assert client.inserts == []
    client.fail_table = ".recordings"
    with pytest.raises(ConnectionError):
        store.recordings.save("call-1", flac, parts)
    client.fail_table = None
    assert store.recordings.get("call-1") is None
    store.recordings.save("call-1", flac, parts)  # the retry
    assert [t for t, *_ in client.inserts] == ["ox.media", "ox.media", "ox.recordings"]
    assert len(client.media_rows()) == 2  # the blobs that landed were not written again
    assert client.inserts[-1][3] == {"async_insert": 1, "wait_for_async_insert": 1}
    store.close()


def test_another_process_does_not_write_the_blob_again_and_a_pruned_one_is(tmp_path):
    client = Tables()
    flac, parts = encode(samples()), {"a": Part(0, [(0, 10)])}
    one, two = ch(tmp_path, client), ch(tmp_path, client)
    one.recordings.save("call-1", flac, parts)
    two.recordings.save("call-1", flac, parts)
    assert len(client.media_rows()) == 1
    client.inserts = [i for i in client.inserts if i[0] != "ox.media"]  # pruned elsewhere
    one.recordings.save("call-1", flac, parts)  # `one` remembers writing it, and asks
    assert len(client.media_rows()) == 1
    one.close(), two.close()


@pytest.mark.parametrize(
    "ttl, origin, days",
    [(0, "", None), (0, "service", None), (None, "", None), (None, "service", 30), (90, "", 90)],
)
def test_expiry_follows_the_run_store_s_rule(tmp_path, ttl, origin, days):
    client = Tables()
    store = ch(tmp_path, client, ttl_days=ttl)
    parts = {"a": Part(0, [(0, 10)])}
    store.recordings.save("call-1", encode(samples()), parts, origin=origin)
    (row,), (blob,) = client.rows("recordings"), client.media_rows()
    if days is None:
        assert row[4] == blob[4] == FOREVER
    else:
        assert abs(row[4] - (time.time() + days * DAY)) < 60
        assert blob[4] >= row[4] + DAY - 60  # the audio outlives the index naming it
    store.close()


@pytest.mark.parametrize("media", ["clickhouse", "local"])
def test_prune_media_keeps_what_a_recording_needs(tmp_path, media):
    store = ch(tmp_path, media=media)
    old, new = encode(samples(seed=1)), encode(samples(seed=2))
    own = encode(samples(1.0, seed=3), "WAV")
    store.recordings.save("call-1", old, {})
    rec = store.recordings.save("call-1", new, {"own": own})  # `old` is named by nothing now
    if media == "local":  # saved by a process with the directory only
        LocalRecordingStore(store.media).save("call-2", encode(samples(seed=4)), {})
    deleted = []
    store.media.delete = lambda sha: deleted.append(sha) or True
    store.media.delete_many = lambda shas: deleted.extend(shas) or len(shas)
    assert store.prune_media(older_than_s=-60) == 1
    assert len(deleted) == 1 and deleted[0] not in rec.blobs()
    store.close()


def test_files_runs_keep_recordings_out_of_the_run_walk(tmp_path):
    files = open_backend("files", None, tmp_path)
    files.recordings.save("call-1", encode(samples()), {"a": Part(0, [(0, 10)])})
    files.refresh()
    assert files.count() == 0 and files.recordings.read("call-1", "a")
    assert open_backend("sqlite", None, tmp_path).recordings is None


# ── a live server (skipped without one) ─────────────────────────────────


@pytest.fixture
def live(request, tmp_path):
    return open_store(request, tmp_path, media="clickhouse")


def test_live_save_twice_read_and_prune(live):
    x = samples()
    live.recordings.save("call-1", encode(samples(seed=5)), {"a": Part(1, [(0, 9)])})
    for _ in range(2):
        live.recordings.save("call-1", encode(x), {"a": Part(0, [(5, 100)])})
    assert pcm(live.recordings.read("call-1", "a"))[3] == x[5:105, 0].tobytes()
    assert live._query(f"SELECT count() FROM {live.database}.recordings FINAL")[0][0] == 1
    assert live.prune_media(older_than_s=-60) == 1  # the replaced file only
    assert live.recordings.read("call-1", "a")
    with pytest.raises(RecordingNotFound):
        live.recordings.read("call-2", "a")
