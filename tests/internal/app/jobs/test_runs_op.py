"""The ``runs:<job>`` read (``V2_SYSTEM_PLAN.md`` §6 row 5): a block reads a job's record, so a
step that reads the step before it is a thread in the picture.

The real use is qc-snatcher's ``report`` step (``src/jobs/report/ops.py``): its ``summarize``
reads the ``score`` run's record with ``last_run``. Here the read is a ``RunsOp`` in the report's
graph, and both give the same summary over the same record.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List

import pytest

from operonx import END, PARENT, START, ExecOp, graph, op
from operonx.app import JobOp
from operonx.app.jobs import JobRun, RunsOp, last_run
from operonx.cli.blocks import blocks

pytestmark = pytest.mark.unit


async def _run(g, errors="raise", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


# ─── the contract ───────────────────────────────────────────────────────


def test_ports_and_resource():
    from operonx.core.ops import GraphOp

    with GraphOp(name="g"):
        r = RunsOp.of(resource="runs:score", record_dir="rec")
        bare = RunsOp.of(resource="score", record_dir="rec")
    assert (r.kind, r.verb, r.resource, r.job) == ("store", "read", "runs:score", "score")
    assert bare.resource == "runs:score"
    assert list(r.inputs) == ["record_dir", "run_id"] and list(r.outputs) == ["run"]
    assert not r.inputs["record_dir"].required and not r.inputs["run_id"].required
    for wrong in ("store:score", "runs:", ""):
        with pytest.raises(ValueError, match="runs:<job>"):
            RunsOp(resource=wrong)
    with GraphOp(name="g"):
        listed = RunsOp.of(resource="runs:score", verb="runs")
    assert (listed.kind, listed.verb) == ("store", "runs")
    assert list(listed.inputs) == ["limit", "before", "having", "status", "record_dir"]
    assert not any(p.required for p in listed.inputs.values())
    assert list(listed.outputs) == ["runs", "ids"]


def test_the_store_kind_lists_the_read_of_a_record():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "store"]
    (runs,) = [c for c in kind["classes"] if c["name"] == "operonx.app.jobs.runs.RunsOp"]
    assert runs["verbs"] == ["read", "runs"]
    read, listed = runs["ports"]["read"], runs["ports"]["runs"]
    assert [p["name"] for p in read["in"]] == ["record_dir", "run_id"]
    assert [p["name"] for p in read["out"]] == ["run"]
    assert [p["name"] for p in listed["in"]] == ["limit", "before", "having", "status", "record_dir"]  # fmt: skip
    assert [p["name"] for p in listed["out"]] == ["runs", "ids"]


@op
def failing(n: int) -> dict:
    if n == 2:
        raise RuntimeError("no score for 2")
    return {"score": n * 10}


@graph
def score_one(n: int):
    s = failing(n=n)
    START >> s >> END


async def _score(record: Path, items=({"n": 1}, {"n": 2}, {"n": 3})) -> JobRun:
    job = JobOp("t5b_score", graph=score_one, items=list(items), key="n")
    return await job.run(record_dir=record)


@graph
def read_score(record_dir: str, run_id: str):
    r = RunsOp.of(resource="runs:t5b_score", record_dir=record_dir, run_id=run_id)
    START >> r >> END


async def test_the_last_run_a_named_run_and_none_yet(tmp_path):
    record = tmp_path / "rec"
    assert (await _run(read_score, record_dir=str(record), run_id=None))["run"] is None
    first, second = await _score(record), await _score(record)
    last = (await _run(read_score, record_dir=str(record), run_id=None))["run"]
    named = (await _run(read_score, record_dir=str(record), run_id=first.run_id))["run"]
    assert (last.run_id, named.run_id) == (second.run_id, first.run_id)
    assert named.counts == first.counts and len(named.items) == 3


async def test_each_failure_type(tmp_path, monkeypatch):
    record = tmp_path / "rec"
    await _score(record)
    out = await _run(read_score, errors="record", record_dir=str(record), run_id="nope")
    assert [e["failed"] for e in out["$errors"].values()] == ["not_found"]

    def unreadable(path, items=True):
        raise OSError("the disk is gone")

    monkeypatch.setattr(JobRun, "load", unreadable)
    out = await _run(read_score, errors="record", record_dir=str(record), run_id=None)
    assert [e["failed"] for e in out["$errors"].values()] == ["transport"]


# ─── runs: the job's runs, newest first ─────────────────────────────────


@graph
def list_runs(record_dir: str, limit: int, before: str, having: str, status: str):
    r = RunsOp.of(resource="runs:t5b_score", verb="runs", record_dir=record_dir, limit=limit,
                  before=before, having=having, status=status)  # fmt: skip
    START >> r >> END


async def _runs(record: Path, errors="raise", **given) -> Dict[str, Any]:
    ask = {"limit": None, "before": None, "having": None, "status": None, **given}
    return await _run(list_runs, errors=errors, record_dir=str(record), **ask)


async def test_runs_newest_first_with_limit_and_before(tmp_path):
    record = tmp_path / "rec"
    first, second, third = [await _score(record) for _ in range(3)]
    out = await _runs(record)
    assert out["ids"] == [third.run_id, second.run_id, first.run_id]
    assert out["runs"][0] == {
        "run_id": third.run_id,
        "status": third.status,
        "started": third.started,
    }
    assert [r["run_id"] for r in out["runs"]] == out["ids"]
    assert (await _runs(record, limit=2))["ids"] == [third.run_id, second.run_id]
    assert (await _runs(record, limit=0))["ids"] == []
    assert (await _runs(record, before=third.run_id))["ids"] == [second.run_id, first.run_id]
    assert (await _runs(record, before=second.run_id, limit=5))["ids"] == [first.run_id]


async def test_runs_by_status(tmp_path):
    record = tmp_path / "rec"
    failed = await _score(record)  # the item n=2 fails, the job carries on
    ok = await _score(record, items=[{"n": 1}])
    assert (failed.status, ok.status) == ("failed", "ok")
    assert (await _runs(record, status="ok"))["ids"] == [ok.run_id]
    assert (await _runs(record, status="failed"))["ids"] == [failed.run_id]
    assert (await _runs(record, status="stopped"))["ids"] == []


@graph
def put_into(record_dir: str, run_id: str):
    p = RunsOp.of(resource="runs:t5b_score", verb="put", record_dir=record_dir, run_id=run_id,
                  key="calls/a.json", data="{}")  # fmt: skip
    START >> p >> END


async def test_runs_having_a_file_finds_an_older_run_it_was_put_into(tmp_path):
    record = tmp_path / "rec"
    older, newer = await _score(record), await _score(record)
    await _run(put_into, record_dir=str(record), run_id=older.run_id)
    assert (await _runs(record, having="calls/a.json"))["ids"] == [older.run_id]
    assert (await _runs(record, having="calls/b.json"))["ids"] == []
    assert (await _runs(record, having="calls"))["ids"] == []  # a folder is not a file
    out = await _runs(record, errors="record", having="../run.json")  # outside the run's files
    assert [e["failed"] for e in out["$errors"].values()] == ["denied"]
    assert newer.run_id in (await _runs(record))["ids"]


async def test_runs_of_a_job_with_none_yet_are_empty(tmp_path):
    out = await _runs(tmp_path / "rec")
    assert (out["runs"], out["ids"]) == ([], [])
    assert "$errors" not in out


# ─── a run's own files: put in an item, read by the next step ───────────


async def test_an_item_puts_files_in_its_job_run_and_a_later_step_reads_them(tmp_path):
    from operonx.core.ops import GraphOp

    with GraphOp(name="g"):
        put = RunsOp.of(resource="runs:x", verb="put", key="k", data=b"")
        listed = RunsOp.of(resource="runs:x", verb="list")
    assert (put.kind, put.verb, list(put.outputs)) == ("blob", "put", ["ref"])
    assert list(put.inputs) == ["key", "data", "path", "content_type", "record_dir", "run_id"]
    assert (listed.kind, list(listed.outputs)) == ("blob", ["refs", "prefixes"])

    @op
    def name_of(n: int) -> dict:
        return {"key": f"calls/{n}.json", "text": f'{{"n": {n}}}'}

    @graph
    def keep(n: int):
        k = name_of(n=n)
        kept = RunsOp.of(resource="runs:t5e_keep", verb="put", key=k["key"], data=k["text"])
        START >> k >> kept >> END

    record = tmp_path / "rec"
    job = JobOp("t5e_keep", graph=keep, items=[{"n": 1}, {"n": 2}], key="n")
    run = await job.run(record_dir=record)
    assert run.status == "ok", run.items
    files = record / "t5e_keep" / run.run_id / "files" / "calls"
    assert sorted(p.name for p in files.iterdir()) == ["1.json", "2.json"]
    assert (record / "t5e_keep" / run.run_id / "run.json").is_file()  # the record untouched

    @graph
    def later(record_dir: str):
        listed = RunsOp.of(resource="runs:t5e_keep", verb="list", record_dir=record_dir,
                           prefix="calls/")  # fmt: skip
        got = RunsOp.of(resource="runs:t5e_keep", verb="get", record_dir=record_dir,
                        key="calls/2.json")  # fmt: skip
        listed["refs"] >> PARENT["refs"]
        got["data"] >> PARENT["data"]
        START >> listed >> got >> END

    out = await _run(later, record_dir=str(record))  # not in the job: its last run
    assert [r["key"] for r in out["refs"]] == ["calls/1.json", "calls/2.json"]
    assert out["data"] == b'{"n": 2}'

    @graph
    def stray(record_dir: str):
        p = RunsOp.of(resource="runs:t5e_keep", verb="put", record_dir=record_dir, key="x",
                      data=b"x")  # fmt: skip
        START >> p >> END

    out = await _run(stray, errors="record", record_dir=str(record))  # no run to put in
    assert [e["failed"] for e in out["$errors"].values()] == ["not_found"]


# ─── runs:<job> is a resource: the folder comes from the hub ───────────


@graph
def read_last():
    r = RunsOp.of(resource="runs:t5b_score")
    START >> r >> END


@pytest.fixture
def hub(tmp_path):
    from operonx.core.registry import ResourceHub

    def install(yaml: str = "{}\n"):
        (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
        ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
        return ResourceHub._instance

    before = ResourceHub._instance
    try:
        yield install
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


async def test_a_declared_runs_resource_gives_the_folder(tmp_path, hub):
    record = tmp_path / "rec"
    first = await _score(record)
    hub(f"runs:t5b_score:\n  dir: {record.as_posix()}\n")
    assert (await _run(read_last))["run"].run_id == first.run_id


async def test_a_job_with_no_known_folder_fails_not_found(hub):
    hub()
    out = await _run(read_last, errors="record")
    ((failure,),) = [[e["failed"]] for e in out["$errors"].values()]
    assert failure == "not_found"
    assert "resources.yaml" in str(next(iter(out["$errors"].values())))


PROJECT = """
from operonx import END, START, graph, op
from operonx.app import JobOp, operon
from operonx.app.jobs import RunsOp


