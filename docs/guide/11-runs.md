# Runs: stores and retention

A **run** is one graph execution: one call a service answered, one item a
job processed, one eval case, one playground session. [Tracing](07-tracing.md)
records every run; a **run store** keeps them so they can be asked for
later — the slowest runs of a service this week, what one call did op by
op, which op costs the most across a month of runs.

A store keeps each run twice over: **in full** (every execution with its
inputs and outputs) and as a **summary with per-op rollups**. One run
opens fully; a month of runs summarises without opening any.

## Choosing a backend

A store is a resource (`run_store:` in `resources.yaml`) and a trace
consumer, so `trace=["run_store:default"]` records into it directly:

```yaml
run_store:
  default:
    backend: files            # run directories + a SQLite index (the default)
    root: ""                  # unset → <project>/.operonx/runs
  archive:
    backend: sqlite           # one file
    path: /data/runs.sqlite
  team:
    backend: postgres         # one database every service and the studio share
    dsn: ${RUNS_PG_DSN}
  docs:
    backend: mongo
    uri: ${RUNS_MONGO_URI}
    database: operonx
  events:
    backend: clickhouse       # many runs, many writers; never blocks a run
    host: ${CLICKHOUSE_HOST}
    password: ${CLICKHOUSE_PASSWORD}
    media_dir: /data/operonx-media
  remote:
    backend: langfuse         # read-only, over runs a Langfuse consumer shipped
    host: ${LANGFUSE_HOST}
    public_key: ${LANGFUSE_PUBLIC_KEY}
    secret_key: ${LANGFUSE_SECRET_KEY}
```

| Backend | Install | Notes |
|---|---|---|
| `files` | — | The `trace_local` directories plus `.index.sqlite` beside them. `refresh()` indexes directories another writer left, and forgets removed ones. |
| `sqlite` | — | One file; large payloads offloaded beside it. |
| `postgres` | `operonx[postgres]` | `prefix` names its tables; `media_dir` takes large payloads. |
| `mongo` | `operonx[mongo]` | Native queries and pipelines; `media_dir` as above. |
| `langfuse` | `operonx[langfuse]` | Reads only: nothing is written through it. |
| `clickhouse` | `operonx[clickhouse]` | Writes from a background queue, never on the run's path; TTL retention; blobs content-addressed in `media_dir`, or in the database with `media: clickhouse`. See [below](#clickhouse). |

Backends import lazily: declaring a store pulls in no driver its backend
does not use. A tool that must not import your project (the studio)
opens one from the YAML fields with `open_run_store({...})`.

## ClickHouse

For many runs from many processes: a call centre's month of calls, every
worker of every service writing into one database the studio reads.
Declare it as a trace consumer, beside Langfuse or anything else:

```yaml
trace_clickhouse:
  default: &clickhouse
    host: ${CLICKHOUSE_HOST:localhost}
    port: 8123                 # 8443 with secure: true
    user: ${CLICKHOUSE_USER:default}
    password: ${CLICKHOUSE_PASSWORD:}
    database: operonx          # created on first use
    secure: false
    ttl_days:                  # unset: the retention per origin below; 0: forever
    media: local               # local: blobs in media_dir; clickhouse: in the database
    media_dir: /data/operonx-media
    media_threshold: 1024      # bytes; a Media value is stored at any size
    batch_size: 10000          # executions per insert
    flush_interval: 5.0        # seconds a batch waits to fill; live rows: 1 at most
    queue_size: 1000           # runs waiting in memory; past it, they go to unsent_dir
    unsent_dir: /data/unsent   # where runs wait while ClickHouse is down; in a container, a volume
    unsent_max_mb: 4096        # at most this much of them; 0: runs are dropped instead

run_store:
  default:                     # what the studio reads: the same database
    <<: *clickhouse
    backend: clickhouse
```

```python
engine = ExecOp(graph, trace=["trace_langfuse:edupia", "trace_clickhouse:default"])
```

**A run never waits on ClickHouse.** The consumer's `consume` puts the
finished trace on a queue in memory and returns, in about 50 µs. A
background thread builds the rows, stores the blobs and inserts in batches
(`async_insert`), one every `flush_interval` seconds while runs come in.
The rows of a run that is still going wait a second at most.

