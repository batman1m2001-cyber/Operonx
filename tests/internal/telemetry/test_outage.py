"""A trace is not lost because its store is down.

What :mod:`tests.internal.telemetry.test_unsent` checks of the files, this
checks of the whole path: from ``submit`` through an outage, a full queue, a
killed process, a refused row or a full folder, to rows in the store.
"""

from __future__ import annotations

import gzip
import json
import logging
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from operonx.telemetry.runs import clickhouse, unsent
from operonx.telemetry.runs.clickhouse import ClickHouseRunStore
from operonx.telemetry.runs.unsent import Unsent
from operonx.telemetry.writer import BackgroundWriter
from tests.internal.telemetry.test_background_writer import caplog  # noqa: F401
from tests.internal.telemetry.test_clickhouse_store import FakeClient, _Result, _trace
from tests.internal.telemetry.test_unsent import _until

ROOT = Path(__file__).resolve().parents[3]
SECRET = "my-card-number-is-4111"


class ServerError(Exception):
    """What the driver raises when ClickHouse answers with an error."""

    def __init__(self, code):
        super().__init__(f"Code: {code}. DB::Exception: cannot take '{SECRET}'")
        self.code = code


class Server(FakeClient):
    """``refuse(table, row)`` gives the error an insert holding *row* gets."""

    def __init__(self, refuse=lambda table, row: None, **kw):
        super().__init__(**kw)
        self.refuse = refuse

    def insert(self, table, rows, column_names=None, settings=None):
        for row in rows:
            exc = None if table.endswith("schema_version") else self.refuse(table, row)
            if exc is not None:
                raise exc
        super().insert(table, rows, column_names, settings)

    def ids(self, table="ox.runs"):
        return [r[0] for t, _, rows, _ in self.inserts if t == table for r in rows]


def _store(tmp_path, client, **kw):
    kw.setdefault("flush_interval", 0.01)
    kw.setdefault("live", False)
    kw.setdefault("media", "clickhouse")
    store = ClickHouseRunStore(database="ox", client=client, unsent_dir=tmp_path / "unsent", **kw)
    store.writer.retry_backoff = (0.001, 0.001)
    store.unsent.wait = (0.01, 0.02)
    return store


def _put(store, *ids):
    for i in ids:
        assert store.consume(_trace(i))
        assert store.flush(5)


def _messages(caplog):  # noqa: F811
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def _python(tmp_path, code):
    """Run *code* in another process, ``store(client)`` at hand."""
    head = f"""
        import os, pathlib, sys, time
        from tests.internal.telemetry.test_outage import _store, _put, Server
        from tests.internal.telemetry.test_clickhouse_store import _trace
        tmp = pathlib.Path({str(tmp_path)!r})
    """
    text = textwrap.dedent(head) + textwrap.dedent(code)
    return subprocess.Popen(
        [sys.executable, "-c", text], cwd=ROOT, stdout=subprocess.PIPE, text=True
    )


# -- down, and back ------------------------------------------------------------------


def test_a_long_outage_is_one_warning_a_count_in_stats_and_one_word_when_over(
    tmp_path,
    caplog,  # noqa: F811
):
    caplog.set_level(logging.WARNING, logger="operonx")
    client = Server(fail=True)
    store = _store(tmp_path, client)
    before = time.time()
    _put(store, *(f"t-{i}" for i in range(12)))
    assert _until(lambda: store.unsent.failed > 0)
    stats = store.stats
    assert stats["on_disk"] == 12 and stats["on_disk_bytes"] > 0
    assert before - 1 <= stats["on_disk_since"] <= time.time() + 1
    assert stats["failed_tries"] > 12
    assert len(_messages(caplog)) == 1

    client.fail = False
    assert _until(lambda: any("recovered" in m for m in _messages(caplog)))
    assert set(client.ids()) == {f"t-{i}" for i in range(12)}
    assert store.stats["on_disk"] == 0 and store.stats["on_disk_since"] is None
    said = _messages(caplog)
    assert len(said) == 2 and "12 written from there" in said[1]
    store.close()


