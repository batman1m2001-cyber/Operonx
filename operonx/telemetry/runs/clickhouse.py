"""The ClickHouse store: runs, every execution, and rollups, in one database.

Built for many runs (a call centre's month of calls) written by many
processes, and read by the studio. It is a trace consumer whose
:meth:`~ClickHouseRunStore.consume` only **enqueues**: a background
thread builds the rows, moves blobs into a :class:`MediaStore`, and
inserts in batches. A slow or down ClickHouse costs a run nothing, and
does not lose it either: a batch that is refused after its retries, and
what a full queue cannot hold, goes to files in ``unsent_dir`` and is sent
once ClickHouse takes writes again, by the same thread, behind the new runs
(see :mod:`operonx.telemetry.runs.unsent`). :attr:`ClickHouseRunStore.stats`
says what waits there. Runs are dropped, and counted, only when that
directory is full or cannot be written, or an insert hangs for so long that
memory runs to its bound (see :mod:`operonx.telemetry.writer`).

It is also *live* (``live=False`` turns it off):
:meth:`~ClickHouseRunStore.on_start` queues a ``runs`` row with status
``running``, and :meth:`~ClickHouseRunStore.on_execution` each
execution's ``nodes`` row at its final ``seq``, on a second bounded queue
of their own, so a burst of executions can never crowd a finished run out
of the first. The final write rewrites the same keys, which
``ReplacingMergeTree`` collapses: a live node row holds the same values,
and the running row is written at version 0 (``written_at`` 1970), so the
final row replaces it whichever lands first. A run whose process died
stays listed as ``running`` with the executions it finished.

Tables (in ``database``, created on first use, versioned in
``schema_version``):

* ``runs``: one row per run, the :class:`RunSummary` columns plus the
  metadata and ``meta.json``, ordered by ``(origin, name, started_at,
  trace_id)``;
* ``nodes``: one row per execution, the row every store keeps, ordered by
  ``(trace_id, seq)``;
* ``op_rollups``: one row per op per run, ordered by ``(origin, name,
  run_started, trace_id, op)``;
* ``media`` (schema version 2): one row per blob, ordered by ``sha``,
  used only with ``media="clickhouse"``;
* ``recordings`` (schema version 8): one row per recording, the newest
  save, ordered by ``recording_id``: see :class:`ClickHouseRecordingStore`.

All are ``ReplacingMergeTree`` (a retried batch collapses to one row),
partitioned by month (``media`` and ``recordings`` are not: one key, one place), and expire
on their own through ``TTL expires_at``. ``ttl_days`` unset means
operonx's per-origin retention, a number means that many days for every
origin, and ``0`` means keep forever.

Blobs (every :class:`~operonx.core.media.Media`, and any ``bytes`` or
array at ``media_threshold`` bytes or more) are content-addressed. The row
keeps ``{"$media": sha256, "mime", "size", "duration_s", "store"}``;
:attr:`ClickHouseRunStore.media` reads them back. Where they live is
``media``: ``"local"`` (the default) is a directory, ``media_dir``;
``"clickhouse"`` is the ``media`` table beside the runs, so a reader on
another host (the studio) plays the audio too — see
:class:`ClickHouseMediaStore`.

Uses ``clickhouse-connect`` over HTTP (the ``clickhouse`` extra),
imported when a client is first needed. Constructing the store does no
I/O, so a service starts even while its ClickHouse is down.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import threading
import time
import weakref
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple, Union

from operonx.core.loggings import LOGGER
from operonx.core.media_store import (
    _HEX64,
    LocalMediaStore,
    MediaInfo,
    MediaStore,
    detect_media,
)
from operonx.core.recording_store import LocalRecordingStore, Recording, RecordingStore
from operonx.telemetry.consumers.local import resolve_root
from operonx.telemetry.media import json_default
from operonx.telemetry.writer import BackgroundWriter, describe_error, error_code

from .base import RunStore, _check_by
from .model import (
    OpRollup,
    OpStats,
    Page,
    RunFilter,
    RunRecord,
    RunSummary,
    meta_of_trace,
    row_of,
    summarize,
)
from .retention import DEFAULT_RETENTION
from .sql import SUMMARY_COLUMNS
from .unsent import Rows, Stopped, Unsent

__all__ = [
    "FOREVER",
    "MIGRATIONS",
    "ClickHouseConnection",
    "ClickHouseMediaStore",
    "ClickHouseRecordingStore",
    "ClickHouseRunStore",
    "expires_at",
    "migrate",
    "node_row",
    "node_rows",
    "rollup_rows",
    "run_row",
]

#: The largest ``DateTime`` (2106-02-07): what "keep forever" expires at.
FOREVER = 4294967295

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")

# ── schema ──────────────────────────────────────────────────────────────

_DDL_VERSION = """
CREATE TABLE IF NOT EXISTS {db}.schema_version (
  version UInt32,
  note String,
  applied_at DateTime DEFAULT now()
) ENGINE = MergeTree ORDER BY version
"""

_DDL_RUNS = """
CREATE TABLE IF NOT EXISTS {db}.runs (
  trace_id String,
  workflow LowCardinality(String),
  origin LowCardinality(String),
  name LowCardinality(String),
  status LowCardinality(String),
  started_at Float64,
  duration_ms Float64,
  executions UInt32,
  ops UInt32,
  errors UInt32,
  first_error Nullable(String),
  input Nullable(String) CODEC(ZSTD(3)),
  output Nullable(String) CODEC(ZSTD(3)),
  cost_usd Nullable(Float64),
  unpriced UInt32,
  llm_calls UInt32,
  tokens_in UInt64,
  tokens_out UInt64,
  tokens_cached UInt64,
  version LowCardinality(Nullable(String)),
  version_dirty Nullable(Bool),
  environment LowCardinality(Nullable(String)),
  service LowCardinality(Nullable(String)),
  transport LowCardinality(Nullable(String)),
  variant LowCardinality(Nullable(String)),
  job LowCardinality(Nullable(String)),
  job_run Nullable(String),
  key Nullable(String),
  runbook LowCardinality(Nullable(String)),
  runbook_run Nullable(String),
  project LowCardinality(Nullable(String)),
  session_id Nullable(String),
  user_id Nullable(String),
  request_id Nullable(String),
  metadata String CODEC(ZSTD(3)),
  meta String CODEC(ZSTD(3)),
  expires_at DateTime,
  written_at DateTime64(3) DEFAULT now64(3),
  INDEX by_trace trace_id TYPE bloom_filter GRANULARITY 4,
  INDEX by_job_run job_run TYPE bloom_filter GRANULARITY 4
) ENGINE = ReplacingMergeTree(written_at)
PARTITION BY toYYYYMM(toDateTime(started_at))
ORDER BY (origin, name, started_at, trace_id)
TTL expires_at
"""

_DDL_NODES = """
CREATE TABLE IF NOT EXISTS {db}.nodes (
  trace_id String,
  seq UInt32,
  run_started Float64,
  origin LowCardinality(String),
  name LowCardinality(String),
  op_id String,
  op_name LowCardinality(String),
  op_full_name LowCardinality(String),
  op_type LowCardinality(String),
  ctx Array(String),
  start_time Float64,
  end_time Nullable(Float64),
  wall_start Nullable(Float64),
  duration_ms Float64,
  is_yield Bool,
  status LowCardinality(String),
  error Nullable(String) CODEC(ZSTD(3)),
  inputs String CODEC(ZSTD(3)),
  outputs String CODEC(ZSTD(3)),
  upstreams String CODEC(ZSTD(3)),
  expires_at DateTime,
  written_at DateTime64(3) DEFAULT now64(3)
) ENGINE = ReplacingMergeTree(written_at)
PARTITION BY toYYYYMM(toDateTime(run_started))
ORDER BY (trace_id, seq)
TTL expires_at
"""

_DDL_ROLLUPS = """
CREATE TABLE IF NOT EXISTS {db}.op_rollups (
  trace_id String,
  op LowCardinality(String),
  op_type LowCardinality(String),
  run_started Float64,
  origin LowCardinality(String),
  name LowCardinality(String),
  count UInt32,
  total_ms Float64,
  max_ms Float64,
  errors UInt32,
  cost_usd Nullable(Float64),
  unpriced UInt32,
  tokens_in UInt64,
  tokens_out UInt64,
  samples Array(Float64),
  exact Bool,
  expires_at DateTime,
  written_at DateTime64(3) DEFAULT now64(3),
  INDEX by_trace trace_id TYPE bloom_filter GRANULARITY 4
) ENGINE = ReplacingMergeTree(written_at)
PARTITION BY toYYYYMM(toDateTime(run_started))
ORDER BY (origin, name, run_started, trace_id, op)
TTL expires_at
"""

# One row per blob. Not partitioned: ReplacingMergeTree collapses rows only
# within a partition, and the same sha written by two runs a month apart
# must stay one blob. The version is expires_at, so a later run's put
# extends the expiry instead of losing to the older row. Small granules:
# a read is a point lookup by sha, and the default 10 MB granule would
# decompress ~100 clips to return one.
_DDL_MEDIA = """
CREATE TABLE IF NOT EXISTS {db}.media (
  sha String,
  mime LowCardinality(String),
  size UInt64,
  data String CODEC(ZSTD(3)),
  expires_at DateTime,
  created DateTime64(3) DEFAULT now64(3)
) ENGINE = ReplacingMergeTree(expires_at)
ORDER BY sha
TTL expires_at
SETTINGS index_granularity = 256, index_granularity_bytes = 1048576
"""

# Schema version 3: the score store's tables (operonx.telemetry.scores), in
# the same database. Experiments and their items are kept forever; scores
# expire through expires_at (online scores after a year, the rest never).
# Every table's version column is written_at, so the row written last wins;
# a score's ORDER BY holds created_at, so a re-written score (a human edit)
# can sit in another part or partition — readers dedupe by score_id.
_DDL_EXPERIMENTS = """
CREATE TABLE IF NOT EXISTS {db}.experiments (
  experiment_id String,
  project LowCardinality(String),
  eval LowCardinality(String),
  dataset LowCardinality(String),
  dataset_version String,
  split LowCardinality(Nullable(String)),
  graph LowCardinality(String),
  code_version LowCardinality(Nullable(String)),
  version_dirty Nullable(Bool),
  graph_hash String,
  config_hash String,
  evaluators_hash String,
  operonx_version LowCardinality(String),
  variant Nullable(String),
  repeats UInt16,
  baseline_id Nullable(String),
  status LowCardinality(String),
  started_at Float64,
  ended_at Nullable(Float64),
  cases UInt32,
  errored UInt32,
  cost_usd Nullable(Float64),
  judge_cost_usd Nullable(Float64),
  p50_ms Nullable(Float64),
  p95_ms Nullable(Float64),
  metrics String CODEC(ZSTD(3)),
  gate String CODEC(ZSTD(3)),
  metadata String CODEC(ZSTD(3)),
  written_at DateTime64(3) DEFAULT now64(3)
) ENGINE = ReplacingMergeTree(written_at)
ORDER BY (project, eval, started_at, experiment_id)
"""

_DDL_EXPERIMENT_ITEMS = """
CREATE TABLE IF NOT EXISTS {db}.experiment_items (
  experiment_id String,
  case_id String,
  repeat UInt16,
  case_hash String,
  trace_id Nullable(String),
  status LowCardinality(String),
  ms Float64,
  cost_usd Nullable(Float64),
  tokens_in UInt64,
  tokens_out UInt64,
  passed Nullable(Bool),
  tags Array(LowCardinality(String)),
  cluster Nullable(String),
  output String CODEC(ZSTD(3)),
  error Nullable(String) CODEC(ZSTD(3)),
  written_at DateTime64(3) DEFAULT now64(3)
) ENGINE = ReplacingMergeTree(written_at)
ORDER BY (experiment_id, case_id, repeat)
"""

_DDL_SCORES = """
CREATE TABLE IF NOT EXISTS {db}.scores (
  score_id String,
  target LowCardinality(String),
  trace_id Nullable(String),
  op_id Nullable(String),
  session_id Nullable(String),
  experiment_id Nullable(String),
  pair_experiment_id Nullable(String),
  case_id Nullable(String),
  repeat Nullable(UInt16),
  origin LowCardinality(String),
  name LowCardinality(String),
  score_name LowCardinality(String),
  evaluator_version String,
  source LowCardinality(String),
  data_type LowCardinality(String),
  value Nullable(Float64),
  passed Nullable(Bool),
  label LowCardinality(Nullable(String)),
  reason String CODEC(ZSTD(3)),
  judge_trace_id Nullable(String),
  cost_usd Nullable(Float64),
  author LowCardinality(Nullable(String)),
  rule LowCardinality(Nullable(String)),
  queue LowCardinality(Nullable(String)),
  snapshot String CODEC(ZSTD(3)),
  metadata String CODEC(ZSTD(3)),
  created_at Float64,
  expires_at DateTime,
  written_at DateTime64(3) DEFAULT now64(3),
  INDEX by_trace trace_id TYPE bloom_filter GRANULARITY 4,
  INDEX by_exp experiment_id TYPE bloom_filter GRANULARITY 4
) ENGINE = ReplacingMergeTree(written_at)
PARTITION BY toYYYYMM(toDateTime(created_at))
ORDER BY (origin, name, score_name, created_at, score_id)
TTL expires_at
"""

_DDL_JUDGE_CACHE = """
CREATE TABLE IF NOT EXISTS {db}.judge_cache (
  key String,
  verdict String CODEC(ZSTD(3)),
  expires_at DateTime,
  written_at DateTime64(3) DEFAULT now64(3)
) ENGINE = ReplacingMergeTree(written_at)
ORDER BY key
TTL expires_at
"""

# Schema version 8: one row per recording a run's $clip references name. The
# version column is written_at, so the newest save wins; not partitioned, as
# ``media`` is not, so saves of one id a month apart still collapse.
_DDL_RECORDINGS = """
CREATE TABLE IF NOT EXISTS {db}.recordings (
  recording_id String,
  sha String,
  blobs Array(String),
  parts String CODEC(ZSTD(3)),
  expires_at DateTime,
  written_at DateTime64(3) DEFAULT now64(3)
) ENGINE = ReplacingMergeTree(written_at)
ORDER BY recording_id
TTL expires_at
"""

#: ``(version, note, statements)``, applied in order on first use. A new
#: version appends here and must be idempotent (``ADD COLUMN IF NOT
#: EXISTS``): two processes may migrate at once.
MIGRATIONS: List[Tuple[int, str, List[str]]] = [
    (1, "runs, nodes and op_rollups", [_DDL_RUNS, _DDL_NODES, _DDL_ROLLUPS]),
    (2, "media", [_DDL_MEDIA]),
    (
        3,
        "experiments, experiment_items, scores, judge_cache",
        [_DDL_EXPERIMENTS, _DDL_EXPERIMENT_ITEMS, _DDL_SCORES, _DDL_JUDGE_CACHE],
    ),
    (
        4,
        "nodes: attempt, attrs, inputs_from",
        [
            "ALTER TABLE {db}.nodes ADD COLUMN IF NOT EXISTS attempt UInt16 DEFAULT 1",
            "ALTER TABLE {db}.nodes ADD COLUMN IF NOT EXISTS attrs String DEFAULT '' CODEC(ZSTD(3))",
            "ALTER TABLE {db}.nodes ADD COLUMN IF NOT EXISTS inputs_from String DEFAULT ''",
        ],
    ),
    (
        5,
        "runs: input, output",
        [
            "ALTER TABLE {db}.runs ADD COLUMN IF NOT EXISTS input Nullable(String) CODEC(ZSTD(3)) AFTER first_error",
            "ALTER TABLE {db}.runs ADD COLUMN IF NOT EXISTS output Nullable(String) CODEC(ZSTD(3)) AFTER input",
        ],
    ),
    (
        # a new column with no default is a change of the table's description only: no part is
        # rewritten, and a writer that does not name it (an older operonx) leaves it NULL
        6,
        "runs: environment",
        [
            "ALTER TABLE {db}.runs ADD COLUMN IF NOT EXISTS environment LowCardinality(Nullable(String)) AFTER version_dirty",
        ],
    ),
    (
        # the type of a node's failure (`timeout`, `invalid`...: V2_BLOCK_CONTRACTS §1.3); a row
        # an older writer inserts, or one that did not fail, keeps the default ''
        7,
        "nodes: failed",
        [
            "ALTER TABLE {db}.nodes ADD COLUMN IF NOT EXISTS failed LowCardinality(String) DEFAULT ''",
        ],
    ),
    (8, "recordings", [_DDL_RECORDINGS]),
]


def migrate(ch: Any, database: str) -> int:
    """Bring *database* to the newest schema version; return it. Creates
    the database only when it is missing: a user granted only tables in an
    existing database may not run ``CREATE DATABASE``, even ``IF NOT
    EXISTS``. Every store on the database (runs, scores) migrates through
    here, so the chain is one."""
    if not ch.query(f"EXISTS DATABASE {database}").result_rows[0][0]:
        ch.command(f"CREATE DATABASE IF NOT EXISTS {database}")
    ch.command(_DDL_VERSION.format(db=database))
    rows = ch.query(f"SELECT max(version) FROM {database}.schema_version").result_rows
    current = int((rows[0][0] if rows else 0) or 0)
    for version, note, statements in MIGRATIONS:
        if version <= current:
            continue
        for sql in statements:
            ch.command(sql.format(db=database))
        ch.insert(f"{database}.schema_version", [[version, note]], column_names=["version", "note"])
        current = version
    return current


# ── rows ────────────────────────────────────────────────────────────────

RUN_COLUMNS: Tuple[str, ...] = tuple(c for c in SUMMARY_COLUMNS if c != "location") + (
    "meta",
    "expires_at",
)
_SUMMARY_READ = tuple(c for c in SUMMARY_COLUMNS if c != "location")
NODE_COLUMNS: Tuple[str, ...] = (
    "trace_id", "seq", "run_started", "origin", "name", "op_id", "op_name",
    "op_full_name", "op_type", "ctx", "start_time", "end_time", "wall_start",
    "duration_ms", "is_yield", "status", "error", "inputs", "outputs",
    "upstreams", "expires_at", "attempt", "attrs", "inputs_from", "failed",
)  # fmt: skip
_NODE_READ = (
    "op_id", "op_name", "op_full_name", "ctx", "start_time", "end_time",
    "wall_start", "duration_ms", "op_type", "is_yield", "status", "error",
    "inputs", "outputs", "upstreams", "attempt", "attrs", "inputs_from", "failed",
)  # fmt: skip
ROLLUP_COLUMNS: Tuple[str, ...] = (
    "trace_id", "op", "op_type", "run_started", "origin", "name", "count",
    "total_ms", "max_ms", "errors", "cost_usd", "unpriced", "tokens_in",
    "tokens_out", "samples", "exact", "expires_at",
)  # fmt: skip
MEDIA_COLUMNS: Tuple[str, ...] = ("sha", "mime", "size", "data", "expires_at")
RECORDING_COLUMNS: Tuple[str, ...] = ("recording_id", "sha", "blobs", "parts", "expires_at")
_ROLLUP_READ = (
    "trace_id", "op", "op_type", "count", "total_ms", "max_ms", "errors",
    "cost_usd", "unpriced", "tokens_in", "tokens_out", "samples", "exact",
)  # fmt: skip

_ORDER_SQL = {
    "started_desc": "started_at DESC, trace_id DESC",
    "started_asc": "started_at ASC, trace_id ASC",
    "duration_desc": "duration_ms DESC, trace_id DESC",
    "cost_desc": "isNull(cost_usd) ASC, cost_usd DESC, trace_id DESC",
    "errors_desc": "errors DESC, started_at DESC",
}


def _to_json(value: Any, default: Any = str) -> str:
    """JSON text: orjson (dataclasses go to *default*, so a ``Media`` is
    seen whole), then the stdlib for anything orjson declines (an int past
    64 bits)."""
    import orjson

    try:
        return orjson.dumps(
            value,
            default=default,
            option=orjson.OPT_NON_STR_KEYS | orjson.OPT_PASSTHROUGH_DATACLASS,
        ).decode("utf-8")
    except Exception:  # noqa: BLE001
        pass
    try:
        return json.dumps(value, default=default, ensure_ascii=False)
    except Exception:  # noqa: BLE001 — tuple keys, a cycle: say so, never fail the run
        return json.dumps({"$unserializable": type(value).__name__})


def _loads(text: Any) -> Any:
    if not text:
        return None
    try:
        import orjson

        return orjson.loads(text)
    except Exception:  # noqa: BLE001
        return json.loads(text)


def expires_at(started_at: float, origin: str, ttl_days: Optional[float]) -> int:
    """When a run's rows expire, as epoch seconds. ``ttl_days`` unset: the
    origin's :data:`DEFAULT_RETENTION` (an origin it does not name is
    kept); ``0``: forever."""
    days = DEFAULT_RETENTION.get(origin) if ttl_days is None else ttl_days
    if not days:
        return FOREVER
    start = started_at if started_at and started_at > 0 else time.time()
    return int(min(FOREVER, start + float(days) * 86400.0))


def run_row(summary: RunSummary, meta: Dict[str, Any], expires: int) -> List[Any]:
    """A summary as a ``runs`` row, in :data:`RUN_COLUMNS` order."""
    out: List[Any] = []
    for col in RUN_COLUMNS:
        if col == "metadata":
            out.append(
                json.dumps(summary.metadata or {}, default=str, sort_keys=True, ensure_ascii=False)
            )
        elif col == "meta":
            out.append(json.dumps(meta or {}, default=str, ensure_ascii=False))
        elif col == "expires_at":
            out.append(expires)
        elif col == "version_dirty":
            out.append(None if summary.version_dirty is None else bool(summary.version_dirty))
        elif col in ("first_error", "input", "output", "cost_usd"):
            out.append(getattr(summary, col))
        else:
            value = getattr(summary, col)
            if col in ("started_at", "duration_ms"):
                value = float(value or 0.0)
            elif col in ("workflow", "origin", "name", "status", "trace_id"):
                value = str(value or "")
            elif isinstance(value, bool) or col in (
                "executions", "ops", "errors", "unpriced", "llm_calls",
                "tokens_in", "tokens_out", "tokens_cached",
            ):  # fmt: skip
                value = int(value or 0)
            elif value is not None:
                value = str(value)
            out.append(value)
    return out


def node_rows(
    summary: RunSummary,
    rows: Sequence[Dict[str, Any]],
    expires: int,
    default: Any = str,
) -> List[List[Any]]:
    """A run's rows (the shape ``nodes.jsonl`` holds) as ``nodes`` rows.
    Values are serialised here, with *default* for what JSON cannot hold
    (:func:`~operonx.telemetry.media.json_default` offloads blobs)."""
    return [node_row(summary, seq, r, expires, default) for seq, r in enumerate(rows)]


def node_row(
    summary: RunSummary, seq: int, r: Dict[str, Any], expires: int, default: Any = str
) -> List[Any]:
    """One row (the shape ``nodes.jsonl`` holds) as a ``nodes`` row at *seq*:
    its index in the run's ``nodes``, so a row written while the run goes
    and the same row in the final insert share a key and collapse."""
    end, wall = r.get("end_time"), r.get("wall_start")
    attrs = r.get("attrs")
    return [
        summary.trace_id,
        seq,
        float(summary.started_at or 0.0),
        summary.origin or "",
        summary.name or "",
        str(r.get("op_id") or ""),
        str(r.get("op_name") or ""),
        str(r.get("op_full_name") or ""),
        str(r.get("op_type") or ""),
        [str(c) for c in (r.get("ctx") or [])],
        float(r.get("start_time") or 0.0),
        float(end) if isinstance(end, (int, float)) else None,
        float(wall) if isinstance(wall, (int, float)) else None,
        float(r.get("duration_ms") or 0.0),
        bool(r.get("is_yield")),
        str(r.get("status") or "ok"),
        None if r.get("error") is None else str(r.get("error")),
        "" if "inputs" not in r else _to_json(r.get("inputs"), default),
        _to_json(r.get("outputs"), default),
        _to_json(r.get("upstreams") or [], default),
        expires,
        int(r.get("attempt") or 1),
        _to_json(attrs, default) if attrs else "",
        str(r.get("inputs_from") or ""),
        str(r.get("failed") or ""),
    ]


def rollup_rows(summary: RunSummary, rollups: Sequence[OpRollup], expires: int) -> List[List[Any]]:
    """A run's per-op rollups as ``op_rollups`` rows."""
    return [
        [
            summary.trace_id,
            r.op,
            r.op_type or "",
            float(summary.started_at or 0.0),
            summary.origin or "",
            summary.name or "",
            int(r.count),
            float(r.total_ms),
            float(r.max_ms),
            int(r.errors),
            r.cost_usd,
            int(r.unpriced),
            int(r.tokens_in),
            int(r.tokens_out),
            [round(float(x), 3) for x in r.samples],
            bool(r.exact),
            expires,
        ]
        for r in rollups
    ]


