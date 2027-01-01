"""Runs a refusing ClickHouse could not take: kept on disk, then sent.

The gates:

* an outage of any length loses no run, and no audio;
* what is sent afterwards is, row for row, what would have been inserted;
* a file is deleted only after its insert succeeded;
* a process that ends during the outage leaves its runs to the next one;
* one bad file never holds up the others, and a full disk never raises.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
import time
from datetime import datetime, timezone

import pytest

from operonx.telemetry.runs.clickhouse import ClickHouseRunStore
from operonx.telemetry.runs.unsent import Unsent
from operonx.telemetry.writer import BackgroundWriter
from tests.internal.telemetry.test_clickhouse_store import FakeClient, _trace


def _store(tmp_path, client, **kw):
    kw.setdefault("media", "clickhouse")
    store = ClickHouseRunStore(
        database="ox",
        client=client,
        flush_interval=0.01,
        live=False,
        unsent_dir=tmp_path / "unsent",
        **kw,
    )
    store.writer.retry_backoff = (0.001, 0.001)
    store.unsent.wait = (0.01, 0.02)
    return store


def _rows(client):
    """Every inserted row by table, in key order, blobs once."""
    out = {}
    for table, columns, rows, _ in client.inserts:
        for row in rows:
            out.setdefault(table, {})[repr(row[:2])] = (tuple(columns), list(row))
    return out


def _unstamped(columns, row):
    """A kept row without the version it was given, which a row inserted at
    once leaves to the server."""
    if columns[-1:] != ("written_at",):
        return columns, row
    assert row[-1].tzinfo is not None
    return columns[:-1], row[:-1]


def _until(check, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


def test_an_outage_loses_nothing_and_what_lands_is_what_would_have(tmp_path):
    plain = FakeClient()
    healthy = _store(tmp_path / "a", plain)
    client = FakeClient(fail=True)
    store = _store(tmp_path / "b", client)
    for i in range(5):
        healthy.consume(_trace(f"t-{i}", origin="service"))
        store.consume(_trace(f"t-{i}", origin="service"))
        assert store.flush(5) and healthy.flush(5)
    assert store.writer.stats["kept"] == 5 and store.writer.stats["dropped_failed"] == 0
    assert store.unsent.files() and not client.inserts

    client.fail = False
    assert _until(lambda: not store.unsent.files())
    got, want = _rows(client), _rows(plain)
    assert set(got) == set(want) == {"ox.media", "ox.nodes", "ox.op_rollups", "ox.runs"}
    strip = lambda t: {
        k: (c, r[:4]) if t == "ox.media" else (c, r) for k, (c, r) in want[t].items()
    }  # noqa: E731
    for table in want:
        have = {
            k: (c, r[:4]) if table == "ox.media" else _unstamped(c, r)
            for k, (c, r) in got[table].items()
        }
        assert have == strip(table), table
    assert store.unsent.stats == {"kept": 5, "sent": 5}
    # a run is listed only when its blobs and executions are there
    assert [t for t, *_ in client.inserts][-1] == "ox.runs"
    healthy.close()
    store.close()


def test_kept_files_go_out_in_few_inserts(tmp_path):
    client = FakeClient(fail=True)
    store = _store(tmp_path, client)
    store.unsent.wait = (0.3, 0.3)
    for i in range(20):
        store.consume(_trace(f"t-{i}"))
        store.flush(5)
    assert len(store.unsent.files()) == 20
    client.fail = False
    assert _until(lambda: not store.unsent.files())
    assert sum(1 for t, *_ in client.inserts if t == "ox.runs") == 1
    store.close()


def test_a_blob_kept_aside_is_not_taken_for_written(tmp_path):
    client = FakeClient(fail=True)
    store = _store(tmp_path, client)
    store.unsent.wait = (60, 60)  # nothing is sent during this test
    store.consume(_trace("t-1"))
    assert store.flush(5)
    client.fail = False
    store.consume(_trace("t-2"))  # the same audio
    assert store.flush(5)
    assert any(t == "ox.media" for t, *_ in client.inserts)
    store.close()


def test_the_next_process_sends_what_the_last_one_left(tmp_path):
    down = _store(tmp_path, FakeClient(fail=True))
    down.consume(_trace("t-old"))
    down.flush(5)
    down.close()
    client = FakeClient()
    store = _store(tmp_path, client)
    store.consume(_trace("t-new"))
    store.flush(5)
    assert _until(lambda: not store.unsent.files())
    ids = {
        r[0] if "t-" in str(r[0]) else r
        for t, _, rows, _ in client.inserts
        for r in rows
        if t == "ox.op_rollups"
    }
    assert ids == {"t-old", "t-new"}
    store.close()


def test_closing_during_a_hung_insert_keeps_the_queue_and_the_batch(tmp_path):
    gate = threading.Event()
    store = _store(tmp_path, FakeClient(hang=gate), batch_size=1)
    for i in range(3):
        store.consume(_trace(f"t-{i}"))
    time.sleep(0.1)
    store.writer.close(timeout=0.1)
    kept = [
        r[0]
        for p in store.unsent.files()
        for t, _, rows in Unsent.read(p)
        for r in rows
        if t == "op_rollups"
    ]
    assert set(kept) == {"t-0", "t-1", "t-2"}
    gate.set()
    store.close()


def test_a_script_that_exits_during_an_outage_keeps_its_runs(tmp_path):
    code = textwrap.dedent(f"""
        from tests.internal.telemetry.test_clickhouse_store import FakeClient, _trace
        from tests.internal.telemetry.test_unsent import _store
        import pathlib
        store = _store(pathlib.Path({str(tmp_path)!r}), FakeClient(fail=True))
        store.writer.retry_backoff = (30, 30)
        store.writer.exit_timeout = 0.2
        store.consume(_trace("t-1"))
    """)
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60, cwd=os.getcwd())
    assert len(_store(tmp_path, FakeClient()).unsent.files()) >= 1


def test_during_an_outage_later_batches_get_one_try(tmp_path):
    calls = []

    def sink(batch):
        calls.append(list(batch))
        raise ConnectionError("down")

    w = BackgroundWriter(
        sink, flush_interval=0.001, retry_backoff=(0.001, 0.001), keep=lambda b: True
    )
    for i in range(3):
        w.submit(i)
        w.flush(5)
    assert calls == [[0]] * 4 + [[1], [2]] and w.stats["kept"] == 3
    w.close()


@pytest.mark.parametrize("keep", [lambda b: False, lambda b: 1 / 0])
def test_what_cannot_be_kept_is_counted_lost(keep):
    def sink(batch):
        raise ConnectionError("down")

    w = BackgroundWriter(sink, flush_interval=0.001, max_retries=0, keep=keep)
    w.submit(1)
    assert w.flush(5) and w.stats["dropped_failed"] == 1 and w.stats["kept"] == 0
    w.close()


ROWS = [
    (
        "runs",
        ("a", "b", "c"),
        [["x\ud800 ế", b"\x00\xff", datetime(2026, 1, 2, tzinfo=timezone.utc)], [None, 1.5, ["k"]]],
    )
]


def test_rows_read_back_as_they_were(tmp_path):
    u = Unsent(tmp_path / "u", lambda blocks: None)
    assert u.keep(ROWS, runs=2)
    assert Unsent.read(u.files()[0]) == ROWS
    if os.name != "nt":
        assert (u.files()[0].stat().st_mode & 0o777) == 0o600


def test_a_refused_file_goes_last_and_alone(tmp_path):
    sent = []

    def send(blocks):
        got = [r[0] for _, _, rows in blocks for r in rows]
        if "bad" in got:
            raise ValueError("cannot take that")
        sent.append(got)

    u = Unsent(tmp_path / "u", send)
    for value in ("bad", "a", "b"):
        u.keep([("runs", ("v",), [[value]])], runs=1)
    for _ in range(6):
        u.send_waiting()
    assert sorted(x for g in sent for x in g) == ["a", "b"]
    assert len(u.files()) == 1  # still there, still tried


def test_a_damaged_file_is_set_aside_not_deleted(tmp_path):
    sent = []
    u = Unsent(tmp_path / "u", lambda blocks: sent.extend(blocks))
    u.keep(ROWS, runs=1)
    (u.root / "0-1-0-1.jsonl.gz").write_bytes(b"not gzip")
    assert u.send_waiting() == (1, True)
    assert sent and not u.files() and list(u.root.glob("*.bad"))


def test_the_limit_and_an_unwritable_place_lose_quietly(tmp_path):
    u = Unsent(tmp_path / "u", lambda blocks: None, max_bytes=1)
    assert u.keep(ROWS, runs=1) and not u.keep(ROWS, runs=1)
    (tmp_path / "file").write_text("")
    assert not Unsent(tmp_path / "file" / "u", lambda blocks: None).keep(ROWS, runs=1)
    assert not list((tmp_path / "u").glob("*.tmp"))


def test_two_processes_take_turns(tmp_path):
    a = Unsent(tmp_path / "u", lambda blocks: None)
    b = Unsent(tmp_path / "u", lambda blocks: None)
    a.keep(ROWS, runs=1)
    with a._turn() as mine:
        assert mine and b.send_waiting() == (0, False)
    assert b.send_waiting() == (1, True)
