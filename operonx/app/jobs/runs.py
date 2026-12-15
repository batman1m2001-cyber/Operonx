"""RunsOp — read a job's record (``runs:<job>``, the read side; ``V2_SYSTEM_PLAN.md`` §6 row 5).

A step that reads the step before it (a report reading the score run's record) says so with a
block, so the thread is in the picture::

    scored = RunsOp.of(resource="runs:score", record_dir=record_dir)
    totals = summarize(run=scored["run"])

It reads ``<record_dir>/<job>/<run id>/`` (:mod:`operonx.app.jobs.record`) and gives the
:class:`~operonx.app.jobs.record.JobRun`: the run named by ``run_id``, else the job's last run.

=================================  ===========
in                                 out
=================================  ===========
``record_dir``, ``run_id``         ``run``
=================================  ===========

No run of the job yet is not a failure: ``run`` is ``None``, as ``last_run`` gives. A run named
and not there fails with ``not_found``; a record that cannot be read, with ``transport``. A read
is idempotent; it is not retried unless asked (``retry=``).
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
                    type=str, required=True, description="The folder the job keeps its records in"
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

    async def _read(self, record_dir: str, run_id: Optional[str] = None) -> Dict[str, Any]:
        return {"run": await asyncio.to_thread(self._load, record_dir, run_id)}

    def _load(self, record_dir: str, run_id: Optional[str]) -> Optional[JobRun]:
        if not run_id:
            return last_run(record_dir, self.job)
        path = Path(record_dir) / self.job / run_id
        if not (path / "run.json").is_file():
            raise FileNotFoundError(f"{self.resource}: no run {run_id!r} under {record_dir}")
        return JobRun.load(path)

    @shorthand
    def of(cls, resource: str, **kwargs) -> "RunsOp":
        """Create a RunsOp with flat kwargs.

        Example::

            scored = RunsOp.of(resource="runs:score", record_dir=record_dir)
        """
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(resource=resource, inputs=input_mappings or None, **init_kwargs)

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """The job whose record this reads."""
        return {"resource": self.resource, "verb": self.verb}