def summary_of(row: Sequence[Any]) -> RunSummary:
    d = dict(zip(_SUMMARY_READ, row))
    d["metadata"] = _loads(d.get("metadata")) or {}
    if d.get("version_dirty") is not None:
        d["version_dirty"] = bool(d["version_dirty"])
    return RunSummary.from_dict(d)


def node_of(row: Sequence[Any]) -> Dict[str, Any]:
    """A ``nodes`` row back as the row every store returns: the keys a
    record left at their default (``attempt``, ``attrs``, ``inputs_from``, ``failed``)
    absent, as :func:`~.model.row_of` writes them."""
    d = dict(zip(_NODE_READ, row))
    d["ctx"] = list(d["ctx"] or [])
    d["is_yield"] = bool(d["is_yield"])
    for key in ("inputs", "outputs"):
        d[key] = _loads(d[key])
    d["upstreams"] = _loads(d["upstreams"]) or []
    attempt, attrs, inputs_from = d.pop("attempt"), d.pop("attrs"), d.pop("inputs_from")
    if attempt and int(attempt) != 1:
        d["attempt"] = int(attempt)
    if attrs:
        d["attrs"] = _loads(attrs)
    if inputs_from:
        d["inputs_from"] = inputs_from
        d.pop("inputs", None)
    failed = d.pop("failed")
    if failed:
        d["failed"] = failed
    return d