@op
def scored(n: int) -> dict:
    return {"n": n}


@op
def summarize(run=None) -> dict:
    return {"summary": None if run is None else run.counts}


@graph
def score_one(n: int):
    s = scored(n=n)
    START >> s >> END


@graph
def report():
    read = RunsOp.of(resource="runs:score")  # no folder: the project's
    said = summarize(run=read["run"])
    START >> read >> said >> END


@operon
def qc():
    score = JobOp("score", graph=score_one, items=[{"n": 1}, {"n": 2}], key="n")
    report_job = JobOp("report", graph=report)
    JobOp("main", steps=[score, report_job])
"""


def test_in_a_project_a_step_reads_the_step_before_it_by_its_name(tmp_path, monkeypatch, hub):
    from operonx.app import Application

    module = f"t5b_qc_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{module}.py").write_text(PROJECT, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        f'[project]\nname = "qc"\napp = "{module}:qc"\n[jobs]\ndir = "records"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    installed = hub()
    try:
        app = Application.find(tmp_path)
        app.run_sync("main")
    finally:
        sys.modules.pop(module, None)
    assert Path(installed.get("runs:score")) == tmp_path / "records"
    (report_run,) = [r for r in (tmp_path / "records" / "report").iterdir()]
    said = (report_run / "results.jsonl").read_text(encoding="utf-8")
    assert '"summary": {"ok": 2, "failed": 0' in said  # the score run's counts, read by name


# ─── the use: qc-snatcher's report reads the score run ─────────────────

SCORE_JOB = "t5b_score"
SAID: List[str] = []


def summary(run: Any, total: int, output_path: str) -> str:
    """Copied from qc-snatcher ``src/jobs/report/ops.py``; the process-wide LLM usage it adds
    when ``src.core._bootstrap`` imports is left out (it does not import here either)."""
    c = run.counts
    unread = max(0, total - len(run.items))
    lines = [
        "-" * 90,
        "SUMMARY:",
        f"Total Files       : {total}",
        f"Success           : {c.get('ok', 0)}",
        f"Failed            : {c.get('failed', 0) + c.get('timeout', 0)}",
        f"Skipped           : {c.get('skipped', 0) + unread}",
    ]
    lines += [f"Output Directory  : {output_path}", f"Run record        : {run.path}", "=" * 90]
    return "\n".join(lines)


def summarize_157(total: int, output_path: str = "", record_dir: str = ".runs") -> str:
    """1.57: the op reads the record by path; ``total`` stands in for counting input files."""
    try:
        run = last_run(record_dir, SCORE_JOB)
        if run is None:
            return f"no {SCORE_JOB} run under {record_dir} — nothing to report"
        return summary(run, total, output_path)
    except Exception as exc:  # noqa: BLE001 — reported, never raised
        return f"no summary: {type(exc).__name__}: {exc}"


@op
def summarize(
    run: JobRun = None, total: int = 0, output_path: str = "", record_dir: str = ""
) -> Dict[str, Any]:
    """2.0: the record comes in on an edge, from the ``runs:`` read."""
    try:
        if run is None:
            text = f"no {SCORE_JOB} run under {record_dir} — nothing to report"
        else:
            text = summary(run, total, output_path)
    except Exception as exc:  # noqa: BLE001 — reported, never raised
        text = f"no summary: {type(exc).__name__}: {exc}"
    SAID.append(text)
    return {"summary": text}


@graph
def report(total: int, output_path: str, record_dir: str):
    scored = RunsOp.of(resource=f"runs:{SCORE_JOB}", record_dir=record_dir)
    said = summarize(run=scored["run"], total=total, output_path=output_path, record_dir=record_dir)
    START >> scored >> said >> END


def test_qc_snatcher_report_reads_the_score_run(tmp_path):
    record = tmp_path / "rec"
    inputs = {"total": 4, "output_path": "out", "record_dir": str(record)}
    reporting = JobOp("t5b_report", graph=report, inputs=inputs)
    SAID.clear()
    reporting.run_sync(record_dir=record)  # before any score run
    # a failed item fails the score step and stops the steps after it: these two pass
    scoring = JobOp("t5b_score", graph=score_one, items=[{"n": 1}, {"n": 3}], key="n")
    main = JobOp("t5b_main", steps=[scoring, reporting])
    main.run_sync(record_dir=record)
    nothing, text = SAID
    assert nothing == f"no {SCORE_JOB} run under {record} — nothing to report"
    assert text == summarize_157(4, "out", str(record))
    assert "Success           : 2" in text and "Failed            : 0" in text
    assert "Skipped           : 2" in text  # the files the record never saw


# ─── the IR: the thread from the step that reads to the job it reads ───

SRC = """
from operonx import END, START, graph, op
from operonx.app import JobOp, operon
from operonx.app.jobs import RunsOp


