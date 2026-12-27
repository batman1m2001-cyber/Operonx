# Lanes, the board and the run context

**Status:** started 2026-12-27 on `feat/lanes`, from 2.1.2. Steps 1 to 5 are built; for 2.2.0.

## Why

A flow that talks to someone can be interrupted. Work already running for the
previous item is then pointless, and today each op has to find that out by
itself, from flags kept in a shared object. An op that forgets to ask is a bug,
and so is a flag the next turn cleared before the previous one read it.

Values of a run are also reached in too many ways: an op's output, `PARENT`,
`PARENT.declare`, `SCRATCH`, `Session` with `SessionOp`, `current_connection()`,
and the `now` / `seed` parameters.

## The design: four places for a value, one rule for interruption

| Place | For | Written |
|---|---|---|
| wire | what the next op needs | when the op yields |
| declared cell | what the next item needs | at once; in a lane, see below |
| board | what a running op must see now | at once |
| run context | the run's id, connection, clock, seed | never, read only |

**A lane is a graph with one more rule: one run of it is alive at a time.**

```python
@graph(lane=True)
def answer(text): ...

reply = answer(text=heard["text"])
heard >> (if_(heard["kind"] == "new", reply)
  .if_(heard["kind"] == "unsure", reply.hold)
  .else_(reply.resume))
```

1. A newer item replaces the run still going. Other ops of the older item go on.
2. A run's writes to declared cells are a draft until its first result leaves
   the lane (an exit op's first yield; the end of the run if it yields none).
   Replaced before that, it wrote nothing. Replaced after, what it wrote stays.
3. `stop`, `hold`, `resume` are nodes. An op body never holds the lane.
   `hold` takes effect at an op's next yield.

Use one when a newer item makes the older one pointless. Never for work that must
finish: saving, sending, paying.

## Checklist

**1. Lane, the core**
- [x] a newer item replaces the live run; a finished run's result stands
- [x] the draft, committed through the reducers at the first result
- [x] `stop`, `hold`, `resume`
- [x] a stream policy on an edge into a lane is refused at build

**2. Lane, the rest**
- [x] a lane hands its results to the parent as they come
- [x] a run that may not be replaced: a branch before the lane is enough; no feature
- [x] the trace says a run was replaced, and by which item (`lane`, `replaced_by`)
- [x] a journalled run is refused: which run was replaced depends on when the item came
- [x] an op in a lane reads a copy of a declared cell, so a change in place cannot escape
      the draft
- [x] the draft is written when the exit op yields, not when the result is handled: a run
      cut just after its first word was heard and not written
- [x] a held run gives back its concurrency slots
- [x] lint B11: a store write, a queue, a notify inside a lane
- [x] measured: a graph without a lane costs the same; a lane with many runs at once

**3. Board**
- [x] `@board`, asked for by a parameter's type; `boards=` gives a run its own
- [x] the IR shows who takes it and which fields the code names (it cannot tell a read from
      a write: `board.gate.open()` may be either)
- [x] `Session`, `SessionOp`, `SCRATCH` and `scratch=` are gone; `operonx migrate` says so
- [x] a graph with a board is refused a journal: a resume would start with an empty one

**4. Run context**
- [x] `run_context().connection` replaces `current_connection()`
- [x] `now` and `seed` stay parameters of a pure block: a second way to read them would
      bring back the problem this plan removes. A replay gives them with `now=`, `seed=`

**5. What describes it**
- [x] guide, `operonx know` cards and recipes, IR contract, changelog, migration

## Known limits

- A thread or a request already sent cannot be taken back. Its result is dropped.
- A cut op's `finally` runs beside the new run.
- An all-sync lane is never replaced midway: nothing else runs until it ends.
- A value that cannot be copied, in a cell a lane reads, is refused when it is read: it
  belongs on a board.