# ── media in ClickHouse ─────────────────────────────────────────────────

#: A blob is written with this much expiry beyond the run that wrote it,
#: so a later run sharing it is skipped (no re-insert) for up to a day and
#: the blob still outlives every run that references it.
_MEDIA_SLACK = 86400


class _MediaBatch:
    """Blobs waiting for the next ``media`` insert, by sha."""

    __slots__ = ("rows", "bytes", "expires")

    def __init__(self, expires: int):
        self.rows: Dict[str, List[Any]] = {}
        self.bytes = 0
        self.expires = expires


class ClickHouseMediaStore(MediaStore):
    """Blobs in the ``media`` table of a :class:`ClickHouseRunStore`'s
    database, through its client — what ``media="clickhouse"`` gives.

    Writes ride the run store's batches: while the writer thread builds a
    batch, :meth:`put` only collects the blob, and the batch inserts the
    blobs once (one ``media`` insert, before ``nodes``, so a listed
    execution's blob is there). A batch whose blobs pass ``batch_bytes``
    inserts what it has collected after the run that crossed it and
    carries on, so the blob bytes held at once stay under ``batch_bytes``
    plus one run's, however media-heavy the batch. A ``put`` outside a
    batch inserts at once.

    A sha this process already wrote (a bounded LRU of ``seen`` shas) is
    not written again: the callbot repeats the same TTS clips call after
    call. Each row's ``expires_at`` is the run's expiry plus a day; a
    later run whose expiry passes what was written re-puts the blob, and
    ``ReplacingMergeTree(expires_at)`` keeps the longest-lived row.

    :meth:`get` reads ``data`` by ``sha`` with ``LIMIT 1``: every row of
    one sha holds the same bytes (they are what it hashes), so neither
    ``FINAL`` nor ``argMax`` is needed to read the right ones.
    """

    name = "clickhouse"

    def __init__(self, owner: "ClickHouseRunStore", seen: int = 4096, batch_bytes: int = 32 << 20):
        self._owner = owner
        self.seen_max = max(0, int(seen))
        self.batch_bytes = max(1, int(batch_bytes))
        self._seen: "OrderedDict[str, int]" = OrderedDict()  # sha → expiry written
        self._lock = threading.Lock()
        self._local = threading.local()
        self.stats: Dict[str, int] = {"written": 0, "bytes": 0, "skipped": 0}

    @property
    def _table(self) -> str:
        return f"{self._owner.database}.media"

    # -- batching ------------------------------------------------------------

    @contextmanager
    def batch(self) -> Iterator[_MediaBatch]:
        """Collect this thread's puts until :meth:`flush` inserts them.
        Nothing collected outlives the block: a failed batch is rebuilt,
        and its blobs collected again, on retry."""
        prev = getattr(self._local, "batch", None)
        b = _MediaBatch(self._default_expiry())
        self._local.batch = b
        try:
            yield b
        finally:
            self._local.batch = prev

    def expire_with(self, expires: int) -> None:
        """Blobs this thread puts next belong to a run expiring at *expires*."""
        b = getattr(self._local, "batch", None)
        if b is not None:
            b.expires = int(expires)

    def flush(self, full_only: bool = False) -> None:
        """Insert what this thread's batch has collected; with *full_only*,
        only once it holds ``batch_bytes`` or more."""
        b = getattr(self._local, "batch", None)
        if b is not None and b.rows and (not full_only or b.bytes >= self.batch_bytes):
            self._write(b)

    def _default_expiry(self) -> int:
        return expires_at(time.time(), "", self._owner.ttl_days)

    def _write(self, b: _MediaBatch) -> None:
        rows = list(b.rows.values())
        sent = self._owner._insert("media", rows, MEDIA_COLUMNS)
        with self._lock:
            for row in rows if sent else ():
                sha, written = row[0], row[4]
                if self._seen.get(sha, -1) < written:
                    self._seen[sha] = written
                self._seen.move_to_end(sha)
            while len(self._seen) > self.seen_max:
                self._seen.popitem(last=False)
            if sent:
                self.stats["written"] += len(rows)
                self.stats["bytes"] += b.bytes
        b.rows.clear()
        b.bytes = 0

    # -- the MediaStore contract ------------------------------------------------

    def put(self, data: bytes, info: Optional[MediaInfo] = None) -> str:
        data = bytes(data)
        sha = hashlib.sha256(data).hexdigest()
        b = getattr(self._local, "batch", None)
        wanted = b.expires if b is not None else self._default_expiry()
        with self._lock:
            have = self._seen.get(sha)
            if have is not None:
                self._seen.move_to_end(sha)
                if have >= wanted:
                    self.stats["skipped"] += 1
                    return sha
        expiry = FOREVER if wanted >= FOREVER else min(FOREVER, wanted + _MEDIA_SLACK)
        if b is None:
            one = _MediaBatch(expiry)
            self._add(one, sha, data, info, expiry)
            self._write(one)
            return sha
        if sha in b.rows:
            b.rows[sha][4] = max(b.rows[sha][4], expiry)
            return sha
        # never insert from here: put runs inside orjson's default= hook,
        # which would swallow a failed insert. The batch flushes between runs.
        self._add(b, sha, data, info, expiry)
        return sha

    @staticmethod
    def _add(b: _MediaBatch, sha: str, data: bytes, info: Optional[MediaInfo], expiry: int) -> None:
        mime = (info or detect_media(data)).mime
        b.rows[sha] = [sha, mime, len(data), data, expiry]
        b.bytes += len(data)

    def keep(self, data: bytes, info: Optional[MediaInfo], expires: int) -> str:
        """:meth:`put` for a blob that must be there afterwards, until
        *expires*, whichever process wrote it or pruned it: the table is
        asked, not this process's memory of it. Inserts at once."""
        data = bytes(data)
        sha = hashlib.sha256(data).hexdigest()
        have = self._owner._query(
            f"SELECT toUnixTimestamp(max(expires_at)) FROM {self._table} WHERE sha = {{s:String}}",
            {"s": sha},
        )
        if have and int(have[0][0] or 0) >= expires:
            return sha
        expiry = FOREVER if expires >= FOREVER else min(FOREVER, expires + _MEDIA_SLACK)
        one = _MediaBatch(expiry)
        self._add(one, sha, data, info, expiry)
        self._write(one)
        return sha

    def get(self, sha: str) -> Optional[bytes]:
        if not isinstance(sha, str) or not _HEX64.match(sha):
            return None
        rows = (
            self._owner._client()
            .query(
                f"SELECT data FROM {self._table} WHERE sha = {{s:String}} LIMIT 1",
                parameters={"s": sha},
                column_formats={"data": "bytes"},
            )
            .result_rows
        )
        return bytes(rows[0][0]) if rows else None

    def exists(self, sha: str) -> bool:
        if not isinstance(sha, str) or not _HEX64.match(sha):
            return False
        rows = self._owner._query(
            f"SELECT 1 FROM {self._table} WHERE sha = {{s:String}} LIMIT 1", {"s": sha}
        )
        return bool(rows)

    def delete(self, sha: str) -> bool:
        return self.delete_many([sha]) > 0

    def delete_many(self, shas: Sequence[str]) -> int:
        """Lightweight ``DELETE`` of *shas*, one statement per 5000."""
        shas = [s for s in shas if isinstance(s, str) and _HEX64.match(s)]
        gone = 0
        for i in range(0, len(shas), 5000):
            chunk = shas[i : i + 5000]
            found = self._owner._query(
                f"SELECT count(DISTINCT sha) FROM {self._table} WHERE sha IN {{s:Array(String)}}",
                {"s": chunk},
            )
            n = int(found[0][0]) if found else 0
            if n:
                self._owner._command(
                    f"DELETE FROM {self._table} WHERE sha IN {{s:Array(String)}}", {"s": chunk}
                )
            gone += n
        with self._lock:
            for s in shas:
                self._seen.pop(s, None)
        return gone

    def keys(self) -> Iterator[Tuple[str, float]]:
        rows = self._owner._query(
            f"SELECT sha, toFloat64(max(created)) FROM {self._table} GROUP BY sha ORDER BY sha"
        )
        for sha, written in rows:
            yield sha, float(written)


