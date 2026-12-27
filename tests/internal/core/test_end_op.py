"""``END >> op`` — the op the runtime calls once after the run.

It replaces the ``on_close`` hook a 1.x ``Service`` had: work that must happen however a
run ended (a call's record, a counter given back) as an op of the graph,
traced like any other. The contract (callbot plan, O4):

1. once, at the top level, after every other op has finished or been
   cancelled — on success, a recorded failure, fail-fast, cancellation;
2. it reads graph parameters, declared cells, a board and any op's output by a
   normal reference: the value as the run ended it, None (the reader's default) when
   that op never ran or failed; the ops before it in a chain (``END >> a >> b``) too.
   Not an op that runs per item: its values are the items';
3. nothing flows out of it: no edges, no cell writes, not a reply key;
4. shielded from cancellation, bounded by its own timeout (or 10 s);
5. its failure is its own: recorded as handled, the run's status stands;
   in a chain it stops the ops after it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Optional

import pytest

from operonx import Verdict, board, check
from operonx.core import END, PARENT, START, ExecOp, graph, op
from operonx.core.ops.flow.branch_op import if_
from operonx.core.policy import OpFailed, Timeout
from operonx.core.workflow_trace import unhandled
from operonx.providers.ops.blob import BlobOp

pytestmark = pytest.mark.unit

SEEN: list = []


@board
class Book:
    """What an op of the run leaves for the closing one."""

    opened: Optional[str]


@op
def add_one(n: int) -> dict:
    return {"n": n + 1}


@op
def boom(n: int) -> dict:
    raise ValueError("boom")


@op
async def stream(n: int):
    for i in range(n):
        await asyncio.sleep(0.01)
        yield {"i": i}


@op
def mark(i: int) -> dict:
    return {"marked": i}


@op
async def closing(book: Book, total: int = 0, note: str = "") -> dict:
    SEEN.append({"total": total, "note": note, "opened": book.opened})
    return {"closed": True}


@op
async def slow_closing(total: int = 0) -> dict:
    await asyncio.sleep(0.2)
    SEEN.append({"total": total, "slow": True})
    return {}


@op(timeout=Timeout(run=0.1))
async def hung_closing(total: int = 0) -> dict:
    await asyncio.sleep(5)
    SEEN.append({"hung": "finished"})
    return {}


@op
def broken_closing(total: int = 0) -> dict:
    raise RuntimeError("the end op itself failed")


@op
def opener(n: int, book: Book) -> dict:
    book.opened = f"call {n}"
    return {"n": n}


@op
async def forever(n: int):
    while True:
        await asyncio.sleep(0.01)
        yield {"i": n}


@graph
def counted(n):
    PARENT.declare(total=0)
    o = opener(n=n)
    a = add_one(n=o["n"])
    a["n"] >> PARENT["total"]
    c = closing(total=PARENT["total"], note=n)
    START >> o >> a >> END
    END >> c


@graph
def failing(n):
    PARENT.declare(total=0)
    a = boom(n=n)
    c = closing(total=PARENT["total"])
    START >> a >> END
    END >> c


@graph
def streaming(n):
    PARENT.declare(total=0)
    s = stream(n=n)
    m = mark(i=s["i"])
    m["marked"] >> PARENT["total"]
    c = closing(total=PARENT["total"])
    START >> s >> m >> END
    END >> c


@graph
def endless(n):
    PARENT.declare(total=0)
    f = forever(n=n)
    c = slow_closing(total=PARENT["total"])
    START >> f >> END
    END >> c


@graph
def hung(n):
    a = add_one(n=n)
    c = hung_closing()
    START >> a >> END
    END >> c


@graph
def broken(n):
    a = add_one(n=n)
    c = broken_closing()
    START >> a >> END
    END >> c


@op
def increment(counter: int) -> dict:
    return {"counter": counter + 1}


@graph
def looping():
    PARENT.declare(count=0)
    inc = increment(counter=PARENT["count"])
    inc["counter"] >> PARENT["count"]
    c = closing(total=PARENT["count"])
    START >> inc >> if_(PARENT["count"] >= 3, END).else_(inc)
    END >> c


@pytest.fixture(autouse=True)
def _fresh():
    SEEN.clear()


async def _run(g, **inputs):
    return await asyncio.wait_for(ExecOp(g).run(inputs=inputs), timeout=20)


class TestWhenItRuns:
    @pytest.mark.asyncio
    async def test_once_after_the_run_with_its_cells_and_scratch(self):
        out = await _run(counted(n=4))
        assert SEEN == [{"total": 5, "note": 4, "opened": "call 4"}]
        # not a graph output: the answer is what the run made
        assert "closed" not in out

    @pytest.mark.asyncio
    async def test_after_a_recorded_failure(self):
        out = await _run(failing(n=1))
        assert len(SEEN) == 1
        assert any(k.endswith(".a") for k in out["$errors"])

    @pytest.mark.asyncio
    async def test_under_fail_fast(self):
        with pytest.raises(OpFailed):
            await asyncio.wait_for(ExecOp(failing(n=1), errors="raise").run(inputs={}), timeout=20)
        assert len(SEEN) == 1

    @pytest.mark.asyncio
    async def test_after_a_stream_ends_once(self):
        await _run(streaming(n=5))
        assert len(SEEN) == 1
        assert SEEN[0]["total"] == 4

    @pytest.mark.asyncio
    async def test_on_cancel_and_through_repeated_cancels(self):
        handle = ExecOp(endless(n=1)).start(inputs={})
        await asyncio.sleep(0.1)
        task = handle._scheduler_task
        for _ in range(3):
            handle.cancel()
            task.cancel()
            await asyncio.sleep(0.05)
        await asyncio.wait({task}, timeout=5)
        assert SEEN == [{"total": 0, "slow": True}]

    @pytest.mark.asyncio
    async def test_bounded_by_its_own_timeout(self):
        out = await _run(hung(n=1))
        assert out["n"] == 2
        assert SEEN == []

    @pytest.mark.asyncio
    async def test_its_failure_does_not_fail_the_run(self, caplog):
        out = await _run(broken(n=1))
        assert out["n"] == 2
        errors = out.get("$errors") or {}
        assert any(k.endswith(".c") for k in errors)
        assert unhandled(errors) == {}

    @pytest.mark.asyncio
    async def test_a_loop_in_the_graph_does_not_repeat_it(self):
        await _run(looping())
        assert len(SEEN) == 1
        assert SEEN[0]["total"] == 3

    @pytest.mark.asyncio
    async def test_no_orphan_warning(self, caplog):
        with caplog.at_level(logging.WARNING):
            counted(n=1).build()
        assert not [r for r in caplog.records if "never be executed" in r.getMessage()]
        assert not [r for r in caplog.records if "not reachable" in r.getMessage()]


@graph
def two_in_a_list(n):
    a = add_one(n=n)
    b = closing()
    c = closing()
    START >> a >> END
    END >> [b, c]


@graph
def two_after_end(n):
    a = add_one(n=n)
    b = closing()
    c = closing()
    START >> a >> END
    END >> b
    END >> c


@graph
def chained_after_an_op(n):
    a = add_one(n=n)
    b = closing()
    START >> a >> END >> b


@graph
def edge_out_of_it(n):
    a = add_one(n=n)
    b = closing()
    c = closing()
    START >> a >> END
    END >> b
    b >> c


@graph
def soft_after_end(n):
    a = add_one(n=n)
    b = closing()
    START >> a >> END
    END > b


@graph
def also_wired(n):
    a = add_one(n=n)
    b = closing()
    START >> a >> b >> END
    END >> b


@graph
def reads_an_output(n):
    a = add_one(n=n)
    b = closing(total=a["n"])
    START >> a >> END
    END >> b


@op
def fails(n: int) -> dict:
    raise ValueError("fails")
    return {"m": n}


@op
def twice(n: int) -> dict:
    return {"doubled": 2 * n}


@graph
def reads_what_never_came(n):
    f = fails(n=n)
    b = twice(n=n)  # never runs: the op before it failed
    c = closing(total=f["m"], note=b["doubled"])
    START >> f >> b >> END
    END >> c


@graph
def reads_an_item(n):
    s = stream(n=n)
    m = mark(i=s["i"])
    c = closing(total=m["marked"])
    START >> s >> m >> END
    END >> c


@graph
def writes_a_cell(n):
    PARENT.declare(total=0)
    a = add_one(n=n)
    b = closing()
    b["closed"] >> PARENT["total"]
    START >> a >> END
    END >> b


@graph
def outer(n):
    inner = counted(n=n)
    START >> inner >> END


class TestWhatIsRefused:
    def test_a_list(self):
        with pytest.raises(TypeError, match="one chain, run in order"):
            two_in_a_list(n=1)

    def test_a_second_one(self):
        with pytest.raises(TypeError, match=r"already runs b after END.*END >> b >> c"):
            two_after_end(n=1)

    def test_chained_after_an_op(self):
        with pytest.raises(TypeError, match="its own line"):
            chained_after_an_op(n=1)

    def test_an_edge_out_of_it(self):
        with pytest.raises(TypeError, match="has no edges"):
            edge_out_of_it(n=1).build()

    def test_a_soft_edge(self):
        with pytest.raises(TypeError, match="END >> op"):
            soft_after_end(n=1)

    def test_other_edges_into_it(self):
        with pytest.raises(TypeError, match="has no edges"):
            also_wired(n=1).build()

    def test_reading_an_op_that_runs_per_item(self):
        """The one read of the run kept refused: an item's ops run in the item's context,
        gone when the chain runs."""
        with pytest.raises(Exception, match="runs once per item"):
            reads_an_item(n=2).build()

    def test_writing_a_cell(self):
        with pytest.raises(TypeError, match="writes PARENT"):
            writes_a_cell(n=1).build()

    def test_inside_a_subgraph(self):
        with pytest.raises(TypeError, match="Move it to the root graph"):
            outer(n=1).build()


# ── a chain after END: END >> a >> b, in order, once each ──────────────────


@op
async def record(total: int = 0) -> dict:
    SEEN.append(("record", total))
    return {"id": f"rec-{total}"}


@op
async def notify(rec: str = None) -> dict:
    SEEN.append(("notify", rec))
    return {}


@op
def broken_record(total: int = 0) -> dict:
    raise RuntimeError("the store is down")


@op(timeout=Timeout(run=0.1))
async def hung_record(total: int = 0) -> dict:
    await asyncio.sleep(5)
    return {"id": "never"}


@op
async def records(total: int = 0):
    yield {"id": "a"}


@graph
def chained(n):
    PARENT.declare(total=0)
    a = add_one(n=n)
    a["n"] >> PARENT["total"]
    r = record(total=PARENT["total"])
    t = notify(rec=r["id"])
    START >> a >> END
    END >> r >> t


@graph
def chained_after_a_failure(n):
    PARENT.declare(total=0)
    a = boom(n=n)
    r = record(total=PARENT["total"])
    t = notify(rec=r["id"])
    START >> a >> END
    END >> r >> t


@graph
def chained_endless(n):
    PARENT.declare(total=0)
    f = forever(n=n)
    r = record(total=PARENT["total"])
    t = notify(rec=r["id"])
    START >> f >> END
    END >> r >> t


@graph
def chain_breaks(n):
    a = add_one(n=n)
    r = broken_record()
    t = notify()
    START >> a >> END
    END >> r >> t


@graph
def chain_hangs(n):
    a = add_one(n=n)
    r = hung_record()
    t = notify(rec=r["id"])
    START >> a >> END
    END >> r >> t


@graph
def reads_a_later_op(n):
    a = add_one(n=n)
    r = record()
    t = notify(rec=r["id"])
    START >> a >> END
    END >> t >> r


@graph
def reads_a_generator(n):
    a = add_one(n=n)
    r = records()
    t = notify(rec=r["id"])
    START >> a >> END
    END >> r >> t


@graph
def the_same_op_twice(n):
    a = add_one(n=n)
    r = record()
    START >> a >> END
    END >> r >> r


@graph
def soft_in_the_chain(n):
    a = add_one(n=n)
    r = record()
    t = notify()
    START >> a >> END
    END >> r > t


@check
def worth_keeping(total: int = 0) -> bool:
    SEEN.append(("worth_keeping", total))
    return total > 1


@check
def has_block(total: int = 0) -> Verdict:
    SEEN.append(("has_block", total))
    if total > 1:
        return Verdict(True)
    return Verdict(False, "no block", result={"skipped": True})


def _checked(gate):
    @graph
    def checked(n):
        PARENT.declare(total=0)
        a = add_one(n=n)
        a["n"] >> PARENT["total"]
        c = gate(total=PARENT["total"])
        r = record(total=PARENT["total"])
        START >> a >> END
        END >> c >> r

    return checked


class TestTheChain:
    @pytest.mark.parametrize("gate", [worth_keeping, has_block])
    async def test_a_check_that_says_yes_goes_on(self, gate):
        out = await _run(_checked(gate)(n=1))
        assert SEEN == [(gate.__name__, 2), ("record", 2)]
        assert not out.get("$errors") and "decided" not in out

    @pytest.mark.parametrize("gate", [worth_keeping, has_block])
    async def test_a_check_that_says_no_stops_the_chain_quietly(self, gate, caplog):
        with caplog.at_level(logging.DEBUG, logger="operonx"):
            out = await _run(_checked(gate)(n=0))
        assert SEEN == [(gate.__name__, 1)]  # record does not run
        assert out["total"] == 1 and not out.get("$errors")  # not a failure
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert "decided" not in out  # a check after END ends nothing: the run is over

    async def test_in_order_and_a_later_op_reads_an_earlier_one(self):
        await _run(chained(n=1))
        assert SEEN == [("record", 2), ("notify", "rec-2")]

    async def test_after_a_failed_run(self):
        out = await _run(chained_after_a_failure(n=1))
        assert SEEN == [("record", 0), ("notify", "rec-0")]
        assert any(k.endswith(".a") for k in out["$errors"])

    async def test_on_cancel(self):
        handle = ExecOp(chained_endless(n=1)).start(inputs={})
        await asyncio.sleep(0.1)
        task = handle._scheduler_task
        handle.cancel()
        task.cancel()
        await asyncio.wait({task}, timeout=5)
        assert SEEN == [("record", 0), ("notify", "rec-0")]

    async def test_a_failure_stops_the_ops_after_it(self):
        out = await _run(chain_breaks(n=1))
        assert SEEN == []
        assert out["n"] == 2
        errors = out.get("$errors") or {}
        assert any(k.endswith(".r") for k in errors)
        assert not any(k.endswith(".t") for k in errors)
        assert unhandled(errors) == {}

    async def test_a_timeout_stops_the_ops_after_it(self):
        await _run(chain_hangs(n=1))
        assert SEEN == []

    def test_serialized_in_order(self):
        assert chained(n=1).serialize()["finals"] == ["r", "t"]

    def test_reading_a_later_op_is_refused(self):
        with pytest.raises(Exception, match="runs after it in the chain"):
            reads_a_later_op(n=1).build()

    def test_reading_a_generator_is_refused(self):
        with pytest.raises(Exception, match="is a generator"):
            reads_a_generator(n=1).build()

    def test_the_same_op_twice_is_refused(self):
        with pytest.raises(TypeError, match="already in the chain"):
            the_same_op_twice(n=1)

    def test_a_soft_edge_in_the_chain_is_refused(self):
        with pytest.raises(TypeError, match="write `>>`"):
            soft_in_the_chain(n=1)


# -- the chain reads the run (V2_SYSTEM_PLAN.md 14.2, Q1) --------------------------------


class TestTheChainReadsTheRun:
    async def test_an_op_of_the_run_by_a_normal_reference(self):
        out = await _run(reads_an_output(n=1))
        assert SEEN == [{"total": 2, "note": "", "opened": None}]
        assert set(out) - {"$state", "$errors"} == {"n"}  # the reply holds none of it

    async def test_an_op_that_failed_or_never_ran_gives_none(self):
        """None, which the engine passes as nothing: the reader's defaults."""
        out = await _run(reads_what_never_came(n=1))
        assert SEEN == [{"total": 0, "note": "", "opened": None}]
        assert any(k.endswith(".f") for k in out["$errors"])