def test_new_runs_go_before_kept_ones_and_kept_ones_a_part_at_a_time(tmp_path):
    client = Server(fail=True)
    store = _store(tmp_path, client, batch_size=1)  # one kept run fills an insert
    store.unsent.wait = (0.15, 0.15)
    _put(store, "old-1", "old-2", "old-3")
    client.fail = False
    _put(store, "new")
    assert _until(lambda: len(client.ids()) == 4)
    assert client.ids()[0] == "new"
    assert all(len(rows) == 1 for t, _, rows, _ in client.inserts if t == "ox.runs")
    store.close()


def test_everything_happens_on_the_writers_own_thread(tmp_path):
    seen = set()
    client = Server(refuse=lambda t, r: seen.add(threading.current_thread().name), fail=True)
    store = _store(tmp_path, client)
    _put(store, "t-1")
    client.fail = False
    assert _until(lambda: client.ids() == ["t-1"])
    assert seen == {store.writer._thread.name}
    store.close()


def test_nothing_is_written_to_disk_in_normal_work(tmp_path):
    store = _store(tmp_path, Server())
    _put(store, "t-1", "t-2")
    time.sleep(0.05)
    assert not (tmp_path / "unsent").exists()
    store.close()


def test_a_row_sent_twice_has_the_same_key_and_version(tmp_path):
    client = Server(fail=True)
    store = _store(tmp_path, client)
    store.unsent.wait = (60, 60)
    _put(store, "t-1")
    client.fail = False
    kept = store.unsent.files()[0]
    data = kept.read_bytes()
    assert store.unsent.send_waiting() == (1, True)
    kept.write_bytes(data)  # as after a kill between the insert and the removal
    assert store.unsent.send_waiting() == (1, True)
    by_table = {}
    for table, columns, rows, _ in client.inserts:
        by_table.setdefault(table, []).append((columns, rows))
    assert set(by_table) == {"ox.media", "ox.nodes", "ox.op_rollups", "ox.runs"}
    for table, (first, second) in by_table.items():
        assert first == second, table
        assert ("expires_at" if table == "ox.media" else "written_at") in first[0], table
    store.close()


def test_a_running_row_never_replaces_a_finished_one(tmp_path):
    client = Server(fail=True)
    store = _store(tmp_path, client, live=True)
    store.unsent.wait = (60, 60)
    _put(store, "t-1")
    client.fail = False
    store.unsent.send_waiting()
    store.on_start(_trace("t-1"))  # late
    assert store.flush(5)
    versions = [
        dict(zip(columns, row))["written_at"]
        for t, columns, rows, _ in client.inserts
        for row in rows
        if t == "ox.runs"
    ]
    assert len(versions) == 2 and versions[1] < versions[0]
    store.close()


# -- a full queue -------------------------------------------------------------------


def test_a_full_queue_goes_to_disk_and_submit_never_waits(tmp_path):
    gate = threading.Event()
    client = Server(hang=gate)
    store = _store(tmp_path, client, queue_size=3, batch_size=1)
    worst = 0.0
    for i in range(20):
        trace = _trace(f"t-{i}")
        t = time.perf_counter()
        assert store.consume(trace)
        worst = max(worst, time.perf_counter() - t)
    assert worst < 0.05
    gate.set()
    assert store.flush(10)
    assert store.writer.stats["kept"] > 0 and store.writer.stats["dropped_full"] == 0
    assert _until(lambda: len(set(client.ids())) == 20)
    store.close()


def test_memory_stays_bounded_while_an_insert_hangs():
    gate = threading.Event()
    w = BackgroundWriter(lambda b: gate.wait(), max_queue=2, batch_size=1, keep=lambda b: True)
    took = sum(w.submit(i) for i in range(100))
    assert took <= 21 and w.stats["dropped_full"] == 100 - took
    gate.set()
    w.close()


def test_a_folder_that_cannot_be_written_is_the_old_behaviour_and_one_warning(
    tmp_path,
    caplog,  # noqa: F811
):
    caplog.set_level(logging.WARNING, logger="operonx")
    (tmp_path / "unsent").write_text("a file where the folder should be")
    client = Server(fail=True)
    store = _store(tmp_path, client, queue_size=2, batch_size=1)
    _put(store, "t-1", "t-2", "t-3")
    assert store.writer.stats["dropped_failed"] == 3
    assert len([m for m in _messages(caplog) if "on disk" in m]) == 1
    client.hang = threading.Event()
    results = [store.consume(_trace(f"u-{i}")) for i in range(10)]
    assert results.count(True) <= 3  # the bound itself, not ten times it
    client.hang.set()
    store.close()


