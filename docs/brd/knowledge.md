# Knowledge

### K1 · Traces are never lost and never deleted · decision
where: `operonx/telemetry/writer.py`, `operonx/telemetry/runs/unsent.py`, `operonx/telemetry/runs/clickhouse.py`
The owner's rule: a store that is down or slow delays traces, it never drops them. What cannot be written waits on disk. A file is removed only after the store has confirmed all of it, and nothing kept is removed to make room. Losing runs is allowed only at the folder's limit (which is a setting), counted and warned. Python stays; no new service or dependency for this.