@op
def call(n: int) -> dict:
    return {"trace_id": "../escape" if n == 99 else f"t{n}"}


@op
def scored(n: int) -> dict:
    return {"call_scoring": {"blocks": n}}


@op
def finalize_row(call_scoring: dict) -> dict:
    return {"row": {"blocks": call_scoring["blocks"]}}


@check
def stage_file(call_scoring: dict = None, trace_id: str = "", session_id: str = "") -> Verdict:
    """The stage file of a call that has blocks."""
    if not (call_scoring or {}).get("blocks"):
        return Verdict(False, "no block")
    text = json.dumps({"request_id": trace_id, "session_id": session_id, "traces": call_scoring})
    return Verdict(True, result={"key": f"{trace_id}.json", "data": text.encode("utf-8")})


@graph
def score_call(n, session_id):
    c = call(n=n)
    q = scored(n=n)
    row = finalize_row(call_scoring=q["call_scoring"])
    START >> c >> q >> row >> END
    stages = stage_file(call_scoring=q["call_scoring"], trace_id=c["trace_id"],
                        session_id=session_id)  # fmt: skip
    kept = BlobOp.of(resource="blob:stages", verb="put", key=stages["key"], data=stages["data"])
    END >> stages >> kept


@pytest.fixture
def stages_folder(tmp_path):
    from operonx.core.registry import ResourceHub

    folder = tmp_path / "traces"
    (tmp_path / "resources.yaml").write_text(
        f"blob:stages:\n  api_type: local\n  root: {folder.as_posix()}\n", encoding="utf-8"
    )
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:
        yield folder
    finally:
        ResourceHub.set_instance(before)