# -- a killed process ----------------------------------------------------------------


def test_killed_while_down_then_a_new_start(tmp_path):
    p = _python(
        tmp_path,
        """
        s = _store(tmp, Server(fail=True))
        s.unsent.wait = (60, 60)
        _put(s, "t-1", "t-2")
        os._exit(9)
        """,
    )
    assert p.wait(60) == 9
    client = Server()
    store = _store(tmp_path, client)
    store.writer.start()  # what ``trace_clickhouse`` does; no run is needed
    assert _until(lambda: set(client.ids()) == {"t-1", "t-2"})
    assert _until(lambda: not store.unsent.files())
    store.close()


def test_killed_while_it_writes_back_nothing_is_missing(tmp_path):
    p = _python(
        tmp_path,
        """
        c = Server(fail=True)
        s = _store(tmp, c)
        s.unsent.wait = (60, 60)
        _put(s, "t-1", "t-2")
        c.fail = False
        c.refuse = lambda table, row: os._exit(9) if table == "ox.runs" else None
        s.unsent.send_waiting()
        """,
    )
    assert p.wait(60) == 9
    client = Server()
    store = _store(tmp_path, client)
    store.writer.start()
    assert _until(lambda: set(client.ids()) == {"t-1", "t-2"})
    assert set(client.ids("ox.nodes")) == {"t-1", "t-2"}
    store.close()


def _half_written(root: Path, runs: int) -> Path:
    """What a process killed at its last run leaves."""
    keep = Unsent(root, lambda b: None)
    blocks = []
    for i in range(runs):
        blocks.append(("nodes", ("trace_id", "seq"), [[f"t-{i}", 0]]))
        blocks.append(("runs", ("trace_id",), [[f"t-{i}"]]))
    assert keep.keep(blocks, runs=runs)
    whole = keep.files()[0]
    raw = gzip.decompress(whole.read_bytes())
    half = whole.with_name(whole.name.replace(".jsonl.gz", ".tmp"))
    half.write_bytes(gzip.compress(raw[:-4])[:-8])
    whole.unlink()
    return half


def test_a_half_written_file_loses_its_last_run_only(tmp_path):
    half = _half_written(tmp_path / "u", 4)
    os.utime(half, (1, 1))
    sent = []
    u = Unsent(tmp_path / "u", lambda blocks: sent.extend(blocks))
    assert u.send_waiting() == (3, True)
    assert [r for t, _, rows in sent for r in rows if t == "runs"] == [["t-0"], ["t-1"], ["t-2"]]
    assert not half.exists()


# -- two at once --------------------------------------------------------------------


def test_a_file_another_process_is_writing_is_left_alone(tmp_path):
    p = _python(
        tmp_path,
        """
        from operonx.telemetry.runs.unsent import Unsent
        u = Unsent(tmp / "u", lambda b: None)
        def rows():
            yield ["t-1"]
            os.utime(next(u.root.glob("*.tmp")), (1, 1))  # old, yet in use
            print("writing", flush=True)
            time.sleep(60)
        u.keep([("runs", ("trace_id",), rows())], runs=1)
        """,
    )
    try:
        assert p.stdout.readline().strip() == "writing"
        u = Unsent(tmp_path / "u", lambda blocks: None)
        assert u.send_waiting() == (0, True)
        assert len(list(u.root.glob("*.tmp"))) == 1
    finally:
        p.kill()
        p.wait()


def test_two_processes_on_one_folder_send_every_run(tmp_path):
    down = _store(tmp_path, Server(fail=True))
    down.unsent.wait = (60, 60)
    _put(down, *(f"t-{i}" for i in range(6)))
    down.close()
    code = """
        c = Server()
        s = _store(tmp, c, batch_size=1)
        s.writer.start()
        end = time.time() + 20
        while s.unsent.files() and time.time() < end:
            time.sleep(0.01)
        s.close()
        print(" ".join(c.ids()))
    """
    two = [_python(tmp_path, code) for _ in range(2)]
    ids = [p.communicate(timeout=60)[0].split() for p in two]
    assert sorted(ids[0] + ids[1]) == [f"t-{i}" for i in range(6)]  # each once


