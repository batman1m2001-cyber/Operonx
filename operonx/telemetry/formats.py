"""The run and score stores' formats, as a contract other programs read.

operonx writes runs and scores; other programs read them without importing operonx
(operonx-studio's app, written in Rust, reads the same files and tables). What they
rely on is written down in ``docs/contracts/stores.md`` and taken from the code here,
so the document and the stores cannot drift apart:

* the tables each SQL store creates (SQLite, Postgres, the files store's index,
  the SQLite score store), read back from a store opened on a throwaway file or
  recorded from the statements it sends;
* ClickHouse's migrations, in order (its ``schema_version`` table records how far
  a database has been brought);
* a run directory as :class:`~operonx.telemetry.consumers.local.LocalConsumer`
  writes it: the files, and the keys of ``meta.json`` and of a ``nodes.jsonl`` row.

:func:`describe` returns all of it. ``tests/internal/telemetry/test_store_formats.py``
compares it with a saved copy: a change to a format fails that test until the copy
is updated on purpose, with ``STORE_FORMAT_VERSION`` bumped when a reader written
for the old format would misread the new one (a column removed, renamed or given
another meaning). Adding a column or a key does not bump it: readers ignore what
they do not know.
"""

from __future__ import annotations

import json
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Dict, List

__all__ = ["STORE_FORMAT_VERSION", "describe"]

#: The stores' format version (see the module docstring for when it changes).
STORE_FORMAT_VERSION = 1


def _sqlite_schema(path: Path) -> List[str]:
    """Every table and index in a SQLite file, as the statements that made them."""
    conn = sqlite3.connect(str(path))
    try:
        rows = conn.execute(
            "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY type DESC, name"
        ).fetchall()
    finally:
        conn.close()
    return [_one_line(r[0]) for r in rows]


def _one_line(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).replace("( ", "(").replace(" )", ")").strip()


class _Recorder:
    """A DB-API connection that keeps the statements it is sent and returns nothing."""

    def __init__(self, sink: List[str]):
        from operonx.telemetry.runs.sql import SUMMARY_COLUMNS

        self.sink = sink
        # a table just created has every column: the store adds none
        self.description = tuple((c,) for c in SUMMARY_COLUMNS)

    def cursor(self) -> "_Recorder":
        return self

    def execute(self, sql: str, *args: Any) -> "_Recorder":
        self.sink.append(_one_line(sql))
        return self

    def fetchone(self) -> None:
        return None

    def fetchall(self) -> list:
        return []

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass

    def __enter__(self) -> "_Recorder":
        return self

    def __exit__(self, *exc: Any) -> None:
        pass


def _postgres(tmp: Path) -> List[str]:
    """What the Postgres run store creates, with its default ``operonx_`` prefix
    (recorded, not run: no server is needed)."""
    from operonx.telemetry.runs.sql import SqlRunStore

    sent: List[str] = []
    store = SqlRunStore(
        lambda: _Recorder(sent),
        media_dir=tmp / "pg-media",
        ph="%s",
        json_get=lambda col, key: f"({col}::jsonb ->> '{key}')",
        prefix="operonx_",
        real_type="DOUBLE PRECISION",
        blob_type="BYTEA",
        live=False,
    )
    del store
    return [s for s in sent if s.upper().startswith(("CREATE", "ALTER"))]


def _clickhouse() -> List[Dict[str, Any]]:
    from operonx.telemetry.runs.clickhouse import _DDL_VERSION, MIGRATIONS

    out = [
        {
            "version": 0,
            "note": "schema_version",
            "statements": [_one_line(_DDL_VERSION.format(db="{db}"))],
        }
    ]
    for version, note, statements in MIGRATIONS:
        out.append(
            {"version": version, "note": note, "statements": [_one_line(s) for s in statements]}
        )
    return out


def _run_dir(tmp: Path) -> Dict[str, Any]:
    """A run directory as the local consumer writes it, from a two-op trace."""
    from operonx.core.workflow_trace import STATUS_OK, OpExecution, UpstreamRef, WorkflowTrace
    from operonx.telemetry.consumers.local import LocalConsumer

    first = OpExecution(
        op_id="w.a#main",
        op_name="a",
        op_full_name="w.a",
        ctx=("main",),
        start_time=1.0,
        end_time=1.1,
        inputs={"x": 1},
        outputs={"y": 2},
        status=STATUS_OK,
    )
    second = OpExecution(
        op_id="w.b#main",
        op_name="b",
        op_full_name="w.b",
        ctx=("main",),
        start_time=1.1,
        end_time=1.3,
        inputs={"y": 2},
        outputs={"z": 4},
        status=STATUS_OK,
        upstreams=[
            UpstreamRef(
                from_op_id="w.a#main",
                from_op_name="a",
                from_op_full_name="w.a",
                from_key="y",
                to_key="y",
            )
        ],
    )
    trace = WorkflowTrace(
        trace_id="format-probe",
        workflow_name="w",
        started_at=1.0,
        ended_at=1.3,
        nodes=[first, second],
        metadata={"request_id": "format-probe"},
    )
    out = LocalConsumer(config={"root": tmp / "runs", "layout": "flat"}).consume(trace)
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    rows = [
        json.loads(line)
        for line in (out / "nodes.jsonl").read_text(encoding="utf-8").splitlines()
        if line
    ]
    return {
        "files": sorted(p.name for p in out.iterdir()),
        "meta_keys": sorted(meta),
        "node_keys": sorted({k for row in rows for k in row}),
    }


def describe() -> Dict[str, Any]:
    """Every store's format, taken from the code (see the module docstring)."""
    from operonx.telemetry.runs.files import FilesRunStore
    from operonx.telemetry.runs.sqlite import SqliteRunStore
    from operonx.telemetry.scores.sqlite import SqliteScoreStore

    with tempfile.TemporaryDirectory(prefix="operonx-formats-") as name:
        tmp = Path(name)
        runs = SqliteRunStore(tmp / "runs.sqlite", live=False)
        scores = SqliteScoreStore(tmp / "scores.sqlite")
        files = FilesRunStore(tmp / "files")
        out = {
            "store_format_version": STORE_FORMAT_VERSION,
            "sqlite_runs": _sqlite_schema(runs.path),
            "sqlite_scores": _sqlite_schema(scores.path),
            "files_index": _sqlite_schema(files.root / ".index.sqlite"),
            "postgres_runs": _postgres(tmp),
            "clickhouse": _clickhouse(),
            "run_dir": _run_dir(tmp),
        }
        for store in (runs, files):
            close = getattr(store, "close", None)
            if callable(close):
                close()
    return out


if __name__ == "__main__":  # pragma: no cover — print the formats
    print(json.dumps(describe(), indent=2))