@op
def scored(n: int) -> dict:
    return {"n": n}


@op
def summarize(run=None) -> dict:
    return {"summary": str(run)}


@graph
def score_one(n: int):
    s = scored(n=n)
    START >> s >> END


@graph
def report():
    read = RunsOp.of(resource="runs:score")
    said = summarize(run=read["run"])
    START >> read >> said >> END


@operon
def qc():
    score = JobOp("score", graph=score_one, items=[{"n": 1}], key="n")
    report_job = JobOp("report", graph=report)
    JobOp("main", steps=[score, report_job])
"""


def test_the_system_zoom_shows_the_step_reading_the_step_before_it(tmp_path):
    from operonx.ir.extract import extract_project
    from operonx.ir.manifest import Manifest

    module = f"t5b_runs_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{module}.py").write_text(SRC, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        f'[project]\nname = "qc"\napp = "{module}:qc"\n', encoding="utf-8"
    )
    try:
        ir = extract_project(Manifest.load(tmp_path))
    finally:
        sys.modules.pop(module, None)
    system = ir["system"]
    by = {e["path"]: e for e in system["entries"]}
    read = {"job": "score", "resource": "runs:score", "op": "report.read"}
    assert by["qc/report"]["runs"] == [{**read, "step": None}]
    assert by["qc/main"]["runs"] == [{**read, "step": "qc/report"}]
    assert by["qc/score"]["runs"] == []
    assert system["runs"] == [
        {
            "job": "score",
            "resource": "runs:score",
            "read_by": [
                {"entry": "qc/report", "step": None, "op": "report.read"},
                {"entry": "qc/main", "step": "qc/report", "op": "report.read"},
            ],
        }
    ]
    (node,) = [n for g in ir["graphs"] for n in g["nodes"] if n["name"] == "read"]
    assert (node["block_kind"], node["resource"], node["verb"]) == ("store", "runs:score", "read")