def test_a_forked_child_does_not_hold_the_parents_turn(tmp_path):
    if not hasattr(os, "fork"):
        pytest.skip("needs fork")
    u = Unsent(tmp_path / "u", lambda b: None)
    u.keep([("runs", ("trace_id",), [["t-1"]])], runs=1)
    with u._turn():
        pid = os.fork()
        if pid == 0:
            time.sleep(5)
            os._exit(0)
    try:
        assert u.send_waiting() == (1, True)
    finally:
        os.kill(pid, 9)
        os.waitpid(pid, 0)


# -- the folder's limit ---------------------------------------------------------------


def test_the_limit_is_told_early_and_what_is_past_it_is_counted(tmp_path, caplog):  # noqa: F811
    caplog.set_level(logging.WARNING, logger="operonx")
    client = Server(fail=True)
    store = _store(tmp_path, client)
    store.unsent.wait = (60, 60)
    _put(store, "t-0")
    size = store.unsent.files()[0].stat().st_size
    store.unsent.max_bytes = int(size * 3.5)
    _put(store, *(f"t-{i}" for i in range(1, 8)))
    names = [p.name for p in store.unsent.files()]
    assert store.writer.stats["kept"] == 4 and store.writer.stats["dropped_failed"] == 4
    said = _messages(caplog)
    assert len([m for m in said if "half" in m]) == 1
    assert len([m for m in said if "lost" in m]) == 1
    _put(store, "t-9")
    assert [p.name for p in store.unsent.files()] == names  # nothing kept is removed
    client.fail = False
    while store.unsent.files():
        store.unsent.send_waiting()
    assert set(client.ids()) >= {"t-0", "t-1", "t-2", "t-3"}
    store.close()


# -- a row the store refuses ------------------------------------------------------------


def test_a_poisoned_row_goes_aside_alone_and_is_not_tried_again(tmp_path, caplog):  # noqa: F811
    caplog.set_level(logging.WARNING, logger="operonx")
    tries = []

    def refuse(table, row):
        if table == "ox.nodes" and row[0] == "t-3":
            tries.append(1)
            return ServerError(131)

    client = Server(refuse=refuse)
    store = _store(tmp_path, client, flush_interval=0.2)
    for i in range(6):
        store.consume(_trace(f"t-{i}"))
    assert store.flush(5)
    assert _until(lambda: not store.unsent.files())
    assert set(client.ids()) == {f"t-{i}" for i in range(6)}
    assert set(client.ids("ox.nodes")) == {f"t-{i}" for i in range(6) if i != 3}
    aside = list(store.unsent.root.glob("*.refused"))
    assert len(aside) == 1
    rows = [r for _, _, rows in Unsent.read(aside[0]) for r in rows]
    assert rows and {r[0] for r in rows} == {"t-3"}
    n = len(tries)
    _put(store, "t-7")
    time.sleep(0.1)
    assert len(tries) == n and store.stats["set_aside"] == len(rows)
    said = _messages(caplog)
    assert any(".refused" in m for m in said)
    assert SECRET not in "\n".join(said)
    store.close()


def test_a_table_that_refuses_every_row_puts_none_aside(tmp_path):
    client = Server(refuse=lambda table, row: ServerError(131))
    store = _store(tmp_path, client)
    _put(store, "t-1", "t-2")
    assert _until(lambda: store.unsent.failed > 2)
    assert store.unsent.files() and not list(store.unsent.root.glob("*.refused"))
    store.close()


def test_a_file_refused_again_and_again_while_others_go_in_is_put_aside(tmp_path):
    def send(blocks):
        if any(r == ["bad"] for _, _, rows in blocks for r in rows):
            raise RuntimeError("no idea")

    u = Unsent(tmp_path / "u", send)
    u.keep([("runs", ("v",), [["bad"]])], runs=1)
    for _ in range(30):  # nothing else goes in: it may be the store
        u.send_waiting()
    assert u.files()
    for _ in range(30):
        u.accepted()
        u.send_waiting()
    assert not u.files() and len(list(u.root.glob("*.refused"))) == 1


# -- settings, exit and the early word ----------------------------------------------------


