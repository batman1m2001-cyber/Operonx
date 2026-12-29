"""What a job run leaves behind.

One directory per run, three files::

    <record_dir>/<job>/<run_id>/
      run.json        job, status, started, ended, counts, the job's settings,
                      what ``reduce`` returned, and what the items spent on
                      models (``usage``, ``cost_usd``)
      items.jsonl     one line per item: key, status, error, trace_id, ms, sent,
                      and its ``usage`` and ``cost_usd`` when it called a model
      results.jsonl   one line per item that produced something: key, result

This is the difference between a job and a for-loop. A runner that
reports "OK" for ninety items that produced nothing has no record; with
one, each of those ninety is a line whose ``sent`` is 0 and whose status
is ``empty``, and ``--resume`` knows which keys still need doing.

Items are written as they finish and flushed one at a time, so a run
that is killed still says what it got through. ``results.jsonl`` is what
makes ``--resume`` and ``reduce`` agree: a resumed run starts by copying the
results its predecessor kept for the keys it will skip, so every run's file
holds every result, wherever it was computed.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

__all__ = [
    "ItemResult",
    "JobRun",
    "RunRecord",
    "ITEM_OK",
    "ITEM_FAILED",
    "ITEM_EMPTY",
    "ITEM_SKIPPED",
    "ITEM_TIMEOUT",
    "RUN_RUNNING",
    "RUN_OK",
    "RUN_FAILED",
    "RUN_STOPPED",
    "add_cost",
    "done_keys",
    "last_run",
    "load_results",
    "prune",
    "run_cost",
    "runs_of",
]

#: Per-item outcomes. ``empty`` is a run that finished cleanly and sent
#: nothing to the sink — not a failure, but the thing a batch most often
#: gets wrong silently, so it has its own name.
ITEM_OK = "ok"
ITEM_FAILED = "failed"
ITEM_EMPTY = "empty"
ITEM_SKIPPED = "skipped"  # already done in the run being resumed
ITEM_TIMEOUT = "timeout"  # the run passed the job's `timeout` and was cancelled

#: Whole-run outcomes.
RUN_RUNNING = "running"
RUN_OK = "ok"  # no item failed
RUN_FAILED = "failed"  # some item failed and the policy carried on
RUN_STOPPED = "stopped"  # the policy was `stop` and something failed

_COUNTED = (ITEM_OK, ITEM_FAILED, ITEM_EMPTY, ITEM_SKIPPED, ITEM_TIMEOUT)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_run_id() -> str:
    """Chronological when sorted: UTC stamp to the microsecond. Two runs
    of one job in the same microsecond collide on ``mkdir`` and the
    record retries with a fresh id, so uniqueness is enforced by the
    directory rather than assumed from the clock."""
    now = datetime.now(timezone.utc)
    return now.strftime("%Y%m%dT%H%M%S") + f"-{now.microsecond:06d}"


#: ItemResult fields that live in memory only.
_TRANSIENT = ("trace", "result")
#: ItemResult fields left out of its line when they hold nothing.
_OMITTED_EMPTY = ("verdict", "usage", "cost_usd", "by_kind", "by_model")
#: run.json keys that are JobRun's own fields, not its ``meta``.
_RUN_FIELDS = (
    "job", "run_id", "status", "started", "ended", "resume_from", "usage", "cost_usd", "by_kind",
    "by_model",
)  # fmt: skip
#: The two breakdowns of what was spent: by kind of block, and by model.
_BY = ("by_kind", "by_model")


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _add(total: Dict[str, Any], part: Dict[str, Any]) -> Dict[str, Any]:
    usage = dict(total.get("usage") or {})
    for key, value in (part.get("usage") or {}).items():
        if _number(value):
            usage[key] = usage.get(key, 0) + value
    cost = total.get("cost_usd")
    if _number(part.get("cost_usd")):
        cost = (cost or 0.0) + part["cost_usd"]
    return {"usage": usage, "cost_usd": cost}


def add_cost(total: Dict[str, Any], part: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """*total* and *part*, two ``{"usage": {...}, "cost_usd": ..., "by_kind": {...},
    "by_model": {...}}``, summed: each usage key added, the costs added (``None`` only
    when both are), and the same for each kind of block in ``by_kind`` and each model in
    ``by_model``."""
    if not part:
        return {**total, **{by: dict(total.get(by) or {}) for by in _BY}}
    out = _add(total, part)
    for by in _BY:
        sums = dict(total.get(by) or {})
        for name, spent in (part.get(by) or {}).items():
            sums[name] = _add(sums.get(name) or {}, spent or {})
        out[by] = sums
    return out


def _kind_of(op_type: str) -> str:
    """The block kind of a trace row's ``op_type`` (its 1.x name: ``decision`` is ``decide``)."""
    from operonx.core.kinds import KINDS

    for kind in KINDS:
        if op_type == kind.name or op_type in kind.category_1x:
            return kind.name
    return op_type or "other"