**An outage delays runs, it does not lose them.** In normal work nothing is
written to disk. A batch refused after three retries goes to a file in
`unsent_dir` (default: `.unsent` beside the project's local runs), audio
included; so does what a full queue cannot hold, and what still waits when
the process exits. The same thread sends the files again once ClickHouse
answers: new runs first, then the oldest files, one insert's worth at a
time. A file is deleted only after ClickHouse has all its rows. Files left by
a process that ended, even one that was killed, are sent by the next one
that starts with this consumer; processes may share the directory. Only a
hard kill (`SIGKILL`, a power cut) costs runs: what was in memory alone.
While ClickHouse answers, that is the last `flush_interval` seconds; during
an outage, the runs waiting their turn to go to disk, up to `queue_size`.
While kept runs go back, a live row may wait behind one insert of them
(at most about 4 MB).

- **In a container, `unsent_dir` must be a mounted folder** (a volume).
  Files on the container's own disk go with it at the next restart.
- **`unsent_max_mb` is the limit of the folder.** One warning says it is half
  full. At the limit new runs are lost, counted, and one warning says so;
  nothing already kept is removed to make room. It is looked at before
  each file, so the last one may pass it. A folder that cannot be
  written behaves like a full one. Once kept runs went back, or the outage
  is over, a full queue goes to the folder again.
- **A row ClickHouse refuses for its content** goes alone to a file ending in
  `.refused`, with a warning; the rest of its batch is written. It is not
  tried again: rename the file to end in `.jsonl.gz` to send it once more.
  A damaged file ends in `.bad`. A timeout or a loaded store never sets a
  file aside: it waits, and is tried again less often.
  Files ending in `.refused` and `.bad` count toward `unsent_max_mb` and are
  never removed by the store: look at them, then rename or delete them.
- The files hold what the runs hold: only their owner can read them, and no
  log line quotes them.

**What to watch.** An outage logs one warning when it starts and one when it
is over, with how many runs were written late; the live rows add none of
their own. A file the store keeps failing on while new runs go in does not
hold the outage open: the last line says how many runs still wait, and the
next outage is told again. `store.stats` has the counts:

| Key | Meaning |
|---|---|
| `on_disk`, `on_disk_bytes`, `on_disk_since` | runs waiting in `unsent_dir`, their size, and when the oldest was kept (epoch seconds, or `None`) |
| `failed_tries` | inserts that failed |
| `kept`, `written` | runs that went to disk; runs that went straight in |
| `set_aside` | rows refused for their content |
| `dropped_full`, `dropped_failed` | runs lost. `dropped_full`: the queue was full, at `queue_size` when `unsent_dir` cannot take more, at ten times that while an insert hangs. `dropped_failed`: a batch that failed could not go to the folder |

Where the account may read `system.parts`, the store also warns once per
table when a partition passes a third of the number of parts at which
ClickHouse refuses inserts.

`store.flush()` waits for the queue, which a short script wants before it
exits; an exit hook also gives it 5 s. Reads in the same process wait for
its own queue first, so a run it just recorded is listed.

The writer's work is real CPU: about 46 µs per execution, sharing the
GIL with whatever runs next. With gaps between runs (calls), a run's time
does not change. Runs back to back with no idle time slow each other.

**Tables.** `runs` (one row per run, the summary columns), `nodes` (one
row per execution, inputs and outputs as JSON text), `op_rollups` (one
row per op per run), `media` (one row per blob, used with
`media: clickhouse`), `recordings` (one row per recording, see
[below](#clips-of-a-recording)) and `schema_version`. A database an older operonx
created is upgraded on first use: version 2 adds `media` and touches
nothing else. When the database exists, the user needs no `CREATE
DATABASE` grant. The tables are `ReplacingMergeTree`, so a retried
batch never duplicates a run; all but `media` and `recordings` are partitioned by month,
and they are
ordered for the queries above: runs by `(origin, name, started_at,
trace_id)`, nodes by `(trace_id, seq)`. Every method of the contract is
one or two SQL statements; `op_stats` and `groups` aggregate in
ClickHouse.

**Retention.** Rows expire on their own through `TTL expires_at`. Each row's
expiry is set when it is written: the origin's default below, or
`ttl_days` for every origin. `apply_retention` (the studio's sweep) works
too, by lightweight `DELETE`.

**Media.** Every `Media` value, and any `bytes` or array of
`media_threshold` bytes or more, is stored once, named by its SHA-256.
The `media` field says where:

- `local` (the default, as before): files in `media_dir`. Only a reader
  that sees that directory can play them.
- `clickhouse`: rows in the `media` table, beside the runs, so the studio
  on another host plays the audio too. `media_dir` is not used. The blobs
  go in the same background batches as the runs (one `media` insert per
  batch, before `nodes`), never on the run's path. A clip this process
  already wrote is not written again (an LRU of 4096 hashes), so the same
  TTS phrase in every call is stored once. A blob expires with the last
  run that wrote it, plus a day. The blob bytes one batch holds are capped
  at 32 MB (`media_batch_bytes=` on the store) plus one run's: past it,
  the batch inserts its blobs between runs.

The row keeps a reference:

```json
{"$media": "9f2c…", "mime": "audio/wav", "size": 48044,
 "duration_s": 1.5, "sample_rate": 16000, "channels": 1, "store": "local"}
```

The type comes from the bytes: WAV (with rate, channels and duration from
its header), MP3, OGG/Opus, FLAC, WebM, PNG, JPEG, GIF, WebP, PDF, `.npy`;
else `application/octet-stream`. Raw PCM has no header, so declare it:
`Media(pcm, "audio/L16;rate=16000;channels=1")` gets its duration from
its size. `store.media.get(sha)` reads a blob back, from either place;
`"store"` in the reference says which (`local` or `clickhouse`).
Switching `media` does not move blobs already written. Deleting a run
keeps its blobs, which other runs may share; `store.prune_media()` removes
the ones no run and no recording references. `operonx.core.media_store` (`detect_media`,
`MediaStore`, `LocalMediaStore`) is not specific to traces: any other
store can use it. `operonx.telemetry.media` still exports those names.

## Clips of a recording

When the audio of a run ends up in one long file (a call's two-channel
FLAC, made after the call by another process), the trace can name a part of
that file instead of keeping the audio again. The op returns a `Clip`:

```python
from operonx.core import Clip, op


@op
def heard(call_id: str, turn: int, seconds: float):
    return {"clip": Clip(call_id, f"turn-{turn}", duration_s=seconds)}
```

```json
{"$clip": "call-1", "part": "turn-3", "mime": "audio/wav", "duration_s": 1.5}
```

The reference holds names only, so the recording need not exist yet. An op
that receives a `Clip` receives the `Clip`, not audio: pass the samples
beside it and keep them out of the trace with `@op(exclude=...)`. The process
that makes the file saves it, with no run open:

```python
from operonx.core.recording_store import Part
from operonx.telemetry.runs import open_run_store

store = open_run_store({"backend": "clickhouse", "host": "localhost", "media": "clickhouse"})
store.recordings.save(
    "call-1",
    flac_bytes,  # FLAC or WAV
    {
        "turn-3": Part(
            channel=0, segments=[(16000, 8000), (32000, 4000)]
        ),  # (first sample, how many)
        "reply-3": wav_bytes,  # kept whole: a part that must keep its own audio
    },
    origin="service",
)
wav = store.recordings.read("call-1", "turn-3")
```

`save` checks everything, writes the blobs, then the index, and returns
once they are stored. Any failure raises: keep the file and call again.
Saving an id again replaces its index and keeps one copy of the same audio.
A FLAC written to a pipe does not say its length, so its segments cannot be
checked against it until they are read.

`read` returns the exact samples as WAV, or raises `RecordingNotFound` (not
saved yet, or expired), `PartNotFound` or `RecordingCorrupt` (a blob missing
or altered, or an index that does not fit it). It needs the `audio` extra;
`save` does not.

In ClickHouse, a recording and its blobs expire by the rule above, counted
from the save: `ttl_days`, or, when that is unset, the default of the
`origin` given. With `ttl_days: 0`, or unset and no `origin`, they are kept
forever. `prune_media` keeps what a recording needs, but an operonx older than the
`recordings` table does not know of it: do not run its `prune_media` on the
same database. The `files` store and `trace_local` keep recordings under
`<root>/.recordings`, where nothing expires; `LocalRecordingStore(dir)` is
the same on any directory. The other stores keep the references, and their
`recordings` is `None`. Another backend is a `RecordingStore` with `put`,
`get` and `blobs`.

In the playground, re-running an op whose recorded input is a `$clip` gives
it the part's WAV bytes, or the `Clip` where the op declares one. When the
part cannot be read, the rerun says why and the op does not run.

## Reading a project's own sinks

A reader that is not the project — the studio, a script on another
machine — wants the runs where the project writes them. Ask the project's
files, without importing its code:

```python
from operonx.telemetry.runs import project_stores

for src in project_stores("/srv/callbot"):
    print(src.source, "→", src.describe() if src.readable else src.reason)
# [tracing] → local → files at /srv/callbot/.operonx/runs
# [tracing], [tracing.services.call] → trace_clickhouse:default → ClickHouse callbot_traces at ch.internal:8123
# [tracing] → trace_langfuse:edupia → Langfuse at https://langfuse.example
store = next(s for s in project_stores("/srv/callbot") if s.backend == "clickhouse").open()
```

`project_stores(root)` reads `[tracing]` in `operonx.toml` — the
project-wide `sinks`, every `[tracing.services.<n>]`
and `[tracing.jobs.<n>]` — and returns each sink once, as a
`StoreSource`: its `spec` for `open_run_store`, the `levels` that name it,
`source` in one line, and `describe()` without credentials.

| Sink | Read as |
|---|---|
| `"local"` | `files` at `<project>/.operonx/runs` (or `OPERONX_RUNS_DIR`) |
| `trace_local:<n>` | `files` at its `root` |
| `trace_clickhouse:<n>` | `clickhouse` with the consumer's own fields |
| `trace_langfuse:<n>` | `langfuse`, through its `client_resource` |
| `run_store:<n>` | that store |
| anything else | unreadable — `reason` says why |

`${VAR}` resolves as the project's own bootstrap does it: the process
environment, with the project's `.env` filling in what it lacks. A
variable set in neither makes that sink unreadable, naming it. Relative
paths anchor where the writer anchors them: a files `root` and a
`media_dir` at the project, a sqlite `path` under the runs root. Both
forms of a resources file work, nested (`run_store:` / `  default:`) and
flat (`run_store:default:`). No `[tracing]` table is an empty list.

## Asking for runs

The contract is five methods, on purpose — a backend implements each
natively, and anything beyond is your own code over its results:

```python
import time

from operonx.core.registry import ResourceHub
from operonx.telemetry.runs import RunFilter

store = ResourceHub.instance().get("run_store:default")

week = RunFilter(origin="service", name="call", since=time.time() - 7 * 86400)
page = store.list_runs(week, order="duration_desc", limit=20)
for s in page.items:
    print(s.trace_id, s.status, round(s.duration_ms), s.cost_usd, s.first_error)

run = store.get_run(page.items[0].trace_id)      # summary + every execution
for op in store.op_stats(week)[:5]:              # slowest ops, by total time
    print(op.op, op.runs, op.avg_ms, op.p95_ms)

store.groups(week, by=("origin", "name"))        # runs, errors, cost per group
store.delete_runs(RunFilter(origin="playground", until=time.time() - 7 * 86400))
```

`RunFilter` is a small data object, never a query language: `origin`,
`name`, `status`, `since`/`until` (epoch seconds), `version`, `job_run`,
`runbook_run`, `trace_ids`, `op` (the runs in which that op ran),
exact `metadata` matches, and `search` (a
case-insensitive substring over the id, the key and the metadata).
`list_runs` pages with a cursor (`page.next_cursor`) and orders by
`started_desc`, `started_asc`, `duration_desc`, `cost_desc` or
`errors_desc`.

The methods are synchronous (the engine runs consumers in a worker
thread); async code wraps a call in `asyncio.to_thread`.

## What a summary says

`summarize()` is the one definition of a run's numbers, and every
backend uses it: status, the first error's last line, executions and
ops, duration, LLM calls and tokens, and **cost**.

A run's status is `ok`, `error`, `running` (a live store's run that has
not ended), or, for a journalled run that stopped on purpose,
`interrupted` (waiting for a person's answer) or `drained` (stopped for a
deploy). A step its stop cut off is not counted as a failure. When such a
run is resumed, answered, retried or forked, its trace is written again,
whole, under the same id; the files store reads it again when it changes.

Cost keeps one distinction everywhere: **a priced zero is a price; an
unpriced call is not $0.** A model priced at 0 (an in-house one) adds 0;
a call with no price leaves the cost unknown and counts in `unpriced`. A
run's `cost_usd` is `None` only when nothing in it was priced — never a
silent $0.

Per op, a rollup keeps the count, total and max time, errors, cost and
tokens, and up to 64 duration samples, so percentiles across runs stay
honest without storing every execution twice.

## Why a run was slow

A run whose ops all look fast can still be slow for whoever waits on it:
items queued in front of a busy op, a worker serving too many runs, an
event loop held by other work. A run's metadata says which, so the cause
is read from the trace, not found with a profiler:

| Key | When | What it says |
|---|---|---|
| `backlog` | items queued on a sequential edge (2 or more at once, or one for 100 ms) | `{"<src> -> <dst>": {"max", "max_wait_ms"}}`: how many waited at once, and the longest wait |
| `worker` | a served run | `{"pid", "active_runs"}`: the process that served it and how many runs it was serving |
| `loop_lag_ms` | a served run | `{"max", "p95"}`: how late the process's event loop woke (a 50 ms heartbeat) |
| `cpu_pct` | a served run | `{"avg", "max"}`: how busy the process was, one core = 100 |
| `latency_ms` | an op called `measure` | `{name: {"n", "p50", "p95", "max"}}` |

How to read them: a late loop with `cpu_pct` near 100 is a worker out of
CPU (fewer runs per worker, or more workers); a late loop with low CPU is
something blocking it (a synchronous call in an `async` op); a `backlog`
with a fast loop is one op too slow for what feeds it.

The latency a user feels often spans ops: a voice bot's reply starts when
the caller stops speaking (one op) and ends when its first audio is sent
(another). No op's duration is that number, so the op where it ends
measures it:

```python
import time

from operonx import measure, op


@op
async def play(audio: bytes, spoke_at: float, line=None) -> dict:
    await line.send(audio)  # the first audio of the reply leaves
    measure("reply", (time.time() - spoke_at) * 1000)  # milliseconds
    return {"played": True}
```

Each sample is kept with the run (a list append; nothing outside a traced
run), and the run ends with `metadata["latency_ms"]["reply"] = {"n": 3,
"p50": 870.0, "p95": 1080.0, "max": 1100.0}`. The studio's Monitor charts
every measured name over time, beside the busiest worker's runs, its CPU
and loop lag, and lists the runs that were slowed with the reason.

## Retention

How long runs are kept is a policy per origin, in days or `None` for
forever. The default:

| Origin | Kept |
|---|---|
| `service` | 30 days |
| `job`, `eval` | forever |
| `playground` | 7 days |
| `adhoc` | 30 days |

```python
from operonx.telemetry.runs import DEFAULT_RETENTION, apply_retention
from operonx.telemetry.runs.retention import plan_retention

plan_retention(store)                              # {"service": 120, ...} — nothing deleted
apply_retention(store, {**DEFAULT_RETENTION, "service": 14})
```

The studio runs this when it opens a project and once a day, with the
policy from its Settings (`[studio.retention]` in `operonx.toml`).

## Where to go next

- Try a service by hand, record the session: [The playground bridge](12-playground.md).
- Judge a graph against a dataset: [Evals](13-evals.md).
- The API: [operonx.telemetry.runs](../api/runs.md), and `measure` in
  [operonx.core](../api/core.md).