def test_the_store_batches_for_five_seconds_and_live_rows_for_one(tmp_path):
    from operonx.telemetry.consumers.clickhouse import ClickHouseConsumerConfig
    from operonx.telemetry.runs.config import RunStoreConfig, open_run_store

    assert ClickHouseConsumerConfig(host="h").flush_interval == 5.0
    assert RunStoreConfig(backend="clickhouse", host="h").flush_interval == 5.0
    for store in (
        ClickHouseRunStore(client=Server(), media_dir=tmp_path),
        open_run_store({"backend": "clickhouse", "host": "h", "media_dir": str(tmp_path)}),
    ):
        assert (store.writer.flush_interval, store.live_writer.flush_interval) == (5.0, 1.0)
    quick = ClickHouseRunStore(client=Server(), media_dir=tmp_path, flush_interval=0.5)
    assert quick.live_writer.flush_interval == 0.5


def test_a_short_script_writes_its_last_rows_at_exit(tmp_path):
    t = time.monotonic()
    p = _python(
        tmp_path,
        """
        import atexit
        c = Server()
        atexit.register(lambda: print(*c.ids(), flush=True))  # runs after the store's own hook
        s = _store(tmp, c, flush_interval=30)
        s.consume(_trace("t-1"))
        """,
    )
    assert p.communicate(timeout=60)[0].split() == ["t-1"]
    assert time.monotonic() - t < 25


class Parts(Server):
    def __init__(self, parts):
        super().__init__()
        self.parts = parts
        self.asked = 0

    def query(self, sql, parameters=None, column_formats=None):
        if "system.parts" in sql:
            self.asked += 1
            if self.parts is None:
                raise ServerError(497)
            return _Result([["nodes", self.parts], ["runs", 4]])
        if "parts_to_throw_insert" in sql:
            return _Result([["3000"]])
        return super().query(sql, parameters, column_formats)


def test_many_parts_are_told_before_the_store_refuses(tmp_path, caplog, parts, warned):  # noqa: F811
    caplog.set_level(logging.WARNING, logger="operonx")
    client = Parts(parts)
    store = _store(tmp_path, client)
    store.parts_every = (0.0, 0.0)
    _put(store, "t-1", "t-2", "t-3")
    said = _messages(caplog)
    assert len(said) == warned and all("nodes" in m and "3000" in m for m in said)
    assert client.asked == (1 if parts is None else 3)  # refused: not asked again soon
    assert client.ids() == ["t-1", "t-2", "t-3"]
    store.close()


_parts_cases = pytest.mark.parametrize("parts,warned", [(999, 0), (1001, 1), (None, 0)])
test_many_parts_are_told_before_the_store_refuses = _parts_cases(
    test_many_parts_are_told_before_the_store_refuses
)


def test_kept_rows_are_json_lines_only_their_owner_reads(tmp_path):
    store = _store(tmp_path, Server(fail=True))
    store.unsent.wait = (60, 60)
    _put(store, "t-1")
    kept = store.unsent.files()[0]
    with gzip.open(kept, "rt", encoding="utf-8") as f:
        assert all(json.loads(line) for line in f)
    if os.name != "nt":
        assert kept.stat().st_mode & 0o777 == 0o600
        assert kept.parent.stat().st_mode & 0o777 == 0o700
    store.close()


def test_a_batch_the_store_takes_does_not_make_an_empty_folder_looked_at_sooner(tmp_path):
    u = Unsent(tmp_path / "u", lambda blocks: None)
    u.step()  # nothing there: look again in a minute
    u.accepted()
    assert u.due > time.monotonic() + 30


def test_a_file_counts_only_the_runs_it_holds(tmp_path):
    store = _store(tmp_path, FakeClient())
    assert store._keep([_trace("t-1"), object()])  # the second cannot be turned into rows
    assert store.stats["on_disk"] == 1 and store.unsent.stats["kept"] == 1
    store.close()


def test_refused_rows_that_cannot_be_written_aside_set_their_file_aside(tmp_path):
    sends = []

    def send(blocks):
        sends.append(blocks)
        if any(row == ["bad"] for _, _, rows in blocks for row in rows):
            raise ServerError(27)

    u = Unsent(tmp_path / "u", send, is_refusal=lambda exc: True)
    u.keep([("runs", ("v",), [["good"], ["bad"]])], runs=2)
    write = u._write

    def no_room(*a, **k):
        if ".refused" in str(a[2:]) + str(k.get("suffix", "")):
            raise OSError("no room")
        return write(*a, **k)

    u._write = no_room
    u.step()
    assert u.files() == [] and len(list(u.root.glob("*.refused"))) == 1
    tried = len(sends)
    u.step()
    assert len(sends) == tried and u.set_aside == 1


