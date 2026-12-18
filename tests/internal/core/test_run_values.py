"""``now`` and ``seed``: given by the run to a pure block that asks (``operonx.core.run_values``,
``V2_BLOCK_CONTRACTS.md``, ``transform``)."""

from __future__ import annotations

import random
from datetime import datetime, timezone
from typing import Optional

import pytest

from operonx import END, PARENT, START, ExecOp, graph
from operonx.core import check, op, transform
from operonx.core.ops.transform.func_op import reply
from operonx.durable import MemoryJournal, SqliteJournal

pytestmark = pytest.mark.unit


@transform
def stamp(text: str, now: datetime) -> dict:
    return {"line": f"{now.isoformat()} {text}", "at": now}


@transform
def shuffle(items: list, seed: int) -> dict:
    rng = random.Random(seed)
    got = list(items)
    rng.shuffle(got)
    return {"order": got, "seed": seed}


@check
def recent(at: datetime, now: Optional[datetime] = None) -> bool:
    return (now - at).total_seconds() < 60


@graph
def flow(text: str = "hi", items: list = (1, 2, 3, 4, 5, 6, 7, 8)):
    s = stamp(text=text)
    again = stamp(text="again")
    r = recent(at=s["at"])
    m = shuffle(items=items)
    s["line"] >> PARENT["line"]
    again["at"] >> PARENT["again"]
    m["order"] >> PARENT["order"]
    m["seed"] >> PARENT["seed"]
    r["ok"] >> PARENT["recent"]
    START >> [s, again, m]
    s >> r
    [r, again, m] >> END


async def test_a_block_asking_for_now_and_seed_gets_the_runs_once_per_run():
    engine = ExecOp(flow)
    handle = engine.start({})
    out = await handle.result()
    meta = handle.trace.metadata
    now = datetime.fromisoformat(meta["now"])
    assert now.tzinfo is not None
    assert out["line"] == f"{now.isoformat()} hi"
    assert out["again"] == now  # two blocks, one value
    assert out["recent"] is True
    assert out["seed"] == meta["seed"] and 0 <= out["seed"] < 2**32
    expected = list(range(1, 9))
    random.Random(out["seed"]).shuffle(expected)
    assert out["order"] == expected


async def test_a_replay_given_the_traced_values_gives_the_same_rows():
    engine = ExecOp(flow)
    first = engine.start({})
    out = await first.result()
    meta = first.trace.metadata
    again = engine.start({}, scratch={"$now": meta["now"], "$seed": meta["seed"]})
    assert await again.result() == out
    assert again.trace.metadata["now"] == meta["now"]


async def test_a_resumed_or_forked_run_keeps_the_values_its_journal_header_holds(tmp_path):
    for journal in (MemoryJournal(), SqliteJournal(tmp_path / "runs.db")):
        engine = ExecOp(flow, journal=journal)
        handle = engine.start({}, run_id="r1")
        await handle.result()
        header, _steps = journal.read("r1")
        given = header.given
        assert given["$seed"] == handle.trace.metadata["seed"]
        assert given["$now"].isoformat() == handle.trace.metadata["now"]
        assert engine._given_again(header) == given


async def test_a_wired_parameter_is_the_callers_and_a_graph_that_asks_nothing_pays_nothing():
    fixed = datetime(2026, 1, 2, tzinfo=timezone.utc)

    @graph
    def wired(at: datetime = fixed):
        s = stamp(text="x", now=at)
        s["line"] >> PARENT["line"]
        START >> s >> END

    engine = ExecOp(wired)
    assert engine._run_values == ()
    handle = engine.start({})
    assert (await handle.result())["line"] == f"{fixed.isoformat()} x"
    assert "now" not in handle.trace.metadata and "$now" not in handle.scratch


def test_a_parameter_left_to_the_run_with_another_type_is_refused_where_it_is_used():
    @op
    def ingest(seed: bool = False) -> dict:
        return {"seeded": seed}

    @op
    def age(now: float = 0.0) -> dict:
        return {"age": now}

    @graph
    def g1():
        START >> ingest() >> END

    @graph
    def g2():
        START >> age() >> END

    with pytest.raises(TypeError, match=r"`seed` is given by the run as an int.*annotated bool"):
        ExecOp(g1)
    with pytest.raises(TypeError, match=r"`now` is given by the run as an aware datetime"):
        ExecOp(g2)

    @graph
    def g3(seed: bool = True):  # wired: the caller's, whatever its type
        i = ingest(seed=seed)
        i["seeded"] >> PARENT["seeded"]
        START >> i >> END

    assert ExecOp(g3)._run_values == ()


def test_a_door_is_not_given_the_runs_values():
    @reply
    def send(item: dict, now: float = 0.0) -> dict:
        return {"sent": True}

    @graph
    def g():
        START >> send(item={}) >> END

    assert ExecOp(g)._run_values == ()


async def test_a_run_started_inside_a_run_takes_its_parents_values():
    inner = ExecOp(flow)

    @op
    async def nested(now: datetime) -> dict:
        out = await inner.run({})
        return {"outer": now, "inner": out["again"]}

    @graph
    def outer():
        n = nested()
        n["outer"] >> PARENT["outer"]
        n["inner"] >> PARENT["inner"]
        START >> n >> END

    out = await ExecOp(outer).run({})
    assert out["inner"] == out["outer"]
