"""RunsOp — read a job's record (``runs:<job>``, the read side; ``V2_SYSTEM_PLAN.md`` §6 row 5).

A step that reads the step before it (a report reading the score run's record) says so with a
block, so the thread is in the picture::

    scored = RunsOp.of(resource="runs:score")
    totals = summarize(run=scored["run"])

``runs:<job>`` is a resource (:mod:`operonx.providers.runs`): the folder the job keeps its
records in. A project registers one for each of its jobs when it is loaded, so the graph names
only the job; outside a project it is declared in ``resources.yaml`` (``dir:``), and the input
``record_dir`` overrides either. It reads ``<folder>/<job>/<run id>/``
(:mod:`operonx.app.jobs.record`) and gives the :class:`~operonx.app.jobs.record.JobRun`: the run
named by ``run_id``, else the job's last run.

=================================  ===========
in                                 out
=================================  ===========
``record_dir``, ``run_id``         ``run``
=================================  ===========

No run of the job yet is not a failure: ``run`` is ``None``, as ``last_run`` gives. A run named
and not there, or a job whose folder is not known, fails with ``not_found``; a record that cannot
be read, with ``transport``. A read is idempotent; it is not retried unless asked (``retry=``).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, Optional

from operonx.core.configs import OpType
from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, split_shorthand_kwargs
from operonx.core.utils.common import Param

from .record import JobRun, last_run

__all__ = ["RunsOp"]

#: The resource category of a job's record.
PREFIX = "runs:"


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
    """One ``read`` of a job's record (kind ``store``, verb ``read``)."""

    __slots__ = ["resource", "job", "verb"]

    type: OpType = "code"
    kind_default = "store"

    def __init__(
        self,
        resource: str,
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        **kwargs: Any,
    ):
        """Initialize RunsOp.

        Args:
            resource: ``"runs:<job>"``; a bare name is the job's (``"score"`` is ``runs:score``).
            inputs: Input variable mappings.
            outputs: Output variable mappings.
            **kwargs: Additional keyword arguments for BaseOp (``retry=``, ``timeout=``...).
        """
        name = resource.removeprefix(PREFIX) if isinstance(resource, str) else ""
        if not name or ":" in name:
            raise ValueError(f"RunsOp: resource is 'runs:<job>', got {resource!r}")
        super().__init__(**kwargs)
        self.job = resource.removeprefix(PREFIX)
        self.resource = PREFIX + self.job
        self.verb = "read"
        ports = self.static_ports()
        self.inputs = self._merge_params(ports["in"], inputs)
        self.outputs = self._merge_params(ports["out"], outputs)
        self._set_core(self._read)

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Optional[Dict[str, Dict[str, Param]]]:
        return {
            "in": {
                "record_dir": Param(
                    type=str,
                    default=None,
                    description="The folder the job keeps its records in; the resource's when absent",
                ),
                "run_id": Param(
                    type=str,
                    default=None,
                    description="The run to read; the job's last run when absent",
                ),
            },
            "out": {
                "run": Param(
                    type=JobRun, description="The job's run as recorded; None when it has none yet"
                )
            },
        }

    async def _read(
        self, record_dir: Optional[str] = None, run_id: Optional[str] = None
    ) -> Dict[str, Any]:
        folder = Path(record_dir) if record_dir else self._folder()
        return {"run": await asyncio.to_thread(self._load, folder, run_id)}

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

    def _load(self, folder: Path, run_id: Optional[str]) -> Optional[JobRun]:
        if not run_id:
            return last_run(folder, self.job)
        path = folder / self.job / run_id
        if not (path / "run.json").is_file():
            raise FileNotFoundError(f"{self.resource}: no run {run_id!r} under {folder}")
        return JobRun.load(path)

    @shorthand
    def of(cls, resource: str, **kwargs) -> "RunsOp":
        """Create a RunsOp with flat kwargs.

        Example::

            scored = RunsOp.of(resource="runs:score")
        """
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(resource=resource, inputs=input_mappings or None, **init_kwargs)

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """The job whose record this reads."""
        return {"resource": self.resource, "verb": self.verb}
