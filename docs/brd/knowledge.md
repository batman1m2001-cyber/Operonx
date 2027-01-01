# Knowledge

### K1 · Traces are never lost and never deleted · decision
where: `operonx/telemetry/writer.py`, `operonx/telemetry/runs/unsent.py`, `operonx/telemetry/runs/clickhouse.py`
The owner's rule: a store that is down or slow delays traces, it never drops them. What cannot be written waits on disk. A file is removed only after the store has confirmed all of it, and nothing kept is removed to make room. Losing runs is allowed only at the folder's limit (which is a setting), counted and warned. Python stays; no new service or dependency for this.

### K2 · What an eval statistic or gate change must keep · decision

where: operonx/app/evals/ (stats.py, gate.py, measures.py)
why: owner's rules. A gate's default behaviour does not change unless the changelog says so. Each statistic is checked a second way (by hand, or a known package used only in tests) and intervals by simulation (about 95% cover); ten thousand pairs in about a second; no heavy new dependency; text normalisation is the caller's, plain by default, for any language.
