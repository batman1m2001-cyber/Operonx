"""RunsOp — read a job's record, and keep files beside it (``runs:<job>``; ``V2_SYSTEM_PLAN.md``
§6 row 5, §13.2 E).

A step that reads the step before it (a report reading the score run's record) says so with a
block, so the thread is in the picture::

    scored = RunsOp.of(resource="runs:score")
    totals = summarize(run=scored["run"])

``runs:<job>`` is a resource (:mod:`operonx.providers.runs`): the folder the job keeps its
records in. A project registers one for each of its jobs when it is loaded, so the graph names
only the job; outside a project it is declared in ``resources.yaml`` (``dir:``), and the input
``record_dir`` overrides either. It reads ``<folder>/<job>/<run id>/``
(:mod:`operonx.app.jobs.record`) and gives the :class:`~operonx.app.jobs.record.JobRun`: the run
named by ``run_id``, else the job's last run. ``runs`` lists the job's runs, newest first, each
``{run_id, status, started}`` as its ``run.json`` has them, and their ids beside (``ids``):
``limit`` of them, only those older than the run ``before``, those whose files hold the key
``having``, those that ended with ``status``::

    traced = RunsOp.of(resource="runs:score", verb="runs", having="calls/a.json", limit=5)

Files a run keeps beside its record (a call's trace, an export) are its own: the verbs ``put``,
``get`` and ``list`` keep and read bytes by key under ``<folder>/<job>/<run id>/files/``, as a
``blob`` does (kind ``blob`` then; ``read`` and ``runs`` are kind ``store``)::

    RunsOp.of(resource="runs:score", verb="put", key=f"{name}.json", data=trace)   # in an item
    kept = RunsOp.of(resource="runs:score", verb="list", prefix="calls/", delimiter="/")

==========  =================================================  =======================
verb        in (and ``record_dir``, ``run_id``)                out
==========  =================================================  =======================
``read``                                                       ``run``
``runs``    ``limit``, ``before``, ``having``, ``status``          ``runs``, ``ids``
``put``    ``key``, ``data`` or ``path``, ``content_type``    ``ref``
``get``     ``key``                                            ``data``
``list``    ``prefix``, ``delimiter``                          ``refs``, ``prefixes``
==========  =================================================  =======================

``runs`` takes ``record_dir`` alone of the two. Which run: ``run_id`` when given; else, in a run of that job's item (or its ``reduce``), that job
run; else (not for ``put``) the job's last run. No run of the job yet is not a failure for
``read``: ``run`` is ``None``, as ``last_run`` gives; nor for ``runs``: the lists are empty. A run named and not there, a job whose folder
is not known, a ``put`` with no run to keep it in, or a ``get`` of a key that is not there fails
with ``not_found``; a record that cannot be read, with ``transport``. A read is idempotent; it is
not retried unless asked (``retry=``); a ``put`` is never memoised.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List, Optional

from operonx.core.configs import OpType
from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, split_shorthand_kwargs
from operonx.core.utils.common import Param

from .record import JobRun, last_run

__all__ = ["RunsOp"]

#: The resource category of a job's record.
PREFIX = "runs:"
#: What a ``runs:`` block does: read the record, list the job's runs, or keep and read a run's
#: files.
VERBS = ("read", "runs", "put", "get", "list")
#: The verbs that read the record (kind ``store``); the others are a run's files (``blob``).
RECORD_VERBS = ("read", "runs")
#: The folder of a run's own files, inside the run's folder.
FILES = "files"


def register_records(jobs: Any) -> None:
    """A project's jobs (and their steps): ``runs:<name>`` is each one's record folder, in the
    hub this process has, unless ``resources.yaml`` declares it. Nothing without a hub."""
    import operonx.providers.registry  # noqa: F401 — the `runs` category, registered
    from operonx.core.registry import ResourceHub
    from operonx.providers.runs import RunsConfig

    hub = ResourceHub._instance
    if hub is None:
        return
    for job in jobs:
        key = PREFIX + job.name
        if job.record_dir is not None and not hub.declares(key):
            hub.register(RunsConfig(dir=str(job.record_dir)), key, persist=False)
        register_records(job.steps or ())


class RunsOp(BaseOp):
    """One ``read`` of a job's record or ``runs`` listing its runs (kind ``store``), or one
    ``put``, ``get`` or ``list`` of the files a run keeps beside it (kind ``blob``)."""

    __slots__ = ["resource", "job", "verb"]

    type: OpType = "code"
    kind_default = "store"

    def __init__(
        self,
        resource: str,
        verb: str = "read",
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        **kwargs: Any,
    ):
        """Initialize RunsOp.

        Args:
            resource: ``"runs:<job>"``; a bare name is the job's (``"score"`` is ``runs:score``).
            verb: ``read`` (the record), ``runs`` (the job's runs), ``put``, ``get`` or
                ``list`` (the run's files).
            inputs: Input variable mappings.
            outputs: Output variable mappings.
            **kwargs: Additional keyword arguments for BaseOp (``retry=``, ``timeout=``...).
        """
        name = resource.removeprefix(PREFIX) if isinstance(resource, str) else ""
        if not name or ":" in name:
            raise ValueError(f"RunsOp: resource is 'runs:<job>', got {resource!r}")
        if verb not in VERBS:
            raise ValueError(f"RunsOp: verb is one of {', '.join(VERBS)}, got {verb!r}")
        if verb == "put" and kwargs.get("cache"):
            raise ValueError("RunsOp put: a write is never memoised; cache= is for a read")
        super().__init__(**kwargs)
        self.job = resource.removeprefix(PREFIX)
        self.resource = PREFIX + self.job
        self.verb = verb
        if verb not in RECORD_VERBS:
            self.kind = "blob"  # bytes kept by key, in the run's folder
        ports = self.static_ports(verb)
        self.inputs = self._merge_params(ports["in"], inputs)
        self.outputs = self._merge_params(ports["out"], outputs)
        self._set_core(getattr(self, f"_{verb}"))

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Optional[Dict[str, Dict[str, Param]]]:
        """The ports of *verb*; ``None`` without one (they differ by verb)."""
        if verb is None:
            return None
        files = verb not in RECORD_VERBS
        folder = {
            "record_dir": Param(
                type=str,
                default=None,
                description="The folder the job keeps its records in; the resource's when absent",
            )
        }
        if verb == "runs":
            return {
                "in": {
                    "limit": Param(
                        type=int,
                        default=None,
                        description="At most this many runs; all when absent",
                    ),
                    "before": Param(
                        type=str,
                        default=None,
                        description="A run id: only the runs older than it",
                    ),
                    "having": Param(
                        type=str,
                        default=None,
                        description="A file key: only the runs that keep it in their files",
                    ),
                    "status": Param(
                        type=str,
                        default=None,
                        description="Only the runs that ended so (ok, failed, stopped, running)",
                    ),
                    **folder,
                },
                "out": {
                    "runs": Param(
                        type=list,
                        description="The job's runs, newest first: {run_id, status, started} each",
                    ),
                    "ids": Param(type=list, description="Their run ids, in the same order"),
                },
            }
        where = {
            **folder,
            "run_id": Param(
                type=str,
                default=None,
                description=(
                    "The run; else the job run it runs in, else the job's last"
                    if files
                    else "The run; the job's last when absent"
                ),
            ),
        }
        if not files:
            return {
                "in": where,
                "out": {
                    "run": Param(
                        type=JobRun,
                        description="The job's run as recorded; None when it has none yet",
                    )
                },
            }
        from operonx.providers.ops.blob import BlobOp

        ports = BlobOp.static_ports(verb)
        return {"in": {**ports["in"], **where}, "out": ports["out"]}

    async def _read(
        self, record_dir: Optional[str] = None, run_id: Optional[str] = None
    ) -> Dict[str, Any]:
        folder = Path(record_dir) if record_dir else self._folder()
        return {"run": await asyncio.to_thread(self._load, folder, run_id)}

    async def _runs(
        self,
        limit: Optional[int] = None,
        before: Optional[str] = None,
        having: Optional[str] = None,
        status: Optional[str] = None,
        record_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        folder = Path(record_dir) if record_dir else self._folder()
        found = await asyncio.to_thread(self._listed, folder, limit, before, having, status)
        return {"runs": found, "ids": [r["run_id"] for r in found]}

    def _listed(
        self,
        folder: Path,
        limit: Optional[int],
        before: Optional[str],
        having: Optional[str],
        status: Optional[str],
    ) -> List[Dict[str, Any]]:
        """The job's runs, newest first; a run id sorts by when it started
        (:func:`~operonx.app.jobs.record.new_run_id`)."""
        from operonx.providers.blob.config import BlobConfig
        from operonx.providers.blob.local import LocalBlob

        from .record import runs_of

        found: List[Dict[str, Any]] = []
        for path in reversed(runs_of(folder, self.job)):
            if limit is not None and len(found) >= limit:
                break
            if before and path.name >= before:
                continue
            if having and not LocalBlob(BlobConfig(root=str(path / FILES)))._path(having).is_file():
                continue
            run = JobRun.load(path, items=False)
            if status and run.status != status:
                continue
            found.append({"run_id": run.run_id, "status": run.status, "started": run.started})
        return found

    def _folder(self) -> Path:
        """The ``runs:<job>`` resource: the folder the project (or ``resources.yaml``) gives."""
        from operonx.core.registry import ResourceHub

        hub = ResourceHub._instance
        if hub is None or not hub.declares(self.resource):
            raise FileNotFoundError(
                f"{self.resource}: no record folder for job {self.job!r}. A project gives one "
                f"to each of its jobs when it is loaded; outside one, declare {self.resource} "
                f"(dir:) in resources.yaml, or pass record_dir="
            )
        return Path(hub.get(self.resource))

    # -- the run's files ---------------------------------------------------

    def _files(self, record_dir: Optional[str], run_id: Optional[str]) -> Any:
        """The run's files, as a local blob below ``<folder>/<job>/<run>/files/``."""
        from operonx.providers.blob.config import BlobConfig
        from operonx.providers.blob.local import LocalBlob

        from .record import runs_of
        from .runner import RUN

        here = RUN.get()
        here = here[1] if here and here[0] == self.job else None  # this job's run, in an item
        if here is not None and not record_dir and not run_id:
            return LocalBlob(BlobConfig(root=str(here / FILES)))
        folder = Path(record_dir) if record_dir else self._folder()
        run_id = run_id or (here.name if here is not None else None)
        if not run_id and self.verb != "put":
            runs = runs_of(folder, self.job)
            run_id = runs[-1].name if runs else None
        if not run_id:
            raise FileNotFoundError(
                f"{self.resource}: no run to keep {self.verb!r} files in: a put runs in an item "
                f"of job {self.job!r}, or names its run_id"
            )
        path = folder / self.job / run_id
        if not (path / "run.json").is_file():
            raise FileNotFoundError(f"{self.resource}: no run {run_id!r} under {folder}")
        return LocalBlob(BlobConfig(root=str(path / FILES)))

    async def _put(
        self,
        key: str,
        data: Any = None,
        path: Optional[str] = None,
        content_type: Optional[str] = None,
        record_dir: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        files = await asyncio.to_thread(self._files, record_dir, run_id)
        raw = data.encode("utf-8") if isinstance(data, str) else data
        return {"ref": await files.put(key, raw, path, content_type)}

    async def _get(
        self, key: str, record_dir: Optional[str] = None, run_id: Optional[str] = None
    ) -> Dict[str, Any]:
        files = await asyncio.to_thread(self._files, record_dir, run_id)
        return {"data": await files.get(key)}

    async def _list(
        self,
        prefix: str = "",
        delimiter: Optional[str] = None,
        record_dir: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        files = await asyncio.to_thread(self._files, record_dir, run_id)
        return await files.listing(prefix or "", delimiter or None)

    def _load(self, folder: Path, run_id: Optional[str]) -> Optional[JobRun]:
        if not run_id:
            return last_run(folder, self.job)
        path = folder / self.job / run_id
        if not (path / "run.json").is_file():
            raise FileNotFoundError(f"{self.resource}: no run {run_id!r} under {folder}")
        return JobRun.load(path)

    @shorthand
    def of(cls, resource: str, verb: str = "read", **kwargs) -> "RunsOp":
        """Create a RunsOp with flat kwargs.

        Example::

            scored = RunsOp.of(resource="runs:score")
            kept = RunsOp.of(resource="runs:score", verb="put", key="a.json", data=text)
        """
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(resource=resource, verb=verb, inputs=input_mappings or None, **init_kwargs)

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """The job whose record this reads."""
        return {"resource": self.resource, "verb": self.verb}