def test_a_file_the_store_side_fails_while_others_go_in_stays_in_line(tmp_path, caplog):  # noqa: F811
    def send(blocks):
        raise ConnectionError("timed out")  # the store's side: slow, loaded, read-only

    u = Unsent(tmp_path / "u", send, is_refusal=lambda exc: False)
    u.keep([("runs", ("v",), [["huge"]])], runs=1)
    for _ in range(40):
        u.step()
        u.accepted()  # new runs go in meanwhile
    assert len(u.files()) == 1 and not list(u.root.glob("*.refused")) and u.set_aside == 0
    assert u.due > time.monotonic() + u.wait[0]  # a slow store is not asked every 5 s
    said = [m for m in _messages(caplog) if "kept" in m and "on disk" in m]
    assert len(said) == 1 and "refuses" not in said[0]


def test_one_row_blocks_all_refused_put_none_aside(tmp_path):
    def send(blocks):
        raise ServerError(27)

    u = Unsent(tmp_path / "u", send, is_refusal=lambda exc: True)
    u.keep([("nodes", ("v",), [["n"]]), ("runs", ("v",), [["r"]])], runs=1)
    for _ in range(5):
        u.step()
    assert len(u.files()) == 1 and not list(u.root.glob("*.refused")) and u.set_aside == 0


def test_a_one_row_block_of_a_table_that_refuses_everything_is_never_put_aside(tmp_path):
    def send(blocks):
        if any(table == "runs" for table, _, _ in blocks):
            raise ServerError(27)  # every row of runs, whatever it holds

    u = Unsent(tmp_path / "u", send, is_refusal=lambda exc: True)
    u.keep([("nodes", ("v",), [["n1"], ["n2"]]), ("runs", ("v",), [["r"]])], runs=1)
    for _ in range(40):
        u.step()
        u.accepted()  # new runs go in meanwhile, to other tables
        u.accepted(["nodes"])
    assert len(u.files()) == 1 and not list(u.root.glob("*.refused")) and u.set_aside == 0


def test_a_one_row_block_its_table_refuses_while_it_takes_others_is_put_aside(tmp_path):
    def send(blocks):
        if any(row == ["bad"] for _, _, rows in blocks for row in rows):
            raise ServerError(27)

    u = Unsent(tmp_path / "u", send, is_refusal=lambda exc: True)
    u.keep([("nodes", ("v",), [["n"]]), ("runs", ("v",), [["bad"]])], runs=1)
    for _ in range(40):
        u.step()
        u.accepted(["runs", "nodes"])  # the same table takes new runs
    assert not u.files() and len(list(u.root.glob("*.refused"))) == 1


def test_a_damaged_file_rewritten_under_the_same_ids_keeps_its_runs(tmp_path):
    sent = []
    u = Unsent(tmp_path / "u", lambda blocks: (_ for _ in ()).throw(ConnectionError("down")))
    u.keep([("runs", ("v",), [["r"]])], runs=1)
    path = u.files()[0]
    path.write_bytes(path.read_bytes()[:-8])  # every row there, the end of the file gone
    again = Unsent(tmp_path / "u", sent.extend)  # same process, its ids from 0 again
    again.send_waiting()  # sets the damaged file aside, its rows in a new one
    again.send_waiting()
    assert [r for _, _, rows in sent for r in rows] == [["r"]] and again.stats["sent"] == 1


def test_a_file_set_aside_whole_counts_the_runs_that_went_in(tmp_path):
    def send(blocks):
        if any(row == ["bad"] for _, _, rows in blocks for row in rows):
            raise ServerError(27)

    u = Unsent(tmp_path / "u", send, is_refusal=lambda exc: True)
    u.keep([("runs", ("v",), [["good"], ["bad"], ["fine"]])], runs=3)
    write = u._write

    def no_room(*a, **k):
        if ".refused" in str(k.get("suffix", "")):
            raise OSError("no room")
        return write(*a, **k)

    u._write = no_room
    assert u.step() == (2, False) and u.stats["sent"] == 2 and u.set_aside == 1