class ClickHouseRecordingStore(RecordingStore):
    """Recordings in the ``recordings`` table of a
    :class:`ClickHouseRunStore`'s database, their audio in that store's
    ``media`` — what its ``recordings`` gives.

    A row expires by the rule its runs and blobs do: ``ttl_days`` from the
    save, ``0`` never, unset the *origin*'s default (none named: never).
    Every write is made before the call returns, and a failed one raises:
    nothing here goes through the run store's queues."""

    def __init__(self, owner: "ClickHouseRunStore"):
        self._owner = owner
        self.media = owner.media

    @property
    def _table(self) -> str:
        return f"{self._owner.database}.recordings"

    def _expiry(self, origin: str) -> int:
        return expires_at(time.time(), origin, self._owner.ttl_days)

    def _put_blob(self, data: bytes, info: MediaInfo, origin: str) -> str:
        if isinstance(self.media, ClickHouseMediaStore):
            return self.media.keep(data, info, self._expiry(origin))
        return self.media.put(data, info)

    def put(self, recording: Recording, origin: str = "") -> None:
        row = [
            recording.id,
            recording.sha,
            recording.blobs(),
            recording.index(),
            self._expiry(origin),
        ]
        self._owner._insert("recordings", [row], RECORDING_COLUMNS)

    def get(self, recording_id: str) -> Optional[Recording]:
        rows = self._owner._query(
            f"SELECT sha, parts FROM {self._table} FINAL WHERE recording_id = {{r:String}} LIMIT 1",
            {"r": recording_id},
        )
        return Recording.from_index(recording_id, rows[0][0], rows[0][1]) if rows else None

    def blobs(self) -> Set[str]:
        rows = self._owner._query(f"SELECT DISTINCT arrayJoin(blobs) FROM {self._table} FINAL")
        return {r[0] for r in rows}


