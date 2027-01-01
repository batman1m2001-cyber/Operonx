# Observability

Two independent channels watch a run, and every op can shape what reaches
each one.

| Channel | Consumer | Bound by |
|---|---|---|
| `"trace"` | `handle.trace` and every [telemetry consumer](../api/telemetry.md) built on it — Langfuse, the local HTML view, your own | always |
| `"checkpoint"` | the [`Checkpointer`](../api/core.md), for replay and durable audit | `engine.start(checkpointer=…)` |

`EmitOp` payloads (`stream(mode="custom")`) and `InterruptOp` prompts
honour the same filters under their own channel names.

## Filtering what is observed

```python
@op(exclude=["tokens"])                 # both channels
@op(exclude={"trace": ["api_key"]})     # trace only
@op(include=["status"])                 # allowlist — everything else hidden
@op(include=[])                         # silence the op entirely
```

`exclude=` and `include=` are mutually exclusive; passing both raises at
decoration time, where the op is declared rather than where it runs. The
list form applies to every channel; the dict form splits per channel.

Both filters apply to an op's **inputs and outputs**, and to every record —
a generator emits one trace record per yield, and each is filtered.

!!! warning "This is the mechanism for keeping a credential out of a trace"
    A trace is an artifact that leaves the process: it is written to disk,
    posted to Langfuse, and rendered in a browser. `exclude={"trace": […]}`
    is what keeps a value out of it.

    This did not work until August 2026 — the filter reached the
    checkpoint bus only, so an excluded value was absent from the durable
    log and printed in the trace. If you are pinned below that, do not
    rely on it.

## Capping a runaway op

```python
@op(observe_max=10_000)
def tokens(prompt: str):
    ...
```

If the op emits more than `observe_max` observable events in a single run,
`ObserveBudgetExceeded` is raised and the run halts. It is a
`BaseException`, so it bypasses the ordinary `except Exception` handling
that records an op error into state — a circuit breaker is not a result.

Three properties:

- **Enforced on every run**, with or without a checkpointer. It was once
  counted inside the checkpointer's closure, which made it a no-op under a
  plain `engine.run()` — the cheap path a runaway generator is most likely
  to be in.
- **Counted per op for the whole run**, so a loop accumulates across
  iterations. That is what a per-run budget means.
- **Filtered vars are free.** A variable no observer sees costs nothing
  against the budget, which is why the error message can honestly suggest
  `@op(exclude=[…])` as a remedy.

Nothing is subscribed when no op in the graph declares a budget.

## What a trace record holds

```python
handle = engine.start(inputs={...})
await handle.result()

for node in handle.trace.nodes:
    print(node.op_full_name, node.ctx, node.status, node.duration_ms)
    print(node.inputs, node.outputs)      # already filtered
```

An op can add to its record what its raw I/O does not show, by
overriding `normalize_trace_io(inputs, outputs)`; it runs on the filtered
copies whenever a record is built. `LLMOp` uses it to record the request
it sent: a template is rendered with the recorded variables into
`inputs["messages"]`, beside the variables and the template, and image or
audio blocks become `Media`. The filters hold: `exclude={"trace":
["messages"]}` hides it, and a template whose variable is hidden is not
rendered. A generator's yields share one copy of the inputs, so a streamed
call renders its request once.

One `OpExecution` per invocation for a batch op, and **one per yield** for
a generator — so `op_id` is unique per yield and a downstream consumer's
`UpstreamRef` points at the exact yield it consumed. A cancelled or errored
op appends a final record carrying the failure, so the attempt is visible
rather than merely absent. Every record of one generator invocation after
the first sets `inputs_from` to the first record's `op_id`: in memory
`node.inputs` is still the shared dict, and a stored row names the record
instead of repeating the inputs (a streamed 12 KB-prompt LLM call: 1.17 MB
→ 69 KB). Every store's `get_run` gives them back, by reference.

An op records the steps it runs itself with `child()` (see the agent guide,
page 8): each is an `OpExecution` whose ctx is its parent's plus
`"<name>[n]"` and whose full name is its parent's plus `".<name>"`, so
`build_tree` (Langfuse, the studio) nests it with no stored link.
`OpExecution.attrs` holds semantic attributes (`gen_ai.*`) a child sets,
and `attempt` is the R1 attempt; rows carry both only when they are not
the default.

## Live traces