class TestTheStageFile:
    """The design's shape end to end: `END >> stage_file >> kept`, a check reading two ops of
    the run and its yes result feeding a blob put."""

    async def test_the_check_says_yes_and_its_result_is_kept(self, stages_folder):
        out = await _run(score_call(n=3, session_id="s1"))
        assert set(out) - {"$state", "$errors"} == {"row"}  # the reply holds none of it
        assert out["row"] == {"blocks": 3} and not out.get("$errors")
        kept = json.loads((stages_folder / "t3.json").read_text(encoding="utf-8"))
        assert kept == {"request_id": "t3", "session_id": "s1", "traces": {"blocks": 3}}

    async def test_the_check_says_no_and_the_chain_stops_quietly(self, stages_folder, caplog):
        with caplog.at_level(logging.DEBUG, logger="operonx"):
            out = await _run(score_call(n=0, session_id="s1"))
        assert out["row"] == {"blocks": 0} and not out.get("$errors")
        assert not stages_folder.exists()  # nothing put
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    async def test_a_failure_in_the_chain_is_logged_and_leaves_the_reply(
        self, stages_folder, caplog
    ):
        with caplog.at_level(logging.ERROR, logger="operonx"):
            out = await _run(score_call(n=99, session_id="s1"))  # a key outside the folder
        assert set(out) - {"$state", "$errors"} == {"row"} and out["row"] == {"blocks": 99}
        assert unhandled(out.get("$errors") or {}) == {}  # the run's status stands
        assert any("after END failed" in r.getMessage() for r in caplog.records)
        assert not (stages_folder.parent / "escape.json").exists()

    def test_in_the_normal_flow_a_yes_result_is_read_the_same_way(self):
        @graph
        def flow(n, session_id):
            c = call(n=n)
            q = scored(n=n)
            s = stage_file(call_scoring=q["call_scoring"], trace_id=c["trace_id"],
                           session_id=session_id)  # fmt: skip
            r = finalize_row(call_scoring=q["call_scoring"])
            s["key"] >> PARENT["key"]
            START >> c >> q >> s >> r >> END

        out = asyncio.run(ExecOp(flow, params={"n": None, "session_id": None}).run(
            inputs={"n": 2, "session_id": "s"}))  # fmt: skip
        assert out["key"] == "t2.json"