# ── the connection ──────────────────────────────────────────────────────


#: Open connections of this process, for the locks a fork copies.
_CONNECTIONS: "weakref.WeakSet[ClickHouseConnection]" = weakref.WeakSet()


def _after_fork() -> None:
    """In a forked child: a lock that a thread of the parent held at the
    fork would never be let go here."""
    for connection in list(_CONNECTIONS):
        connection._new_locks()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


class ClickHouseConnection:
    """One database through ``clickhouse-connect`` over HTTP: the client is
    opened on first use (constructing does no I/O, so a service starts
    while its ClickHouse is down), again in a forked child, and the
    database is migrated once per client (:func:`migrate`). ``client=``
    takes a ready client (anything with ``query``, ``command`` and
    ``insert`` the way ``clickhouse_connect``'s has): tests hand in a fake.
    The run store and the score store share it."""

    def _connect_init(
        self,
        *,
        host: str,
        port: int,
        user: str,
        password: str,
        database: str,
        secure: bool,
        timeout: float,
        client: Any,
    ) -> None:
        if not _IDENT.match(database or ""):
            raise ValueError(f"database {database!r} is not a plain identifier")
        self.host = host or "localhost"
        self.port = int(port or (8443 if secure else 8123))
        self.user = user or "default"
        self.password = password or ""
        self.database = database
        self.secure = bool(secure)
        self.timeout = float(timeout)
        self._given_client = client
        self._ch = client
        self._ch_pid = os.getpid()
        self._ready = False
        self._new_locks()
        _CONNECTIONS.add(self)

    def _new_locks(self) -> None:
        self._lock = threading.RLock()

    def _client(self) -> Any:
        if self._ch is None or (self._given_client is None and self._ch_pid != os.getpid()):
            with self._lock:
                if self._ch is None or self._ch_pid != os.getpid():
                    try:
                        import clickhouse_connect
                    except ImportError as exc:  # pragma: no cover — the extra's absence
                        raise ImportError(
                            'the clickhouse stores need: pip install "operonx[clickhouse]"'
                        ) from exc
                    self._ch = clickhouse_connect.get_client(
                        host=self.host,
                        port=self.port,
                        username=self.user,
                        password=self.password,
                        secure=self.secure,
                        connect_timeout=self.timeout,
                        send_receive_timeout=max(self.timeout, 30.0),
                        autogenerate_session_id=False,
                    )
                    self._ch_pid = os.getpid()
                    self._ready = False
        if not self._ready:
            with self._lock:
                if not self._ready:
                    self._migrate(self._ch)
                    self._ready = True
        return self._ch

    def _migrate(self, ch: Any) -> int:
        """Create what is missing; apply migrations newer than recorded."""
        return migrate(ch, self.database)

    def schema_version(self) -> int:
        rows = self._query(f"SELECT max(version) FROM {self.database}.schema_version")
        return int(rows[0][0] or 0)

    def _query(self, sql: str, params: Optional[Dict[str, Any]] = None) -> List[Sequence[Any]]:
        return list(self._client().query(sql, parameters=params or None).result_rows)

    def _command(self, sql: str, params: Optional[Dict[str, Any]] = None) -> Any:
        return self._client().command(sql, parameters=params or None)

    def _insert(self, table: str, rows: List[List[Any]], columns: Sequence[str]) -> bool:
        """Insert *rows*; ``True`` once the server has them."""
        if rows:
            self._client().insert(
                f"{self.database}.{table}",
                rows,
                column_names=list(columns),
                settings={"async_insert": 1, "wait_for_async_insert": 1},
            )
        return True

    def _close_client(self) -> None:
        ch, self._ch = self._ch, None
        if ch is not None and self._given_client is None:
            try:
                ch.close()
            except Exception:  # noqa: BLE001
                pass


# ── the store ───────────────────────────────────────────────────────────


class _Live:
    """A live run's start, or one of its executions, on the writer's queue."""

    __slots__ = ("kind", "trace", "seq", "execution")

    def __init__(self, kind: str, trace: Any, seq: int = 0, execution: Any = None):
        self.kind = kind
        self.trace = trace
        self.seq = seq
        self.execution = execution


#: A running row's ``written_at``: the ``ReplacingMergeTree`` version every
#: final row beats, whichever is inserted first.
_VERSION_ZERO = datetime.fromtimestamp(0, tz=timezone.utc)

#: Server errors about what a row holds: values that cannot be parsed or
#: converted, are out of range, or are too large.
_CONTENT_CODES = frozenset({6, 26, 27, 38, 41, 69, 70, 72, 117, 131, 321, 349})
#: Server errors about the store: timeouts, overload, memory, too many
#: parts, read-only, a missing table, no access.
_STORE_CODES = frozenset(
    {60, 81, 159, 164, 202, 209, 210, 236, 241, 242, 243, 252, 319, 497, 516, 999}
)


def _is_refusal(exc: BaseException) -> Optional[bool]:
    """Whether an insert failed for what its rows hold (``True``), for the
    state of the store (``False``), or for a reason not known here."""
    code = error_code(exc)
    if code in _CONTENT_CODES:
        return True
    if code in _STORE_CODES or isinstance(exc, (OSError, ImportError)):
        return False
    kind = type(exc).__name__  # the driver's own, which is not imported here
    if isinstance(exc, (TypeError, ValueError, OverflowError, struct.error)) or kind == "DataError":
        return True
    return False if kind == "OperationalError" and code is None else None


#: At most this much of the kept rows (an estimate, in bytes) in one insert.
_SEND_PIECE = 4 << 20


def _pieces(rows: List[List[Any]], most: int) -> Iterator[List[List[Any]]]:
    """*rows* in runs of about *most* bytes of their text and bytes."""
    piece: List[List[Any]] = []
    size = 0
    for row in rows:
        piece.append(row)
        size += 64 + sum(len(v) for v in row if isinstance(v, (str, bytes)))
        if size >= most:
            yield piece
            piece, size = [], 0
    if piece:
        yield piece