def run_cost(trace: Any) -> Dict[str, Any]:
    """A run's own model spending, read off a live ``WorkflowTrace``:
    ``{"usage": {...}, "cost_usd": ..., "by_kind": {kind: {"usage", "cost_usd"}},
    "by_model": {model: {"usage", "cost_usd"}}}``, the sum of every traced ``usage`` of
    a row that reports ``cost_usd`` (an llm block's, a failed one's too, a decide
    block's, an embed block's: what its service answered, unpriced), and the same sum
    for each kind of block and for each model. ``usage`` has
    the llm block's keys and ``requests``, the answers counted; a row whose usage does
    not say is one. A model is an llm resource's name (``flash``), each answer under the
    resource that gave it (the row's ``by_model``: a fallback's are its own), else the
    row's ``model_used``. The cost is ``None`` when nothing was priced. Empty for a run
    with no model call. A nested graph's own row (and a nested run's root) passes its
    last block's outputs on, ``cost_usd`` too: its spending is its blocks' rows, so it
    is left out, never counted twice."""
    from operonx.core.nested import NESTED_RUN
    from operonx.core.workflow_trace import SUBGRAPH
    from operonx.providers.ops.llm import model_name

    total: Dict[str, Any] = {}
    for node in getattr(trace, "nodes", None) or ():
        out = node.outputs
        if not isinstance(out, dict) or "cost_usd" not in out:
            continue
        if getattr(node, "op_type", None) in (SUBGRAPH, NESTED_RUN):
            continue
        usage = out.get("usage") if isinstance(out.get("usage"), dict) else {}
        if "requests" not in usage:
            usage = {**usage, "requests": 1}
        spent = {"usage": usage, "cost_usd": out.get("cost_usd")}
        kind = _kind_of(str(getattr(node, "op_type", "") or ""))
        by_model = out.get("by_model")
        if not isinstance(by_model, dict) or not by_model:
            by_model = {model_name(out.get("model_used") or kind): spent}
        total = add_cost(
            total or {"usage": {}, "cost_usd": None, "by_kind": {}, "by_model": {}},
            {**spent, "by_kind": {kind: spent}, "by_model": by_model},
        )
    return total