def test_the_writer_counts_only_what_keep_could_keep(tmp_path):
    store = _store(tmp_path, FakeClient())

    def sink(batch):
        raise ConnectionError("down")

    w = BackgroundWriter(sink, flush_interval=0.001, max_retries=0, keep=store._keep)
    w.submit(_trace("t-1"))
    w.submit(object())  # cannot be turned into rows
    assert w.flush(5) and w.stats["kept"] == 1
    w.close()
    store.close()


def test_a_rescued_file_keeps_the_time_its_runs_were_kept(tmp_path):
    half = _half_written(tmp_path / "u", 3)
    since = int(half.name.split("-")[0]) / 1e9
    os.utime(half, (1, 1))

    def send(blocks):
        raise ConnectionError("down")

    u = Unsent(tmp_path / "u", send)
    u.send_waiting()
    assert len(u.files()) == 1 and u.waiting[2] == since


def test_kept_rows_go_back_in_pieces_the_live_writer_can_go_between(tmp_path):
    from operonx.telemetry.runs.clickhouse import MEDIA_COLUMNS

    client = FakeClient()
    store = _store(tmp_path, client)
    big = 3 << 20
    rows = [[f"s{i}", "audio/wav", big, b"x" * big, 0] for i in range(3)]
    store._send_unsent([("media", MEDIA_COLUMNS, rows)])
    media = [r for t, _, r, _ in client.inserts if t.endswith("media")]
    assert len(media) >= 2 and sum(map(len, media)) == 3
    store.close()


def _no_room(u):
    """Every new file fails, as on a full disk."""

    def write(*a, **k):
        raise OSError(28, "No space left on device")

    u._write = write


def test_a_half_written_file_on_a_full_disk_does_not_hold_up_the_rest(tmp_path):
    os.utime(_half_written(tmp_path / "u", 3), (1, 1))
    sent = []
    u = Unsent(tmp_path / "u", sent.extend)
    u.keep([("runs", ("trace_id",), [["whole"]])])
    write = u._write
    _no_room(u)
    assert u.step()[0] == 1 and sent[0][2] == [["whole"]]  # which makes room
    assert len(list((tmp_path / "u").glob("*.tmp"))) == 1  # it waits for that
    u._write = write
    assert u.step()[0] > 0


def test_a_damaged_file_on_a_full_disk_does_not_hold_up_the_rest(tmp_path):
    sent = []
    u = Unsent(tmp_path / "u", sent.extend)
    u.keep([("runs", ("trace_id",), [["hurt"]])])
    path = u.files()[0]
    path.write_bytes(path.read_bytes()[:-8])
    u.keep([("runs", ("trace_id",), [["whole"]])])
    _no_room(u)
    for _ in range(3):
        u.step()
    assert [rows for _, _, rows in sent] == [[["whole"]]]
    assert u.files() == [path]  # still there, tried again later


def test_a_file_that_cannot_be_opened_for_now_is_not_damaged(tmp_path, monkeypatch):
    sent = []
    u = Unsent(tmp_path / "u", sent.extend)
    u.keep([("runs", ("trace_id",), [["busy"]])])
    u.keep([("runs", ("trace_id",), [["free"]])])
    busy = u.files()[0]
    lines = unsent._lines

    def too_many(path):
        if path == busy:
            raise OSError(24, "Too many open files")
        return lines(path)

    monkeypatch.setattr(unsent, "_lines", too_many)
    for _ in range(3):
        u.step()
    assert [rows for _, _, rows in sent] == [[["free"]]] and u.files() == [busy]
    monkeypatch.setattr(unsent, "_lines", lines)
    assert u.step() == (1, False) and sent[-1][2] == [["busy"]]


def test_a_child_forked_in_the_middle_of_an_insert_can_write(tmp_path):
    """What the fork copies of the parent's locks is held by nobody."""
    client = Server()
    store = _store(tmp_path, client)
    store._write_lock.acquire()
    store._lock.acquire()
    store.media._lock.acquire()
    clickhouse._after_fork()  # what a fork runs in the child
    store.consume(_trace("t-1"))
    assert store.flush(5) and client.ids() == ["t-1"]
    store.close()


# -- after the outage: room again, one voice, a file that stays, a close ---------------


