"""A job run's record totals what its llm blocks spent (``V2_SYSTEM_PLAN.md`` §15.2, W1).

Each item's ``usage`` and ``cost_usd`` (every attempt's) go to ``items.jsonl``; the
run's totals to ``run.json`` at ``finish``; ``JobRun.load`` recounts them from the
items; the ``runs:<job>`` read gives them. A skipped item adds nothing.
"""

from __future__ import annotations

import json

import pytest

import operonx
from operonx import END, PARENT, START, ExecOp, graph, op
from operonx.app import JobOp
from operonx.app.jobs import JobRun, RunsOp
from operonx.app.jobs.record import ItemResult, RunRecord, add_cost
from operonx.core.policy import Retry
from operonx.providers import DecisionOp
from operonx.providers.ops import LLMOp
from operonx.testing import fake_model

pytestmark = pytest.mark.unit

PRICES = dict(cost_per_input_token=0.001, cost_per_output_token=0.01)
ONE = 100 * 0.001 + 10 * 0.01  # one answer: 100 tokens in, 10 out


@pytest.fixture
def model(tmp_path):
    from openai.types import CompletionUsage

    before = operonx.ResourceHub._instance
    p = tmp_path / "resources.yaml"
    p.write_text("decide:t9e_jev:\n  api_type: fake\n  script: [{}]\n")
    operonx.ResourceHub.set_instance(operonx.ResourceHub.from_yaml(p))
    with fake_model("ok", key="llm:t9e_usage", **PRICES) as m:
        m._usage = lambda messages, text: CompletionUsage(
            prompt_tokens=100, completion_tokens=10, total_tokens=110
        )
        yield m
    operonx.ResourceHub.set_instance(before)


FAIL_ONCE: set = set()


@op
def after(n: int, content: str) -> dict:
    if n in FAIL_ONCE:
        FAIL_ONCE.discard(n)
        raise RuntimeError(f"{n} fails once, after its model call")
    return {"n": n, "said": content}


@graph
def ask_one(n: int):
    s = LLMOp.of(resource="t9e_usage", prompt="item {item}", item=n)
    a = after(n=n, content=s["content"])
    START >> s >> a >> END


def _job(items, **kw):
    return JobOp("t9e_usage", graph=ask_one, items=[{"n": i} for i in items], key="n", **kw)


def test_three_items_total_in_run_json_and_load_recounts_them(tmp_path, model):
    run = _job([1, 2, 3]).run_sync(record_dir=tmp_path / "rec")
    assert [i.usage["requests"] for i in run.items] == [1, 1, 1]
    assert all(i.cost_usd == pytest.approx(ONE) for i in run.items)
    assert (run.usage["requests"], run.usage["prompt_tokens"]) == (3, 300)
    assert run.cost_usd == pytest.approx(3 * ONE)
    written = json.loads((run.path / "run.json").read_text(encoding="utf-8"))
    assert written["usage"] == run.usage and written["cost_usd"] == pytest.approx(run.cost_usd)
    lines = (run.path / "items.jsonl").read_text(encoding="utf-8").splitlines()
    assert all(json.loads(line)["usage"]["requests"] == 1 for line in lines)
    # recounted from items.jsonl, the truth; run.json alone with items=False
    (run.path / "run.json").write_text(
        json.dumps({**written, "usage": {}, "cost_usd": None}), encoding="utf-8"
    )
    again = JobRun.load(run.path)
    assert again.usage == run.usage and again.cost_usd == pytest.approx(run.cost_usd)
    assert "usage" not in again.meta and "cost_usd" not in again.meta
    assert JobRun.load(run.path, items=False).usage == {}


def test_a_retried_item_adds_both_attempts(tmp_path, model):
    FAIL_ONCE.add(2)
    retry = Retry(max_attempts=2, initial=0.01, jitter=False)
    run = _job([1, 2], retry=retry).run_sync(record_dir=tmp_path / "rec")
    by = {i.key: i for i in run.items}
    assert by["2"].attempts == 2 and by["2"].status == "ok"
    assert (by["1"].usage["requests"], by["2"].usage["requests"]) == (1, 2)
    assert by["2"].cost_usd == pytest.approx(2 * ONE)
    assert run.usage["requests"] == 3 and len(model.calls) == 3


def test_a_failed_item_keeps_its_spending_and_a_skipped_one_adds_nothing(tmp_path, model):
    FAIL_ONCE.add(2)
    first = _job([1, 2]).run_sync(record_dir=tmp_path / "rec")
    by = {i.key: i for i in first.items}
    assert by["2"].status == "failed" and by["2"].usage["requests"] == 1
    resumed = _job([1, 2]).run_sync(record_dir=tmp_path / "rec", resume=True)
    by = {i.key: i for i in resumed.items}
    assert by["1"].status == "skipped" and by["1"].usage is None
    assert resumed.usage["requests"] == 1  # this run's spending: item 2 again