@dataclass
class ItemResult:
    key: str
    status: str
    error: Optional[str] = None
    trace_id: Optional[str] = None
    ms: float = 0.0
    sent: int = 0
    attempts: int = 1
    #: An eval's judgement of the case (`operonx.app.evals`); absent for a job.
    verdict: Optional[Dict[str, Any]] = None
    #: What the item's runs spent on models, every attempt's (`run_cost`):
    #: tokens by kind and ``requests``. Absent when it made no LLM call.
    usage: Optional[Dict[str, Any]] = None
    #: Their price in USD; absent when no call was priced.
    cost_usd: Optional[float] = None
    #: The same two by kind of block (``{"llm": {"usage", "cost_usd"}, "decide": ...}``).
    by_kind: Optional[Dict[str, Any]] = None
    #: The same two by model (``{"flash": {"usage", "cost_usd"}, "sonnet": ...}``, see
    #: ``run_cost``): every block's answers, a fallback's under its own name.
    by_model: Optional[Dict[str, Any]] = None
    #: The item's live ``WorkflowTrace`` while its case is judged — for the
    #: evaluators that read it. Never written, and let go once judged.
    trace: Any = field(default=None, repr=False, compare=False)
    #: What the item's run produced (see ``Job``). Written to
    #: ``results.jsonl``, never to ``items.jsonl``, and let go once written.
    result: Any = field(default=None, repr=False, compare=False)

    def as_dict(self) -> Dict[str, Any]:
        """The record line's fields. Shallow: the line is serialized at
        once, and a deep copy of an eval's verdict (``asdict``) was most of
        what writing an item cost (`scripts/bench_eval_overhead.py`)."""
        out = {
            name: getattr(self, name)
            for name in self.__dataclass_fields__
            if name not in _TRANSIENT
        }
        for name in _OMITTED_EMPTY:
            if out[name] is None or out[name] == {}:
                del out[name]
        return out

    def spend(self, part: Optional[Dict[str, Any]]) -> None:
        """Add *part* (``run_cost`` of one attempt's trace) to what this item spent."""
        if not part:
            return
        total = add_cost(self.spent(), part)
        self.usage, self.cost_usd = total["usage"] or None, total["cost_usd"]
        self.by_kind, self.by_model = total["by_kind"] or None, total["by_model"] or None

    def spent(self) -> Dict[str, Any]:
        """What this item spent, as ``run_cost`` gives it."""
        return {
            "usage": self.usage or {},
            "cost_usd": self.cost_usd,
            "by_kind": self.by_kind or {},
            "by_model": self.by_model or {},
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ItemResult":
        return cls(
            **{k: data[k] for k in cls.__dataclass_fields__ if k in data and k not in _TRANSIENT}
        )


@dataclass
class JobRun:
    """A finished (or in-flight) run, read back from its two files."""

    job: str
    run_id: str
    path: Path
    status: str
    started: str
    ended: Optional[str]
    counts: Dict[str, int]
    items: List[ItemResult] = field(default_factory=list)
    resume_from: Optional[str] = None
    meta: Dict[str, Any] = field(default_factory=dict)
    #: What this run's items spent on models, summed (``ItemResult.usage``):
    #: tokens by kind and ``requests``. A skipped item adds nothing.
    usage: Dict[str, Any] = field(default_factory=dict)
    #: Their price in USD; ``None`` when nothing was priced.
    cost_usd: Optional[float] = None
    #: The same two by kind of block: ``{"llm": {"usage", "cost_usd"}, "decide": ...}``.
    by_kind: Dict[str, Any] = field(default_factory=dict)
    #: The same two by model: ``{"flash": {"usage", "cost_usd"}, "sonnet": ...}``, each
    #: answer under the llm resource that gave it (``run_cost``).
    by_model: Dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> List[ItemResult]:
        return [i for i in self.items if i.status == ITEM_OK]

    @property
    def failed(self) -> List[ItemResult]:
        return [i for i in self.items if i.status == ITEM_FAILED]

    @property
    def empty(self) -> List[ItemResult]:
        return [i for i in self.items if i.status == ITEM_EMPTY]

    @property
    def skipped(self) -> List[ItemResult]:
        return [i for i in self.items if i.status == ITEM_SKIPPED]

    @property
    def timed_out(self) -> List[ItemResult]:
        return [i for i in self.items if i.status == ITEM_TIMEOUT]

    @property
    def results(self) -> Dict[str, Any]:
        """``{key: result}`` for every item that produced something — this
        run's and, after ``--resume``, the earlier runs' too. Read from
        ``results.jsonl``; empty when the job kept no results."""
        return load_results(self.path)

    @property
    def errors(self) -> Dict[str, str]:
        """``{key: error}`` for every item that failed or timed out."""
        return {
            i.key: i.error or i.status
            for i in self.items
            if i.status in (ITEM_FAILED, ITEM_TIMEOUT)
        }

    @property
    def reduced(self) -> Any:
        """What the job's ``reduce`` graph returned (``None`` without one,
        or when it did not run)."""
        return self.meta.get("reduced")

    @classmethod
    def load(cls, path: str | Path, items: bool = True) -> "JobRun":
        """A run from its directory. ``items=False`` reads ``run.json``
        alone: no items, and the counts and spending as ``run.json`` wrote
        them; else both are recounted from ``items.jsonl``."""
        path = Path(path)
        meta = json.loads((path / "run.json").read_text(encoding="utf-8"))
        read_items, items = items, []
        items_file = path / "items.jsonl"
        if read_items and items_file.exists():
            with items_file.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        items.append(ItemResult.from_dict(json.loads(line)))
        # The item statuses are recounted from items.jsonl, which is the
        # truth; anything else run.json counted is kept as written.
        if read_items:
            counts = {s: 0 for s in _COUNTED}
            counts.update(
                {k: v for k, v in (meta.get("counts") or {}).items() if k not in _COUNTED}
            )
            spent: Dict[str, Any] = {"usage": {}, "cost_usd": None, "by_kind": {}, "by_model": {}}
            for item in items:
                counts[item.status] = counts.get(item.status, 0) + 1
                spent = add_cost(spent, item.spent())
        else:
            counts = dict(meta.get("counts") or {})
            spent = {
                "usage": meta.get("usage") or {},
                "cost_usd": meta.get("cost_usd"),
                "by_kind": meta.get("by_kind") or {},
                "by_model": meta.get("by_model") or {},
            }
        return cls(
            job=meta["job"],
            run_id=meta["run_id"],
            path=path,
            status=meta["status"],
            started=meta["started"],
            ended=meta.get("ended"),
            counts=counts,
            items=items,
            resume_from=meta.get("resume_from"),
            meta={k: v for k, v in meta.items() if k not in _RUN_FIELDS},
            usage=dict(spent["usage"]),
            cost_usd=spent["cost_usd"],
            by_kind=dict(spent["by_kind"]),
            by_model=dict(spent["by_model"]),
        )

    def summary(self) -> str:
        c = self.counts
        text = (
            f"{self.job} {self.run_id} {self.status}  "
            f"ok={c.get(ITEM_OK, 0)} failed={c.get(ITEM_FAILED, 0)} "
            f"empty={c.get(ITEM_EMPTY, 0)} skipped={c.get(ITEM_SKIPPED, 0)}"
        )
        if c.get(ITEM_TIMEOUT):
            text += f" timeout={c[ITEM_TIMEOUT]}"
        ev = self.meta.get("eval")
        if ev and ev.get("cases"):
            rate = ev.get("pass_rate")  # None: no trial ran (Gate(errors="apart"))
            share = "" if rate is None else f" ({100 * rate:.1f}%)"
            if (ev.get("repeats") or 1) > 1:
                text += (
                    f"  passed={ev['passed']}/{ev['trials']} trials of {ev['cases']} cases"
                    f" x{ev['repeats']}{share}"
                )
            else:
                text += f"  passed={ev['passed']}/{ev['cases']}{share}"
            gate = ev.get("gate") or {}
            if "gate" in gate:  # a Gate decided, not the bare threshold
                text += f"  gate={gate['verdict']}"
        return text

    def __repr__(self) -> str:
        return f"JobRun({self.summary()})"


class RunRecord:
    """The writer. Opened when the run starts, finished exactly once."""

    def __init__(
        self,
        root: str | Path,
        job: str,
        *,
        meta: Optional[Dict[str, Any]] = None,
        resume_from: Optional[str] = None,
        keep_results: bool = True,
    ):
        self.job = job
        for _ in range(3):
            self.run_id = new_run_id()
            self.path = Path(root) / job / self.run_id
            try:
                self.path.mkdir(parents=True, exist_ok=False)
                break
            except FileExistsError:
                continue
        else:
            raise FileExistsError(f"could not mint a fresh run directory under {Path(root) / job}")
        self.started = _now()
        self.resume_from = resume_from
        self.meta = dict(meta or {})
        self.counts: Dict[str, int] = {s: 0 for s in _COUNTED}
        #: What the items written so far spent, summed; in run.json at `finish`.
        self.spent: Dict[str, Any] = {"usage": {}, "cost_usd": None, "by_kind": {}, "by_model": {}}
        self.error: Optional[str] = None
        self._write_run(RUN_RUNNING, ended=None)
        self._items = (self.path / "items.jsonl").open("a", encoding="utf-8")
        self._results = (
            (self.path / "results.jsonl").open("a", encoding="utf-8") if keep_results else None
        )

    def _write_run(self, status: str, ended: Optional[str]) -> None:
        payload = {
            "job": self.job,
            "run_id": self.run_id,
            "status": status,
            "started": self.started,
            "ended": ended,
            "resume_from": self.resume_from,
            "counts": dict(self.counts),
            "error": self.error,
            **self.meta,
        }
        if ended is not None:
            payload.update(self.spent)
        tmp = self.path / "run.json.tmp"
        tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        tmp.replace(self.path / "run.json")

    def item(self, result: ItemResult) -> None:
        self._items.write(json.dumps(result.as_dict(), ensure_ascii=False, default=str))
        self._items.write("\n")
        self._items.flush()
        self.counts[result.status] = self.counts.get(result.status, 0) + 1
        self.spent = add_cost(self.spent, result.spent())

    def result(self, key: str, value: Any) -> None:
        """Keep one item's result in ``results.jsonl`` (when the job keeps
        results). Flushed at once, like the item line."""
        if self._results is None:
            return
        self._results.write(
            json.dumps({"key": key, "result": value}, ensure_ascii=False, default=str)
        )
        self._results.write("\n")
        self._results.flush()

    def finish(
        self,
        status: str,
        error: Optional[str] = None,
        *,
        counts: Optional[Dict[str, int]] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> JobRun:
        """Close the record. ``counts`` adds to the item counts; ``extra``
        lands in run.json beside the job's description (what ``reduce``
        returned, a ``steps`` job's steps, an eval's numbers)."""
        if error:
            self.error = error
        if counts:
            self.counts.update(counts)
        if extra:
            self.meta.update(extra)
        self._items.close()
        if self._results is not None:
            self._results.close()
        self._write_run(status, ended=_now())
        return JobRun.load(self.path)


# -- reading back ----------------------------------------------------------


def runs_of(root: str | Path, job: str) -> List[Path]:
    """Every run directory of *job*, oldest first."""
    base = Path(root) / job
    if not base.is_dir():
        return []
    return sorted(p for p in base.iterdir() if p.is_dir() and (p / "run.json").exists())


def prune(root: str | Path, job: str, keep: int) -> int:
    """Remove *job*'s oldest finished runs so that *keep* remain; a run
    still going is never touched. Returns how many were removed."""
    finished = []
    for path in runs_of(root, job):
        try:
            status = json.loads((path / "run.json").read_text(encoding="utf-8"))["status"]
        except (OSError, ValueError, KeyError):
            continue  # half-written or foreign: not ours to delete
        if status != RUN_RUNNING:
            finished.append(path)
    gone = finished[: max(len(finished) - keep, 0)]
    for path in gone:
        shutil.rmtree(path, ignore_errors=True)
    return len(gone)


def last_run(root: str | Path, job: str) -> Optional[JobRun]:
    runs = runs_of(root, job)
    return JobRun.load(runs[-1]) if runs else None


def load_results(path: str | Path) -> Dict[str, Any]:
    """``{key: result}`` from a run directory's ``results.jsonl`` (empty
    when there is none). A key written twice keeps its last result."""
    out: Dict[str, Any] = {}
    file = Path(path) / "results.jsonl"
    if not file.exists():
        return out
    with file.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                row = json.loads(line)
                out[row["key"]] = row["result"]
    return out


def done_keys(run: Optional[JobRun]) -> Set[str]:
    """Keys a resumed run may skip: finished cleanly, or already skipped
    because an earlier run had finished them. ``failed`` keys run again,
    and keys a stopped run never reached are simply absent."""
    if run is None:
        return set()
    return {i.key for i in run.items if i.status in (ITEM_OK, ITEM_EMPTY, ITEM_SKIPPED)}