A consumer that overrides `on_start(trace)` or `on_execution(trace,
execution)` is *live*: the engine calls the first when the run starts and
the second as each record lands (`WorkflowTrace.record`), on the event
loop, so it queues and returns. The ClickHouse and SQL (SQLite, Postgres)
stores are live by default (`live: false` turns it off): they list the run
as `running` and append its executions; the final write replaces both. A
process killed mid-run leaves its run listed as `running`, with what it
finished. The files store, Mongo and Langfuse write when the run ends.

## When a store is down

`BackgroundWriter` (`operonx/telemetry/writer.py`) stands between a run and
a store that may be slow or gone. `submit` appends to a queue in memory; one
thread does everything else, in this order:

1. **New items.** It inserts a batch when it is full or `flush_interval` has
   passed. A batch that fails is tried three more times, then handed to
   `keep`; while the outage lasts, later batches get one try.
2. **A full queue.** Past `max_queue` waiting items a batch goes to `keep`
   untried. Only an insert that hangs keeps the thread from this: memory then
   holds up to ten times `max_queue`, and drops and counts what is past it.
   A `keep` that failed (the folder at its limit) is not asked again before
   the next batch gives up, until a `resend.step()` sent something or the
   outage is over; until then the bound is `max_queue` itself.
3. **What was kept.** Between batches, when `resend.due` has passed, one
   `resend.step()`: about one insert's worth of the oldest files. The pause
   after a failure doubles from 5 to 60 seconds; after a success it is 5.
   With nothing left, the folder is looked at again a minute later (another
   process may leave files), and a batch that goes in does not hurry that.
   Kept rows go in pieces of about 4 MB, each under the store's write lock,
   so the live writer goes between them. A `close()` between two pieces
   stops the send (`Stopped`): the file stays, and is no failure of it.

For ClickHouse, `keep` and `resend` are `Unsent`
(`operonx/telemetry/runs/unsent.py`), a directory of gzipped JSON lines:

- **Never half a file.** It is written as `.tmp`, synced, then renamed. A
  killed process's `.tmp` is read as far as its last complete run, once it is
  a minute old and nobody holds its lock.
- **One sender.** `.lock` is held while files are sent. A forked child closes
  the locks it inherits, and gets new thread locks: a thread of the parent
  may have held one at the fork.
- **This machine's own trouble holds up one file.** One that cannot be
  opened now, or for which a full disk has no room to be written again,
  stays as it is and goes after the others, which make room.
- **Twice is harmless.** A file goes again when the process dies between the
  insert and the delete. Every table collapses rows of one sort key to the
  highest version, and a kept row carries both, fixed when it was kept:

  | Table | Key | Version |
  |---|---|---|
  | `runs` | `origin, name, started_at, trace_id` | `written_at` |
  | `nodes` | `trace_id, seq` | `written_at` |
  | `op_rollups` | `origin, name, run_started, trace_id, op` | `written_at` |
  | `media` | `sha` | `expires_at` |

  A `running` row has version 0 (1970), so a late one never replaces a
  finished run.
- **A refused row does not hold up the rest.** When the server's error code
  is about content, the batch is halved until the refused rows stand alone;
  they go to a `.refused` file. When a table refuses all its rows, be it
  one, the table may refuse everything, and nothing is put aside: the file
  goes last and alone, and only after ten such failures while that same table
  took other rows is it put aside whole. A file that fails for an unknown
  reason goes last and alone too, and after ten failures while others went in
  it is put aside whole. When the refused rows cannot be written apart, the files they
  came from are put aside whole; the runs that went in from them count as
  sent.
- **The store's own trouble never puts a file aside.** A timeout, a refused
  connection, too many queries or parts, too little memory, a read-only
  replica: these pass. A file that meets one while new runs go in stays in
  line, goes last and alone, and is tried less often, up to once a minute;
  one warning says that the store takes new runs but not kept ones.
  A `step()` that sends nothing while new runs go in ends the outage for
  the log: its "recovered" line says how many runs still wait. The live
  writer is `quiet`: its own failures go to the debug log.
- **What is set aside stays.** `.refused` and `.bad` files count toward
  `max_bytes` and are never sent or removed by the store.
- **A file names its runs and its time.** The count is of the runs it holds;
  a file rewritten from a killed process's `.tmp` or a damaged one keeps the
  time its runs were first kept, which `on_disk_since` reads, and gets a
  name of its own: the new time follows the old.

Log lines name an error by type and code: a server quotes the row in its
text.
