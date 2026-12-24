# Contract: the run and score stores

operonx writes runs and scores; other programs read them without importing operonx
(operonx-studio's desktop app reads them in Rust). This page is what they may rely on.

**Format version: 1** (`operonx.telemetry.formats.STORE_FORMAT_VERSION`).

The exact statements are not copied here: they are taken from the code by
`operonx.telemetry.formats.describe()` (`python -m operonx.telemetry.formats` prints
them), and `tests/internal/telemetry/golden/store_formats.json` holds the saved copy
that `tests/internal/telemetry/test_store_formats.py` compares against. A change to a
store fails that test until the copy is updated on purpose.

## Rules for readers and writers

- **The version changes when an old reader would misread the new format**: a table,
  column or key removed, renamed, or given another meaning. Adding one does not.
- **Readers read columns by name and ignore the ones they do not know.** A table made
  by an older writer may lack a newer column; the writer adds it on first use
  (`ALTER TABLE ... ADD COLUMN`), and a reader treats it as empty until then.
- **ClickHouse records its own schema**: the `schema_version` table holds every
  migration applied (`version`, `note`); a reader that needs a column checks
  `max(version)` first. The other stores carry no version in the data.

## Where each store keeps its data

| Store (`[tracing] sinks` / run store `backend`) | Runs | Scores |
|---|---|---|
| `files` (the default) | one directory per run under `<project>/.operonx/runs/`, filed by origin; `<root>/.index.sqlite` holds the summaries; `<root>/.changes` lists the directories written since; `<root>/.recordings/` holds recordings | `scores.sqlite` under the runs root |
| `sqlite` | `runs.sqlite` (and `runs.media/` for large values) | `scores.sqlite` |
| `postgres` | tables with the prefix `operonx_` (configurable) | not offered |
| `clickhouse` | one database (`runs`, `nodes`, `op_rollups`, `media`, `recordings`) | the same database (`experiments`, `experiment_items`, `scores`, `judge_cache`) |

## Tables

The SQL stores (SQLite, Postgres, the files store's index) share one shape:

| Table | Key | Holds |
|---|---|---|
| `runs` | `trace_id` | one summary row per run: `workflow`, `origin`, `name`, `status`, `started_at` (epoch seconds), `duration_ms`, counts, cost and tokens, `version`, `environment`, `service`, `job`, `session_id`, `user_id`, `request_id`, `input`, `output`, `metadata` and the rest of `SUMMARY_COLUMNS` |
| `op_rollups` | `trace_id`, `op` | one row per op per run: `count`, `total_ms`, `max_ms`, `errors`, cost and tokens |
| `records` (SQLite, Postgres) | `trace_id` | the whole run: `meta` (JSON) and `nodes` (the JSON lines below) |
| `live` (SQLite, Postgres) | `trace_id`, `seq` | rows of a run still in progress |
| `files_meta` (files index) | `key` | the index's own bookkeeping |

The score tables (`scores.sqlite`, ClickHouse): `experiments`, `experiment_items`,
`scores`, `judge_cache`, and in SQLite `read_offsets`. Their columns are the fields of
`Experiment`, `ExperimentItem` and `Score` in `operonx.telemetry.scores.model`.

ClickHouse uses the same column names with its own types (`LowCardinality`,
`Nullable`, `CODEC(ZSTD(3))`), `ReplacingMergeTree(written_at)` and a TTL on
`expires_at`. Its migrations, in order: 1 runs, nodes and op_rollups; 2 media;
3 experiments, experiment_items, scores, judge_cache; 4 nodes: attempt, attrs,
inputs_from; 5 runs: input, output; 6 runs: environment; 7 nodes: failed (the
failure's type, `''` on a node that did not fail and on a row an older writer inserts); 8 recordings.

## References inside values

An op's `inputs` and `outputs` hold a reference in place of a large value:

- `{"$media": sha, "mime", "size", ...}` (ClickHouse) or `{"$media_ref": path, "size"}`
  (the other stores): the value's bytes, kept by the store.
- `{"$clip": recording id, "part": name, "mime"[, "duration_s"]}` (every store): a named
  part of a recording. It holds names only, and the recording may not exist yet.

`recordings` has one row per recording, the newest `written_at` winning: `recording_id`,
`sha` (the audio file's row in `media`), `blobs` (every `media` sha it needs) and `parts`,
JSON text: `{"parts": {name: {"channel": 0, "segments": [[first sample, count], ...]}}}`,
or `{name: {"sha": ...}}` for a part kept as a blob of its own.

## A run directory (the files store)

```
<run>/
  meta.json      the run: trace_id, workflow_name, status, started_at, ended_at,
                 wall_started_at, duration_ms, node_count, errors, input, output, metadata
  nodes.jsonl    one op execution per line: op_id, op_name, op_full_name, op_type, ctx,
                 start_time, end_time, wall_start, duration_ms, status, error,
                 inputs, outputs, upstreams, is_yield; when not their default:
                 attempt, attrs, inputs_from, failed (the failure's type)
  view.txt       the run as text, for a person
  media/         values too large for a line, referenced from it
```

A directory is written under a temporary name and renamed when complete, so a reader
never sees half a run.