class ClickHouseRunStore(ClickHouseConnection, RunStore):
    """See the module docstring.

    ``client=`` takes a ready client (anything with ``query``,
    ``command`` and ``insert`` the way ``clickhouse_connect``'s has):
    tests hand in a fake. ``read_timeout`` is how long a read waits for
    this process's queued runs to land first.

    ``media`` is where blobs go: ``"local"`` (the default) a directory,
    ``media_dir``; ``"clickhouse"`` the ``media`` table, written in the
    same batches as the runs (``media_dir`` is then unused, and
    ``media_batch_bytes`` caps the blob bytes one insert carries); or a
    :class:`~operonx.core.media_store.MediaStore` of your own.

    ``live`` (the default) writes a run while it goes, on ``live_writer``
    (bounded at :attr:`live_queue_size` items; past it, live rows are
    dropped and counted, and the final write still has them all).

    ``unsent_dir`` is where finished runs wait when ClickHouse refuses
    them, a directory per database in it (default: ``.unsent`` beside the
    project's local runs). In a container, put it on a volume: files on
    the container's own disk go with it. ``unsent_max_mb`` bounds each;
    ``0`` keeps nothing, and refused runs are dropped. Live rows are not
    kept, the final write has them. What an earlier process left is sent
    from the first run on, or from ``writer.start()``.

    ``flush_interval`` is how long a finished run waits for others to share
    its insert; live rows wait a second at most.
    """

    #: Live items (a run's start, one execution) waiting at most.
    live_queue_size = 100_000
    #: Seconds to the first look at how many parts the tables have, and
    #: between two later ones.
    parts_every = (60.0, 300.0)

    def __init__(
        self,
        host: str = "localhost",
        port: int = 0,
        user: str = "default",
        password: str = "",
        database: str = "operonx",
        secure: bool = False,
        ttl_days: Optional[float] = None,
        media_dir: Any = "",
        media_threshold: int = 1024,
        batch_size: int = 10000,
        flush_interval: float = 5.0,
        queue_size: int = 1000,
        timeout: float = 10.0,
        read_timeout: float = 5.0,
        media: Any = "local",
        client: Any = None,
        media_batch_bytes: int = 32 << 20,
        live: bool = True,
        unsent_dir: Any = "",
        unsent_max_mb: float = 4096,
    ):
        if ttl_days is not None and float(ttl_days) < 0:
            raise ValueError(f"ttl_days is {ttl_days}; must be >= 0, or unset")
        self._connect_init(
            host=host,
            port=port,
            user=user,
            password=password,
            database=database,
            secure=secure,
            timeout=timeout,
            client=client,
        )
        super().__init__(config={"host": host, "database": database})
        self.ttl_days = None if ttl_days is None else float(ttl_days)
        self.media_threshold = int(media_threshold)
        self.read_timeout = float(read_timeout)
        if media is None or media in ("", "local"):
            root = resolve_root(media_dir) if media_dir else resolve_root("") / "media"
            media = LocalMediaStore(root)
        elif media == "clickhouse":
            media = ClickHouseMediaStore(self, batch_bytes=media_batch_bytes)
        elif not isinstance(media, MediaStore):
            raise ValueError(f"media is {media!r}; one of 'local', 'clickhouse', or a MediaStore")
        self.media: MediaStore = media
        self._recordings = ClickHouseRecordingStore(self)
        # The two writer threads take turns: a blob both a live row and the
        # final write reference is then put once (the second sees it in the
        # media store's `seen`), and inserts never interleave on the client.
        # (self._write_lock, made in _new_locks)
        self._aside = threading.local()  # .blocks: where this thread's inserts go instead
        self.unsent: Optional[Unsent] = None
        if float(unsent_max_mb) > 0:
            root = resolve_root(unsent_dir) if unsent_dir else resolve_root("") / ".unsent"
            self.unsent = Unsent(
                root / re.sub(r"[^\w.-]", "_", f"{self.host}-{self.port}-{database}"),
                self._send_unsent,
                name=f"clickhouse:{self.host}/{database}",
                max_bytes=int(float(unsent_max_mb) * (1 << 20)),
                group_rows=batch_size,
                group_bytes=media_batch_bytes,
                is_refusal=_is_refusal,
            )
        self.writer = BackgroundWriter(
            self._write_batch,
            name=f"clickhouse:{self.host}/{database}",
            max_queue=queue_size,
            batch_size=batch_size,
            flush_interval=flush_interval,
            weight=lambda trace: len(getattr(trace, "nodes", ()) or ()) + 1,
            keep=None if self.unsent is None else self._keep,
            resend=self.unsent,
        )
        self._parts_due: Optional[float] = None
        self._parts_said: Set[str] = set()
        self.live_writer: Optional[BackgroundWriter] = None
        if live:
            self.live_writer = BackgroundWriter(
                self._write_live,
                name=f"clickhouse-live:{self.host}/{database}",
                max_queue=self.live_queue_size,
                batch_size=batch_size,
                flush_interval=min(flush_interval, 1.0),
                quiet=True,  # an outage is told once, by the writer of the runs
            )

    def _new_locks(self) -> None:
        super()._new_locks()
        self._write_lock = threading.Lock()
        media = getattr(self, "media", None)  # not there yet while constructing
        if isinstance(media, ClickHouseMediaStore):
            media._lock = threading.Lock()

    @property
    def stats(self) -> Dict[str, Any]:
        """``writer.stats``, and what waits on disk: ``on_disk`` runs in
        ``on_disk_bytes``, the oldest kept at ``on_disk_since`` (epoch
        seconds, ``None`` with nothing there); ``failed_tries`` counts the
        failed inserts of both, ``set_aside`` the rows ClickHouse refused
        for their content."""
        u = self.unsent
        runs, size, since = (0, 0, None) if u is None else u.waiting
        out: Dict[str, Any] = dict(self.writer.stats)
        out["failed_tries"] += 0 if u is None else u.failed
        out["set_aside"] = 0 if u is None else u.set_aside
        return {**out, "on_disk": runs, "on_disk_bytes": size, "on_disk_since": since}

    @property
    def recordings(self) -> ClickHouseRecordingStore:
        """The recordings its runs' ``$clip`` references name."""
        return self._recordings

    # -- write -------------------------------------------------------------------

    def consume(self, trace: Any) -> bool:
        """The engine's hook: queue the run and return. ``False`` when the
        queue was full and the run was dropped (counted in
        ``writer.stats``)."""
        return self.writer.submit(trace)

    @property
    def live(self) -> bool:
        return self.live_writer is not None

    def on_start(self, trace: Any) -> None:
        """Live: queue the run's ``running`` row."""
        self.live_writer.submit(_Live("start", trace))

    def on_execution(self, trace: Any, execution: Any) -> None:
        """Live: queue one execution's row at its index in ``trace.nodes``."""
        self.live_writer.submit(_Live("node", trace, len(trace.nodes) - 1, execution))

    def build(self, trace: Any) -> Tuple[RunSummary, List[Any], List[List[Any]], List[List[Any]]]:
        """A finished trace as its rows: ``(summary, run row, node rows,
        rollup rows)``. Blobs go to :attr:`media` on the way."""
        # Values stay raw until node_rows serialises them, in one orjson pass
        # whose default= hook sanitises and offloads: a sanitize walk, an
        # offload walk and a dumps cost ~60 us per execution in Python, and
        # that CPU is taken from the event loop running the next call.
        rows = [row_of(n, trace) for n in trace.nodes]
        meta = meta_of_trace(trace)
        summary, rollups = summarize(str(trace.trace_id), rows, meta, location=None)
        exp = expires_at(summary.started_at, summary.origin, self.ttl_days)
        if isinstance(self.media, ClickHouseMediaStore):
            self.media.expire_with(exp)
        return (
            summary,
            run_row(summary, meta, exp),
            node_rows(summary, rows, exp, json_default(self.media, self.media_threshold)),
            rollup_rows(summary, rollups, exp),
        )

    def put_trace(self, trace: Any) -> RunSummary:
        """Store one run now, synchronously (scripts, backfills). The
        engine's path is :meth:`consume`."""
        with self._media_batch():
            summary, run, nodes, rollups = self.build(trace)
            self._insert_all([run], nodes, rollups)
        return summary

    def _media_batch(self) -> Any:
        """Blobs put while building go out with the batch's rows."""
        if isinstance(self.media, ClickHouseMediaStore):
            return self.media.batch()
        return nullcontext()

    def _insert_all(
        self, runs: List[List[Any]], nodes: List[List[Any]], rollups: List[List[Any]]
    ) -> None:
        # blobs, then nodes: a run that is listed always has its executions,
        # and an execution its blobs
        if isinstance(self.media, ClickHouseMediaStore):
            self.media.flush()
        self._insert("nodes", nodes, NODE_COLUMNS)
        self._insert("op_rollups", rollups, ROLLUP_COLUMNS)
        self._insert("runs", runs, RUN_COLUMNS)

    _built_errors = 0

    def _build_live(self, item: "_Live", started: Dict[str, Any]) -> List[List[Any]]:
        """A live item's ``nodes`` rows (none for a start). *started*
        collects each run's running summary for the batch, which writes
        one running row per run (at version 0) counting the executions
        landed so far."""
        trace = item.trace
        tid = str(trace.trace_id)
        got = started.get(tid)
        if got is None:
            meta = meta_of_trace(trace, running=True)
            summary, _ = summarize(tid, [], meta, location=None)
            exp = expires_at(summary.started_at, summary.origin, self.ttl_days)
            got = started[tid] = (summary, meta, exp)
        summary, meta, exp = got
        if isinstance(self.media, ClickHouseMediaStore):
            self.media.expire_with(exp)
        if item.kind == "start":
            return []
        row = node_row(
            summary,
            item.seq,
            row_of(item.execution, trace),
            exp,
            json_default(self.media, self.media_threshold),
        )
        return [row]

    def _write_live(self, items: List["_Live"]) -> None:
        """The live writer's sink: running rows at version 0, node rows at
        their final ``seq``; blobs, then nodes, then runs."""
        nodes: List[List[Any]] = []
        started: Dict[str, Any] = {}
        with self._write_lock, self._media_batch():
            for item in items:
                try:
                    n = self._build_live(item, started)
                except Exception as exc:  # noqa: BLE001 — one odd row never sinks the batch
                    self._built_errors += 1
                    if self._built_errors == 1:
                        LOGGER.warning(
                            "clickhouse: could not turn a live row of trace %s into rows "
                            "(%s); skipped",
                            getattr(item.trace, "trace_id", "?"),
                            describe_error(exc),
                        )
                    continue
                nodes.extend(n)
                if item.kind == "node":
                    summary = started[str(item.trace.trace_id)][0]
                    summary.executions = max(summary.executions, item.seq + 1)
            runs = [run_row(s, meta, exp) + [_VERSION_ZERO] for s, meta, exp in started.values()]
            if isinstance(self.media, ClickHouseMediaStore):
                self.media.flush()
            self._insert("nodes", nodes, NODE_COLUMNS)
            self._insert("runs", runs, RUN_COLUMNS + ("written_at",))

    def _insert(self, table: str, rows: List[List[Any]], columns: Sequence[str]) -> bool:
        blocks = getattr(self._aside, "blocks", None)
        if blocks is None:
            done = super()._insert(table, rows, columns)
            took = getattr(self._aside, "took", None)
            if took is not None and rows:
                took.add(table)
            return done
        if rows:
            blocks.append((table, tuple(columns), rows))
        return False

    def _keep(self, traces: List[Any]) -> Union[int, bool]:
        """The writer gave *traces* up: the rows they would have been
        inserted as go to :attr:`unsent`. The runs kept, those that could be
        built, or ``False``. Takes no write lock, which a hung insert may
        hold."""
        runs = self.unsent.keep_runs(self._kept_blocks(traces))
        return False if runs is None else runs

    def _kept_blocks(self, traces: List[Any]) -> Iterable[Rows]:
        """Each run's rows, one run after the other. They carry the version
        the server would have given them now, so that sending them twice, or
        late, changes nothing that was written since."""
        now = datetime.now(timezone.utc)
        blobs: Dict[str, int] = {}  # in this file already: sha → expiry
        for trace in traces:
            self._aside.blocks = blocks = []
            try:
                self._build_batch([trace])
            finally:
                self._aside.blocks = None
            for table, columns, rows in blocks:
                if table != "media":
                    yield table, columns + ("written_at",), [row + [now] for row in rows]
                    continue
                rows = [r for r in rows if blobs.get(r[0], -1) < r[4]]
                blobs.update((r[0], r[4]) for r in rows)
                if rows:
                    yield table, columns, rows

    def _send_unsent(self, blocks: List[Rows]) -> None:
        """Kept rows to their tables, in the order given, in pieces: the
        live writer goes between them. A close between two pieces stops it:
        the file stays, and what went in is harmless to send again."""
        for table, columns, rows in blocks:
            for piece in _pieces(rows, _SEND_PIECE):
                if self.unsent.closed:
                    raise Stopped(table)
                with self._write_lock:
                    self._insert(table, piece, columns)

    def _write_batch(self, traces: List[Any]) -> None:
        """The writer thread's sink: build every trace, insert once per table."""
        self._aside.took = took = set()  # the tables that took rows
        try:
            with self._write_lock:
                self._build_batch(traces)
        finally:
            self._aside.took = None
        if self.unsent is not None:
            self.unsent.accepted(took)
        self._check_parts()

    def _check_parts(self) -> None:
        """Say it early when a table nears the number of parts at which
        ClickHouse refuses inserts. An account that may not read the system
        tables is no error: it is asked again an hour later."""
        now = time.monotonic()
        if self._parts_due is None:
            self._parts_due = now + self.parts_every[0]
        if now < self._parts_due:
            return
        self._parts_due = now + self.parts_every[1]
        try:
            fullest = self._query(
                "SELECT table, max(parts) FROM (SELECT table, partition, count() AS parts "
                "FROM system.parts WHERE active AND database = {db:String} "
                "GROUP BY table, partition) GROUP BY table",
                {"db": self.database},
            )
            limit = self._query(
                "SELECT value FROM system.merge_tree_settings WHERE name = 'parts_to_throw_insert'"
            )
            most = int(limit[0][0]) if limit else 0
            for table, parts in fullest if most else ():
                if int(parts) * 3 > most and table not in self._parts_said:
                    self._parts_said.add(table)
                    LOGGER.warning(
                        "clickhouse:%s/%s: a partition of table %s has %d active parts; at %d "
                        "ClickHouse refuses inserts. Fewer, larger batches help: raise "
                        "flush_interval",
                        self.host, self.database, table, int(parts), most,
                    )  # fmt: skip
        except Exception as exc:  # noqa: BLE001 — only a courtesy
            self._parts_due = now + 3600.0
            LOGGER.debug("clickhouse: cannot count parts: %s", describe_error(exc))

    def _build_batch(self, traces: List[Any]) -> None:
        runs: List[List[Any]] = []
        nodes: List[List[Any]] = []
        rollups: List[List[Any]] = []
        with self._media_batch():
            for trace in traces:
                try:
                    _, run, n, r = self.build(trace)
                except Exception as exc:  # noqa: BLE001 — one odd run never sinks the batch
                    self._built_errors += 1
                    if self._built_errors == 1:
                        LOGGER.warning(
                            "clickhouse: could not turn trace %s into rows (%s); skipped",
                            getattr(trace, "trace_id", "?"),
                            describe_error(exc),
                        )
                    continue
                runs.append(run)
                nodes.extend(n)
                rollups.extend(r)
                if isinstance(self.media, ClickHouseMediaStore):
                    self.media.flush(full_only=True)  # bounded: blobs out between runs
            self._insert_all(runs, nodes, rollups)

    def flush(self, timeout: Optional[float] = None) -> bool:
        """Wait for queued runs (and live rows) to be written (or dropped)."""
        live = self.live_writer is None or self.live_writer.flush(timeout)
        return self.writer.flush(timeout) and live

    def _settle(self) -> None:
        """Reads see this process's own runs: wait for the queues first."""
        if self.live_writer is not None:
            self.live_writer.flush(self.read_timeout)
        self.writer.flush(self.read_timeout)

    # -- read --------------------------------------------------------------------

    def _where(self, f: Optional[RunFilter]) -> Tuple[str, Dict[str, Any]]:
        if f is None:
            return "", {}
        clauses: List[str] = []
        params: Dict[str, Any] = {}

        def bind(value: Any, kind: str) -> str:
            name = f"p{len(params)}"
            params[name] = value
            return f"{{{name}:{kind}}}"

        for col in ("origin", "name", "status", "version", "job_run", "runbook_run"):
            value = getattr(f, col)
            if value:
                clauses.append(f"{col} = {bind(str(value), 'String')}")
        if f.environment is not None:
            if f.environment:
                clauses.append(f"environment = {bind(str(f.environment), 'String')}")
            else:  # the runs that carry none
                clauses.append("(environment IS NULL OR environment = '')")
        if f.since is not None:
            clauses.append(f"started_at >= {bind(float(f.since), 'Float64')}")
        if f.until is not None:
            clauses.append(f"started_at < {bind(float(f.until), 'Float64')}")
        if f.trace_ids is not None:
            ids = [str(i) for i in f.trace_ids]
            clauses.append(f"trace_id IN {bind(ids, 'Array(String)')}" if ids else "0")
        for key, value in (f.metadata or {}).items():
            k, v = bind(str(key), "String"), bind(str(value), "String")
            clauses.append(
                f"(JSONExtractString(metadata, {k}) = {v} OR JSONExtractRaw(metadata, {k}) = {v})"
            )
        if f.op:
            clauses.append(
                f"trace_id IN (SELECT trace_id FROM {self.database}.op_rollups WHERE op = {bind(str(f.op), 'String')})"
            )
        if f.search:
            q = bind(str(f.search), "String")
            clauses.append(
                f"positionCaseInsensitiveUTF8(concat(trace_id, ' ', ifNull(key, ''), ' ', metadata), {q}) > 0"
            )
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params

    def list_runs(
        self,
        where: Optional[RunFilter] = None,
        order: str = "started_desc",
        limit: int = 50,
        cursor: Optional[str] = None,
    ) -> Page:
        if order not in _ORDER_SQL:
            raise ValueError(f"unknown order {order!r}; one of {', '.join(_ORDER_SQL)}")
        self._settle()
        limit = max(1, min(int(limit), 5000))
        offset = int(cursor) if cursor and str(cursor).isdigit() else 0
        sql, params = self._where(where)
        runs = f"{self.database}.runs FINAL"
        total = int(self._query(f"SELECT count() FROM {runs}{sql}", params)[0][0])
        rows = self._query(
            f"SELECT {', '.join(_SUMMARY_READ)} FROM {runs}{sql} "
            f"ORDER BY {_ORDER_SQL[order]} LIMIT {limit} OFFSET {offset}",
            params,
        )
        items = [summary_of(r) for r in rows]
        nxt = offset + len(items)
        return Page(items=items, next_cursor=str(nxt) if nxt < total else None, total=total)

    def count(self, where: Optional[RunFilter] = None) -> int:
        self._settle()
        sql, params = self._where(where)
        return int(
            self._query(f"SELECT count() FROM {self.database}.runs FINAL{sql}", params)[0][0]
        )

    def get_run(self, trace_id: str) -> Optional[RunRecord]:
        self._settle()
        db = self.database
        found = self._query(
            f"SELECT {', '.join(_SUMMARY_READ)}, meta FROM {db}.runs FINAL "
            f"WHERE trace_id = {{t:String}} LIMIT 1",
            {"t": str(trace_id)},
        )
        if not found:
            return None
        row = found[0]
        nodes = self._query(
            f"SELECT {', '.join(_NODE_READ)} FROM {db}.nodes FINAL "
            f"WHERE trace_id = {{t:String}} ORDER BY seq",
            {"t": str(trace_id)},
        )
        root = getattr(self.media, "root", None)
        return RunRecord(
            summary=summary_of(row[:-1]),
            nodes=[node_of(n) for n in nodes],
            meta=_loads(row[-1]) or {},
            media_root=str(root) if root is not None and Path(root).is_dir() else None,
        )

    def rollups(self, where: Optional[RunFilter] = None) -> List[OpRollup]:
        self._settle()
        sql, params = self._where(where)
        db = self.database
        rows = self._query(
            f"SELECT {', '.join(_ROLLUP_READ)} FROM {db}.op_rollups FINAL "
            f"WHERE trace_id IN (SELECT trace_id FROM {db}.runs FINAL{sql})",
            params,
        )
        out = []
        for row in rows:
            d = dict(zip(_ROLLUP_READ, row))
            d["samples"] = list(d["samples"] or [])
            d["exact"] = bool(d["exact"])
            out.append(OpRollup(**d))
        return out

    def op_stats(self, where: Optional[RunFilter] = None) -> List[OpStats]:
        """Native: sums in ClickHouse, percentiles with
        ``quantilesExactInclusive`` over the kept samples — the same
        linear-between-ranks rule :func:`percentile` uses."""
        self._settle()
        sql, params = self._where(where)
        db = self.database
        rows = self._query(
            "SELECT op, anyIf(op_type, op_type != ''), uniqExact(trace_id), sum(count), "
            "sum(total_ms), max(max_ms), sum(errors), "
            "if(countIf(cost_usd IS NOT NULL) > 0, sum(cost_usd), NULL), sum(unpriced), "
            "sum(tokens_in), sum(tokens_out), "
            "quantilesExactInclusiveArray(0.5, 0.95, 0.99)(samples), min(exact) "
            f"FROM {db}.op_rollups FINAL "
            f"WHERE trace_id IN (SELECT trace_id FROM {db}.runs FINAL{sql}) "
            "GROUP BY op ORDER BY sum(total_ms) DESC",
            params,
        )
        out = []
        for r in rows:
            q = [0.0 if x != x else float(x) for x in (r[11] or [0.0, 0.0, 0.0])]  # NaN → 0
            count, total = int(r[3]), float(r[4])
            out.append(
                OpStats(
                    op=r[0],
                    op_type=r[1] or "",
                    runs=int(r[2]),
                    count=count,
                    total_ms=total,
                    avg_ms=total / count if count else 0.0,
                    p50_ms=q[0],
                    p95_ms=q[1],
                    p99_ms=q[2],
                    max_ms=float(r[5]),
                    errors=int(r[6]),
                    cost_usd=r[7],
                    unpriced=int(r[8]),
                    tokens_in=int(r[9]),
                    tokens_out=int(r[10]),
                    exact=bool(r[12]),
                )
            )
        return out

    def groups(
        self, where: Optional[RunFilter] = None, by: Sequence[str] = ("origin", "name")
    ) -> List[Dict[str, Any]]:
        by = _check_by(by)
        self._settle()
        sql, params = self._where(where)
        cols = ", ".join(by)
        rows = self._query(
            f"SELECT {cols}, count(), countIf(status = 'error'), min(started_at), "
            "max(started_at), if(countIf(cost_usd IS NOT NULL) > 0, sum(cost_usd), NULL), "
            f"sum(duration_ms) FROM {self.database}.runs FINAL{sql} "
            f"GROUP BY {cols} ORDER BY max(started_at) DESC",
            params,
        )
        n = len(by)
        return [
            {
                **dict(zip(by, row[:n])),
                "runs": int(row[n]),
                "errors": int(row[n + 1] or 0),
                "first_started": row[n + 2],
                "last_started": row[n + 3],
                "cost_usd": row[n + 4],
                "duration_ms": float(row[n + 5] or 0.0),
            }
            for row in rows
        ]

    # -- housekeeping ----------------------------------------------------------------

    def delete_runs(self, where: RunFilter) -> int:
        """Lightweight ``DELETE`` of the matching runs from every table.
        Blobs stay (other runs may share them): see :meth:`prune_media`."""
        self._settle()
        sql, params = self._where(where)
        db = self.database
        ids = [r[0] for r in self._query(f"SELECT trace_id FROM {db}.runs FINAL{sql}", params)]
        for i in range(0, len(ids), 5000):
            chunk = ids[i : i + 5000]
            for table in ("runs", "op_rollups", "nodes"):
                self._command(
                    f"DELETE FROM {db}.{table} WHERE trace_id IN {{ids:Array(String)}}",
                    {"ids": chunk},
                )
        return len(ids)

    def prune_media(self, older_than_s: float = 86400.0) -> int:
        """Delete blobs no stored execution or recording references any more, written
        more than *older_than_s* ago (younger ones may belong to runs still
        on their way in). Returns how many were deleted. With
        ``media="clickhouse"`` blobs also expire on their own, with the
        last run that wrote them."""
        self._settle()
        rows = self._query(
            "SELECT DISTINCT arrayJoin(extractAll(concat(inputs, ' ', outputs), {pat:String})) "
            f"FROM {self.database}.nodes",
            {"pat": r'"\$media":\s*"([0-9a-f]{64})"'},
        )
        keep = {r[0] for r in rows} | self.recordings.blobs()
        if isinstance(self.media, LocalMediaStore):  # one saved without this store
            keep |= LocalRecordingStore(self.media).blobs()
        cutoff = time.time() - float(older_than_s)
        orphans = [
            sha for sha, written in self.media.keys() if sha not in keep and written < cutoff
        ]
        if isinstance(self.media, ClickHouseMediaStore):
            return self.media.delete_many(orphans)
        return sum(1 for sha in orphans if self.media.delete(sha))

    def close(self) -> None:
        if self.unsent is not None:
            self.unsent.close()  # what waits stays there
        if self.live_writer is not None:
            self.live_writer.close()
        self.writer.close()
        self._close_client()
