"""The ``runs:<job>`` resource: the folder a job keeps its records in.

Its block is :class:`operonx.app.jobs.runs.RunsOp`, which reads ``<dir>/<job>/<run id>/``. A
project registers one for each of its jobs when it is loaded (``[jobs] dir``, or the job's own
``record_dir=``), so a graph that reads a record names only the job. Outside a project, or for
another project's records, it is declared like any resource::

    runs:score:
      dir: ../qc-snatcher/.operonx/jobs
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from operonx.core.utils import YamlModel

__all__ = ["RunsConfig", "create_runs"]


class RunsConfig(YamlModel):
    """Where a job's records are: ``runs:<job>``.

    Attributes:
        dir: The folder holding ``<job>/<run id>/``.
    """

    _category: ClassVar[str] = "runs"

    dir: str


def create_runs(config: RunsConfig) -> Path:
    """The folder itself."""
    return Path(config.dir)