def test_a_folder_that_has_room_again_takes_a_full_queue_again(tmp_path):
    client = Server(fail=True)
    store = _store(tmp_path, client, queue_size=3, batch_size=1)
    _put(store, "t-0")  # kept
    limit, store.unsent.max_bytes = store.unsent.max_bytes, 1
    _put(store, "t-1")  # past the folder's limit: lost, and said
    assert store.writer.stats["dropped_failed"] == 1
    store.unsent.max_bytes = limit
    client.fail = False
    assert _until(lambda: store.stats["on_disk"] == 0 and "t-0" in client.ids())

    gate = threading.Event()
    client.hang = gate
    assert all(store.consume(_trace(f"u-{i}")) for i in range(20))
    assert store.writer.stats["dropped_full"] == 0
    gate.set()
    assert store.flush(10)
    assert _until(lambda: {f"u-{i}" for i in range(20)} <= set(client.ids()))
    store.close()


def test_the_live_rows_add_no_warning_of_their_own(tmp_path, caplog):  # noqa: F811
    caplog.set_level(logging.WARNING, logger="operonx")
    client = Server(fail=True)
    store = _store(tmp_path, client, live=True)
    for i in range(3):
        trace = _trace(f"t-{i}")
        store.on_start(trace)
        assert store.consume(trace)
        assert store.flush(5)
    assert _until(lambda: store.unsent.failed > 0)
    assert len(_messages(caplog)) == 1

    client.fail = False
    assert _until(lambda: any("recovered" in m for m in _messages(caplog)))
    assert _until(lambda: {"t-0", "t-1", "t-2"} <= set(client.ids()))
    said = _messages(caplog)
    assert len(said) == 2 and "3 written from there" in said[1], said
    assert not any("dropping" in m for m in said)
    store.close()


def test_a_file_that_stays_in_line_does_not_silence_the_next_outage(
    tmp_path,
    caplog,  # noqa: F811
):
    caplog.set_level(logging.WARNING, logger="operonx")

    def times_out(table, row):
        if table.endswith(".runs") and row[0] == "t-stuck":
            return TimeoutError("timed out")

    client = Server(refuse=times_out, fail=True)
    store = _store(tmp_path, client, batch_size=1)
    _put(store, "t-stuck")  # kept, and the store will always time out on it
    client.fail = False
    _put(store, "t-1")
    assert _until(lambda: any("recovered" in m for m in _messages(caplog)))
    assert store.stats["on_disk"] == 1  # it waits still, and is said to

    told = len([m for m in _messages(caplog) if "write failed" in m])
    client.fail = True
    _put(store, "t-2")
    assert len([m for m in _messages(caplog) if "write failed" in m]) == told + 1
    store.close()


def test_a_close_while_kept_rows_go_back_stops_after_the_piece_in_hand(tmp_path, monkeypatch):
    monkeypatch.setattr(clickhouse, "_SEND_PIECE", 1)  # a row a piece
    sent = []

    class Slow(Server):
        armed = False

        def insert(self, table, rows, column_names=None, settings=None):
            if self.armed and not table.endswith("schema_version"):
                sent.append(table)
                if len(sent) == 1:
                    store.unsent.close()
            super().insert(table, rows, column_names, settings)

    client = Slow(fail=True)
    store = _store(tmp_path, client)
    _put(store, "t-1")
    assert store.stats["on_disk"] == 1
    client.fail, client.armed = False, True
    assert _until(lambda: sent)
    time.sleep(0.3)
    assert len(sent) == 1
    assert len(store.unsent.files()) == 1  # what was not sent stays on disk
    store.close()


def test_a_real_fork_in_the_middle_of_an_insert_can_write(tmp_path):
    if not hasattr(os, "fork"):
        pytest.skip("needs fork")
    gate = threading.Event()
    client = Server(hang=gate)
    store = _store(tmp_path, client)
    store.consume(_trace("t-1"))
    assert _until(lambda: store._write_lock.locked())  # the writer is in its insert
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            client.hang = None
            ok = store.consume(_trace("c-1")) and store.flush(5)
            code = 0 if ok and "c-1" in client.ids() else 1
        finally:
            os._exit(code)
    gate.set()
    end = time.monotonic() + 15
    status = None
    while time.monotonic() < end:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            break
        time.sleep(0.05)
    else:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
    assert status is not None and os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
    store.close()