def test_an_item_with_no_model_call_writes_no_usage(tmp_path):
    record = RunRecord(tmp_path, "plain")
    record.item(ItemResult("a", "ok"))
    run = record.finish("ok")
    line = json.loads((run.path / "items.jsonl").read_text(encoding="utf-8"))
    assert "usage" not in line and "cost_usd" not in line
    assert (run.usage, run.cost_usd) == ({}, None)


def test_costs_add_and_none_stays_unknown():
    a = {"usage": {"requests": 1, "prompt_tokens": 5}, "cost_usd": None}
    b = {"usage": {"requests": 2, "prompt_tokens": 1}, "cost_usd": 0.5}
    both = {
        "usage": {"requests": 2, "prompt_tokens": 10},
        "cost_usd": None,
        "by_kind": {},
        "by_model": {},
    }
    assert add_cost(a, a) == both
    assert add_cost(a, b)["cost_usd"] == 0.5
    assert add_cost(a, {}) == {**a, "by_kind": {}, "by_model": {}}


@graph
def ask_inside(n: int):
    s = LLMOp.of(resource="t9e_usage", prompt="item {item}", item=n)
    START >> s >> END


@graph
def ask_nested(n: int):
    inner = ask_inside(n=n)
    a = after(n=n, content=inner["content"])
    START >> inner >> a >> END


def test_a_block_inside_a_nested_graph_is_counted_once(tmp_path, model):
    """Round r6: the nested graph's own row passed its llm block's outputs on and was
    counted as a second answer (flash 10 requests for 7 sent), so the agent moved the
    block out of its graph to make the run record match what the service answered."""
    run = JobOp("t9e_nested", graph=ask_nested, items=[{"n": 1}, {"n": 2}], key="n").run_sync(
        record_dir=tmp_path / "rec"
    )
    assert run.status == "ok", run.items
    assert len(model.calls) == 2
    assert [i.usage["requests"] for i in run.items] == [1, 1]
    assert run.usage["requests"] == 2 and run.usage["prompt_tokens"] == 200
    assert run.by_kind["llm"]["usage"]["requests"] == 2 and set(run.by_kind) == {"llm"}
    assert run.by_model["t9e_usage"]["usage"]["requests"] == 2
    assert run.cost_usd == pytest.approx(2 * ONE)


@graph
def read_usage(record_dir: str):
    r = RunsOp.of(resource="runs:t9e_usage", record_dir=record_dir)
    r["run"] >> PARENT["run"]
    START >> r >> END


async def test_the_runs_read_gives_them(tmp_path, model):
    run = await _job([1, 2]).run(record_dir=tmp_path / "rec")
    out = await ExecOp(read_usage, params={"record_dir": None}).invoke(
        {"record_dir": str(tmp_path / "rec")}
    )
    read = out["run"]
    assert read.run_id == run.run_id
    assert read.usage == run.usage and read.usage["requests"] == 2
    assert read.cost_usd == pytest.approx(2 * ONE)


# ─── by kind: an llm block and a decide block ───────────────────────────


def test_run_cost_totals_every_row_and_keeps_each_kind_apart():
    from types import SimpleNamespace

    from operonx.app.jobs.record import run_cost

    llm = SimpleNamespace(
        op_type="llm", outputs={"usage": {"prompt_tokens": 100, "requests": 2}, "cost_usd": 0.5}
    )
    decide = SimpleNamespace(
        op_type="decision", outputs={"usage": {"prompt_tokens": 40}, "cost_usd": None}
    )
    spent = run_cost(SimpleNamespace(nodes=[llm, decide]))
    assert spent["usage"] == {"prompt_tokens": 140, "requests": 3} and spent["cost_usd"] == 0.5
    assert spent["by_kind"] == {
        "llm": {"usage": {"prompt_tokens": 100, "requests": 2}, "cost_usd": 0.5},
        "decide": {"usage": {"prompt_tokens": 40, "requests": 1}, "cost_usd": None},
    }


QUESTIONS = {"ok": {"type": "noul", "instructions": "It is fine."}}


@graph
def ask_and_decide(n: int):
    s = LLMOp.of(resource="t9e_usage", prompt="item {item}", item=n)
    d = DecisionOp.of(resource="decide:t9e_jev", state=s["content"], questions=QUESTIONS)
    START >> s >> d >> END


