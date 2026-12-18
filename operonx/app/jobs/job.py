"""`Job` — an Operon run over data that does not talk back. The base of
``JobOp`` (the entry a project declares in its ``@operon``) and ``Eval``.

A job is not an op and not a graph. It says which graph runs, over which
items, what identifies an item, what to do with all the results, and what
a failure means. The graph stays what it was; the job is everything the
graph should not know::

    qc = JobOp("qc", graph=check_case, items="cases.jsonl", input="case", key="id",
               reduce=score_cases, concurrency=4)
    run = qc.run_sync()        # or: operonx run qc  /  operonx run qc --resume
    run.results                # {key: result}
    run.reduced                # what score_cases returned

Jobs that must run in order, as one command, are a job of ``steps``::

    nightly = JobOp("nightly", steps=[fetch, qc, publish])

Design and the reasons for each choice: ``docs/JOBS_AND_GUIDES_PLAN.md``.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
import time
import uuid
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Union

from operonx.core.policy import Retry
from operonx.core.utils.context import _current_operon

from .items import check_items
from .record import JobRun

__all__ = ["Job", "ON_ERROR", "default_record_dir"]

#: What a failed item does to the rest of the run.
ON_ERROR = ("skip", "stop")

KeyFn = Callable[[Any], Any]
#: ``preflight=`` as a function: the run's inputs in, the resource keys to check out.
PreflightFn = Callable[[Dict[str, Any]], Sequence[str]]

#: ``keep_runs=`` left unsaid: a job on a clock keeps :data:`KEEP_ON_A_CLOCK`
#: runs, any other job every run.
_UNSAID: Any = object()

#: How many runs a job with a ``schedule=`` keeps when it does not say.
#: A clock never stops: every 5 seconds is 17,000 runs a day, kept for ever.
KEEP_ON_A_CLOCK = 1000

#: The least time between two sweeps of one job's old traces. Removing the
#: record of a run is one small folder; its traces may be a ``DELETE`` in a
#: database, which a job on a 5-second clock must not send every 5 seconds.
TRACE_SWEEP_S = 600.0


def default_record_dir(folder: str = ".operonx/jobs") -> Path:
    """Where runs are recorded when nothing says otherwise: *folder* under
    the project — the nearest folder with an ``operonx.toml``, else the
    working directory."""
    from operonx.app.declare import project_root

    return project_root(Path.cwd()) / folder


def _compile(
    job: str,
    what: str,
    g: Any,
    trace: Any,
    retry: Any = None,
    journal: Any = None,
    durability: str = "async",
) -> Any:
    """A graph as a compiled ExecOp: an ``ExecOp`` as is, a ``GraphOp``
    wrapped, a module-level ``@graph`` with every parameter a run input.
    ``retry`` is the project's default op retry (``[retry]``) and
    ``journal`` its ``[durable]`` journal, taken by a graph without a door
    (a door's items come from a live connection no journal holds). An
    ``ExecOp`` given as is (``ExecOp(g, params={...})``: the graph's build
    parameters) keeps what it was given and takes the rest of these."""
    from operonx.core.engine import ExecOp, _ingress_of
    from operonx.core.ops.graph import GraphOp

    if isinstance(g, str):
        from operonx.app.serve.registry import load_object

        g = load_object(g, field=f"job {job!r} {what}")
    if isinstance(g, ExecOp):
        g._take_project_settings(trace, retry, journal, durability)
        return g

    def durable(graph: Any) -> dict:
        if journal is None or _ingress_of(graph) is not None:
            return {}
        return {"journal": journal, "durability": durability}

    if isinstance(g, GraphOp):
        return ExecOp(g, trace=trace, retry=retry, **durable(g))
    if callable(g) and getattr(g, "_operonx_graph", False):
        try:
            params = {p: None for p in inspect.signature(g).parameters}
        except (TypeError, ValueError):
            params = {}
        # Named after the graph explicitly: built inside `ExecOp(...)` it
        # would take its name from the code around this call. A setting, so
        # a graph parameter called `name` stays an input.
        built = g.configure(name=g.__name__)(**params)
        return ExecOp(built, params=params or None, trace=trace, retry=retry, **durable(built))
    raise TypeError(
        f"job {job!r}: {what} is a {type(g).__name__}, not an ExecOp, a GraphOp "
        "or a module-level @graph"
    )


class Job:
    """See the module docstring.

    Args:
        name: The job's name: the CLI argument and the record's folder.
        graph: A module-level ``@graph``, a ``GraphOp``, an ``ExecOp``, or
            ``"module:attr"`` naming one. Runs once per item.
        items: What to loop over: a function returning an iterable (called
            on every run), an iterable or async iterable, a ``.jsonl``
            path, or a ``Queue`` (what is waiting in it, one message for
            each item). ``None`` runs the graph once.
        input: The graph parameter that receives the whole item. Without
            it, a dict item fills parameters by name and anything else goes
            to the graph's only free parameter. A graph with ``ingress``
            takes the item through its door instead.
        inputs: Fixed graph inputs for every item (``--set`` adds to them).
        key: The item field that identifies it, or a function of the item.
            Without one each item gets a random id and the job cannot resume.
        output: Also export each successful result as it finishes: a
            ``.jsonl`` path (``{"key", "result"}`` lines), or a function
            ``(key, result)``, sync or async.
        reduce: A module-level ``@graph`` taking ``results`` (the list of
            every successful result, in key order) plus ``inputs``. Runs once,
            after the last item; its outputs are ``run.reduced``.
        concurrency: Items in flight at once.
        on_error: ``"skip"`` (carry on) or ``"stop"`` (start nothing new,
            and do not reduce). Either way the run is ``failed`` when an
            item failed — unless ``fail_run=False``.
        fail_run: ``False`` for a batch where a failed item is an
            outcome, not a broken run: each failure is still in the record
            (``on_item`` sees it), and the run — and the next step — goes on
            ``ok``. Default: the class's (``True``; ``False`` for an ``Eval``).
        retry: ``Retry(max_attempts=N)``: a failed or timed-out item runs
            again, with the policy's backoff between attempts.
        timeout: Seconds one item's run may take; past it, the run is
            cancelled and the item recorded ``timeout``.
        preflight: Resource keys (``"llm:x"``) that must answer before any
            item runs, so a dead endpoint fails the job once, in seconds. Or
            a function of the run's ``inputs`` (after ``--set``) giving those
            keys, for a run that does not reach them all: a dry run that
            writes nothing needs no store.
        steps: Instead of ``graph``: jobs to run in order, as one command.
            The first step whose run is not ``ok`` stops the rest.
        trace: Trace consumers for the runs (``[tracing]`` in operonx.toml
            overrides it). Ignored when ``graph`` is already an ``ExecOp``.
        keep_results: Keep each result in the record's ``results.jsonl``.
            ``False`` for results too big to keep; ``reduce`` then has
            nothing to read and is refused.
        keep_runs: Keep only this job's newest N finished runs, removing
            older ones after each run — the record, and the traces of those
            runs wherever they were written (a sweep at most every
            :data:`TRACE_SWEEP_S` seconds). Unsaid: a job with a
            ``schedule=`` keeps :data:`KEEP_ON_A_CLOCK`, any other job every
            run. ``None`` keeps every run.
        on_item: Called with each item's ``ItemResult`` as it is recorded
            (sync or async): progress lines, events for a host. It never
            breaks the run. ``run(on_item=...)`` replaces it for that run.
        record_dir: Where runs are recorded (``<record_dir>/<name>/<run>``).
            Default: the project's — ``[jobs] dir`` in operonx.toml, else
            ``.operonx/jobs`` under the project root.
        description: One line, for ``--list`` and the studio.
        schedule: ``schedule(every="1h" | at="07:00", port=...)``: the job
            also runs on that clock, inside ``operonx serve`` on that port.
            Each tick is a fresh run (no resume) recording what triggered
            it; a tick while the last run is going is skipped and counted.
            ``operonx run <job>`` still runs it on demand.
    """

    #: What a run of this job carries as its origin (an `Eval` says "eval").
    origin = "job"
    #: Whether a failed item fails the run. An `Eval` says no: a failed case
    #: is a failed verdict, and its gate (or threshold) decides the run.
    items_fail_run = True
    #: The project folder its runs go to when no ``record_dir`` is given
    #: (``[jobs] dir`` in operonx.toml overrides it for plain jobs).
    folder = ".operonx/jobs"

    def __init__(
        self,
        name: str,
        *,
        graph: Any = None,
        items: Any = None,
        input: Optional[str] = None,  # noqa: A002 — the graph parameter's name
        inputs: Optional[Dict[str, Any]] = None,
        key: Union[str, KeyFn, None] = None,
        output: Union[str, Path, Callable[..., Any], None] = None,
        reduce: Any = None,
        concurrency: int = 4,
        on_error: str = "skip",
        retry: Optional[Retry] = None,
        timeout: Optional[float] = None,
        preflight: Union[Sequence[str], PreflightFn, None] = None,
        steps: Optional[Sequence["Job"]] = None,
        trace: Any = None,
        keep_results: bool = True,
        keep_runs: Optional[int] = _UNSAID,
        record_dir: Union[str, Path, None] = None,
        on_item: Optional[Callable[[Any], Any]] = None,
        description: str = "",
        fail_run: Optional[bool] = None,
        schedule: Any = None,
    ):
        if not name or not isinstance(name, str):
            raise ValueError("a job needs a name")
        if schedule is not None and getattr(schedule, "kind", None) != "schedule":
            raise TypeError(
                f"job {name!r}: schedule= is a schedule(every=... | at=..., port=...), "
                f"not {type(schedule).__name__}"
            )
        if fail_run is not None:
            self.items_fail_run = fail_run
        self.name = name
        self.description = description
        self.steps: Optional[List[Job]] = None
        if steps is not None:
            self._check_steps(steps, graph=graph, items=items, reduce=reduce, output=output)
            self.steps = list(steps)
        elif graph is None:
            raise ValueError(f"job {name!r} needs a graph (or steps=[...])")
        check_items(items, name)
        if input is not None and not (isinstance(input, str) and input):
            raise TypeError(f"job {name!r}: input is the name of a graph parameter")
        if key is not None and not (isinstance(key, str) or callable(key)):
            raise TypeError(f"job {name!r}: key must be a field name or a function of the item")
        if output is not None and not callable(output):
            if Path(output).suffix.lower() != ".jsonl":
                raise ValueError(
                    f"job {name!r}: output={str(output)!r} — a path must be a .jsonl file; "
                    "for anything else pass a function (key, result)"
                )
        if int(concurrency) < 1:
            raise ValueError(f"job {name!r}: concurrency must be at least 1")
        if on_error not in ON_ERROR:
            raise ValueError(f"job {name!r}: on_error must be 'skip' or 'stop', not {on_error!r}")
        if retry is not None and not isinstance(retry, Retry):
            raise TypeError(f"job {name!r}: retry is a Retry(max_attempts=N), not {retry!r}")
        if timeout is not None and not float(timeout) > 0:
            raise ValueError(f"job {name!r}: timeout must be a positive number of seconds")
        if reduce is not None and not keep_results:
            raise ValueError(
                f"job {name!r}: reduce reads the results the record keeps; "
                "it cannot run with keep_results=False"
            )

        self.graph = graph
        self.items = items
        self.input = input
        self.inputs: Dict[str, Any] = dict(inputs or {})
        self.key = key
        self.output = output
        self.reduce = reduce
        self.concurrency = int(concurrency)
        self.on_error = on_error
        self.retry = retry
        # The default retry of the ops this job runs: the project's `[retry]`,
        # set by `settle_jobs`. Not `retry`, which runs a failed item again.
        self.op_retry: Optional[Retry] = None
        # The journal its items run in (`[durable]`), set by `settle_jobs`.
        self.journal: Any = None
        self.durability: str = "async"
        self.timeout = float(timeout) if timeout is not None else None
        self.preflight: Union[List[str], PreflightFn] = (
            preflight if callable(preflight) else list(preflight or [])
        )
        self.trace = trace
        self.keep_results = bool(keep_results)
        if keep_runs is _UNSAID:
            keep_runs = KEEP_ON_A_CLOCK if schedule is not None else None
        if keep_runs is not None and (isinstance(keep_runs, bool) or int(keep_runs) < 1):
            raise ValueError(f"job {name!r}: keep_runs= is at least 1 (or None: keep every run)")
        self.keep_runs: Optional[int] = int(keep_runs) if keep_runs is not None else None
        #: Where runs are recorded (``<record_dir>/<name>/<run>``). ``None``
        #: is the project's: see :func:`default_record_dir`.
        self.record_dir: Optional[Path] = Path(record_dir) if record_dir is not None else None
        self.on_item = on_item
        #: When the job runs by itself: a ``schedule()`` listener. ``operonx
        #: serve`` runs its clock in the server on that port.
        self.schedule = schedule
        self._engine: Any = None
        self._reducer: Any = None
        self._doors: Optional[bool] = None
        self._swept_at = 0.0  # when this job's old traces were last swept
        self._sweeping: Optional[threading.Thread] = None
        if _current_operon.get() is not None:
            # made while an `@operon` is built: an entry of that project
            from operonx.app.tree import register

            register(self)

    @staticmethod
    def _check_steps(steps: Any, **given: Any) -> None:
        extra = [k for k, v in given.items() if v is not None]
        if extra:
            raise ValueError(
                f"a job of steps runs other jobs; it takes no {', '.join(extra)} of its own"
            )
        steps = list(steps)
        if not steps:
            raise ValueError("steps=[...] needs at least one job")
        bad = [s for s in steps if not isinstance(s, Job)]
        if bad:
            raise TypeError(f"a step is a Job, not a {type(bad[0]).__name__}")

    # -- the graph ---------------------------------------------------------

    def engine(self) -> Any:
        """The compiled ExecOp, built once."""
        if self._engine is None:
            if self.steps is not None:
                raise TypeError(f"job {self.name!r} runs steps; it has no graph")
            self._engine = _compile(
                self.name,
                "graph",
                self.graph,
                self.trace,
                getattr(self, "op_retry", None),
                getattr(self, "journal", None),
                getattr(self, "durability", "async"),
            )
        return self._engine

    def reducer(self) -> Any:
        """The compiled ``reduce`` graph, built once (``None`` without one)."""
        if self.reduce is not None and self._reducer is None:
            self._reducer = _compile(
                self.name, "reduce", self.reduce, self.trace, getattr(self, "op_retry", None)
            )
            if "results" not in self._reducer.graph.inputs:
                raise TypeError(
                    f"job {self.name!r}: the reduce graph needs a `results` parameter "
                    "(the list of every result)"
                )
        return self._reducer

    def has_doors(self) -> bool:
        """True when the graph reads items through an ingress door — the
        serving shape (:func:`operonx.app.doors.has_doors`)."""
        if self._doors is None:
            from operonx.app.doors import has_doors

            self._doors = has_doors(self.engine())
        return self._doors

    def bind(self, item: Any) -> Dict[str, Any]:
        """The run inputs for one item of a graph without doors
        (:func:`operonx.app.doors.bind_item`)."""
        from operonx.app.doors import bind_item

        return bind_item(
            list(self.engine().graph.inputs), item, fixed=self.inputs, input=self.input
        )

    # -- identity ----------------------------------------------------------

    def item_of(self, raw: Any) -> Any:
        """What the graph receives for one raw item — the item itself; an
        `Eval` hands over a case's ``input``."""
        return raw

    def key_of(self, item: Any) -> str:
        """The item's identity, as a non-empty string."""
        if self.key is None:
            return uuid.uuid4().hex[:12]
        if callable(self.key):
            value = self.key(item)
        elif isinstance(item, Mapping):
            if self.key not in item:
                raise KeyError(f"item has no field {self.key!r}")
            value = item[self.key]
        else:
            if not hasattr(item, self.key):
                raise KeyError(f"item has no attribute {self.key!r}")
            value = getattr(item, self.key)
        text = "" if value is None else str(value)
        if not text:
            raise ValueError(f"item key {self.key!r} is empty")
        return text

    # -- running -----------------------------------------------------------

    async def run(
        self,
        *,
        resume: bool = False,
        record_dir: Union[str, Path, None] = None,
        on_item: Optional[Callable[[Any], Any]] = None,
        trigger: Optional[Mapping[str, Any]] = None,
    ) -> JobRun:
        """Run the job once and return its record. *record_dir* overrides
        where it is written (for this run, and every step's); *on_item* is
        called with each item's ``ItemResult`` as it is recorded; *trigger*
        says what started it (a schedule's tick), kept in the record."""
        from operonx.app.manifest import check_transient

        from .record import prune
        from .runner import TRIGGER, run_job, run_steps

        check_transient()  # a `[retry] transient` typo fails here, not in an item
        kept = (self.record_dir, self.on_item)
        if record_dir is not None:
            self.record_dir = Path(record_dir)
        if on_item is not None:
            self.on_item = on_item
        token = TRIGGER.set(dict(trigger)) if trigger else None
        try:
            if self.steps is not None:
                run = await run_steps(self, resume=resume, record_dir=record_dir)
            else:
                run = await run_job(self, resume=resume)
            if self.keep_runs is not None:
                prune(self.records(), self.name, self.keep_runs)
                self._sweep_traces()
            return run
        finally:
            self.record_dir, self.on_item = kept
            if token is not None:
                TRIGGER.reset(token)

    def run_sync(self, **kwargs: Any) -> JobRun:
        """`run()` from synchronous code — a script, a cron entry."""
        return asyncio.run(self.run(**kwargs))

    def main(self, argv: Optional[Sequence[str]] = None, *, doc: Optional[str] = None) -> int:
        """This job as a command line; returns the exit status. Takes the
        flags ``operonx run`` has, minus the job name."""
        from operonx.cli.run import main_for

        return main_for(self, argv, doc=doc)

    def _sweep_traces(self) -> Optional[threading.Thread]:
        """Drop the traces of the runs ``keep_runs`` no longer keeps, from
        every consumer this job's runs are traced to — everything older
        than the oldest run still recorded, so traces left by an earlier
        process go too. In a thread of its own (the first sweep may have a
        year of runs to remove) and at most every :data:`TRACE_SWEEP_S`
        seconds. Returns the thread when one was started."""
        from operonx.core.loggings import LOGGER

        from .record import runs_of

        now = time.monotonic()
        if self.steps is not None or (self._swept_at and now - self._swept_at < TRACE_SWEEP_S):
            return None
        if self._sweeping is not None and self._sweeping.is_alive():
            return None
        kept = runs_of(self.records(), self.name)
        if not kept:
            return None
        try:
            consumers = [
                c for c in self.engine().trace_consumers if hasattr(c, "drop_job_runs_before")
            ]
        except Exception:  # noqa: BLE001 — a graph that will not compile is the run's to report
            return None
        self._swept_at = now
        if not consumers:
            return None
        oldest = kept[0].name
        try:
            started = JobRun.load(kept[0]).started
            since: Optional[float] = datetime.fromisoformat(started).timestamp()
        except Exception:  # noqa: BLE001 — a record without its time: the folders still sort
            since = None
        name, origin = self.name, getattr(self, "origin", "job")

        def sweep() -> None:
            for consumer in consumers:
                try:
                    consumer.drop_job_runs_before(name, oldest, origin=origin, started_at=since)
                except Exception as exc:  # noqa: BLE001 — a sink that cannot delete is not the job failing
                    LOGGER.warning(
                        "[job:%s] old traces not removed from %s: %s", name, consumer, exc
                    )

        self._sweeping = threading.Thread(target=sweep, name=f"job-traces:{name}", daemon=True)
        self._sweeping.start()
        return self._sweeping

    def records(self) -> Path:
        """Where this job's runs are recorded."""
        return (
            Path(self.record_dir)
            if self.record_dir is not None
            else default_record_dir(self.folder)
        )

    # -- describing --------------------------------------------------------

    def describe(self) -> Dict[str, Any]:
        """What the job is, for run.json and ``--list``. No secrets: only
        the names of things."""

        def shown(value: Any) -> Any:
            if value is None or isinstance(value, str):
                return value
            if isinstance(value, Path):
                return str(value)
            if isinstance(value, (list, tuple)):
                return f"{len(value)} items"
            if callable(value) and hasattr(value, "__qualname__"):
                from operonx.app.declare import ref_name

                return ref_name(value)
            return type(value).__name__

        clock = None
        if self.schedule is not None:
            clock = {**self.schedule.options, "port": self.schedule.port}
        if self.steps is not None:
            out = {
                "kind": "steps",
                "steps": [s.name for s in self.steps],
                "description": self.description,
            }
            if clock:
                out["schedule"] = clock
            return out
        out = {
            "kind": "job",
            "graph": self.graph
            if isinstance(self.graph, str)
            else getattr(self.graph, "name", None)
            or getattr(self.graph, "__name__", type(self.graph).__name__),
            "items": shown(self.items),
            "input": self.input,
            "key": self.key
            if isinstance(self.key, str)
            else (getattr(self.key, "__name__", "fn") if self.key else None),
            "output": shown(self.output),
            "reduce": None
            if self.reduce is None
            else getattr(self.reduce, "name", None) or getattr(self.reduce, "__name__", "reduce"),
            "concurrency": self.concurrency,
            "on_error": self.on_error,
            "retry": self.retry.max_attempts if self.retry is not None else None,
            "timeout": self.timeout,
            "preflight": getattr(self.preflight, "__name__", "fn")
            if callable(self.preflight)
            else list(self.preflight) or None,
            "description": self.description,
        }
        if clock:
            out["schedule"] = clock
        return out

    def __rshift__(self, other: Any) -> Any:
        raise TypeError(
            f"`{self.name} >> ...`: `>>` is for a @graph, where data flows. Entries are not "
            "wired: a job of steps lists them, steps=[a, b]"
        )

    __rrshift__ = __rshift__

    def __copy__(self) -> "Job":
        """A shallow copy whose own bound methods (an `Eval`'s ``items``)
        point at the copy, not at the job it was copied from."""
        new = object.__new__(type(self))
        new.__dict__.update(self.__dict__)
        for name, value in self.__dict__.items():
            if inspect.ismethod(value) and value.__self__ is self:
                setattr(new, name, getattr(new, value.__func__.__name__))
        return new

    def __repr__(self) -> str:
        if self.steps is not None:
            return f"{type(self).__name__}({self.name!r}, steps={[s.name for s in self.steps]})"
        d = self.describe()
        kind = type(self).__name__
        return (
            f"{kind}({self.name!r}, graph={d['graph']!r}, items={d['items']!r}, key={d['key']!r})"
        )