async def test_a_decide_block_is_in_the_totals_and_in_its_own_kind(tmp_path, model):
    job = JobOp("t9e_kinds", graph=ask_and_decide, items=[{"n": 1}, {"n": 2}], key="n")
    run = await job.run(record_dir=tmp_path / "rec")
    assert run.status == "ok", run.items
    assert run.usage["requests"] == 4  # two answers and two decisions
    assert run.by_kind["llm"]["usage"]["requests"] == 2
    assert run.by_kind["llm"]["cost_usd"] == pytest.approx(2 * ONE)
    assert run.by_kind["decide"]["usage"]["requests"] == 2
    written = json.loads((run.path / "run.json").read_text(encoding="utf-8"))
    assert written["by_kind"] == run.by_kind
    assert JobRun.load(run.path, items=False).by_kind == run.by_kind
    out = await ExecOp(read_kinds, params={"record_dir": None}).invoke(
        {"record_dir": str(tmp_path / "rec")}
    )
    assert out["run"].by_kind == run.by_kind  # the runs: read gives them


@graph
def read_kinds(record_dir: str):
    r = RunsOp.of(resource="runs:t9e_kinds", record_dir=record_dir)
    r["run"] >> PARENT["run"]
    START >> r >> END


# ─── by model: each answer under the llm resource that gave it ─────────


def test_run_cost_keeps_each_model_apart():
    from types import SimpleNamespace

    from operonx.app.jobs.record import run_cost

    two = SimpleNamespace(
        op_type="llm",
        outputs={
            "usage": {"prompt_tokens": 150, "requests": 2},
            "cost_usd": 0.5,
            "model_used": "llm:sonnet",
            "by_model": {
                "sonnet": {"usage": {"prompt_tokens": 100, "requests": 1}, "cost_usd": 0.4},
                "flash": {"usage": {"prompt_tokens": 50, "requests": 1}, "cost_usd": 0.1},
            },
        },
    )
    old = SimpleNamespace(
        op_type="llm",
        outputs={"usage": {"prompt_tokens": 10}, "cost_usd": None, "model_used": "llm:flash"},
    )
    decide = SimpleNamespace(
        op_type="decision",
        outputs={"usage": {"prompt_tokens": 40}, "cost_usd": None, "model_used": "jev-1"},
    )
    spent = run_cost(SimpleNamespace(nodes=[two, old, decide]))
    assert spent["by_model"] == {
        "sonnet": {"usage": {"prompt_tokens": 100, "requests": 1}, "cost_usd": 0.4},
        "flash": {"usage": {"prompt_tokens": 60, "requests": 2}, "cost_usd": 0.1},
        "jev-1": {"usage": {"prompt_tokens": 40, "requests": 1}, "cost_usd": None},
    }


@graph
def ask_two_models(n: int):
    s = LLMOp.of(resource="t9e_usage", prompt="item {item}", item=n)
    t = LLMOp.of(resource="t9e_down", fallback=["t9e_other"], prompt="again {item}", item=n)
    START >> s >> t >> END


async def test_a_job_records_what_each_model_spent_with_no_project_code(tmp_path, model):
    """Round r4: a job recorded spending by kind only, and the agent threaded each block's
    usage through every block by hand to report it per model. The record has it: each
    item's line, run.json and the runs: read, a fallback's answers under its own name."""
    from openai.types import CompletionUsage

    with (
        fake_model({"status": 400}, key="llm:t9e_down", **PRICES),
        fake_model("other", key="llm:t9e_other", **PRICES) as other,
    ):
        other._usage = lambda messages, text: CompletionUsage(
            prompt_tokens=50, completion_tokens=5, total_tokens=55
        )
        job = JobOp("t9e_models", graph=ask_two_models, items=[{"n": 1}, {"n": 2}], key="n")
        run = await job.run(record_dir=tmp_path / "rec")
    assert run.status == "ok", run.items
    assert set(run.by_model) == {"t9e_usage", "t9e_other"}  # the refused primary spent nothing
    assert run.by_model["t9e_usage"]["usage"]["requests"] == 2
    assert run.by_model["t9e_usage"]["cost_usd"] == pytest.approx(2 * ONE)
    assert run.by_model["t9e_other"]["usage"] == {
        **run.by_model["t9e_other"]["usage"],
        "prompt_tokens": 100,
        "requests": 2,
    }
    assert run.items[0].by_model["t9e_other"]["usage"]["requests"] == 1
    written = json.loads((run.path / "run.json").read_text(encoding="utf-8"))
    assert written["by_model"] == run.by_model
    line = json.loads((run.path / "items.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert set(line["by_model"]) == {"t9e_usage", "t9e_other"}
    assert JobRun.load(run.path, items=False).by_model == run.by_model
    assert JobRun.load(run.path).by_model == run.by_model  # recounted from the items
