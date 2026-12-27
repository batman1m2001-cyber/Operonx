# Lanes, the board and the run context

**Status:** started 2026-12-27 on `feat/lanes`, from 2.1.2. Step 1 is built.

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
- [ ] a lane hands its results to the parent as they come: a nested graph hands
      them over only once its run has ended
- [ ] a run that may not be replaced: a branch before the lane may be enough;
      decide on a real flow
- [ ] the trace says a run was replaced, and by which item
- [ ] a journalled run (`journal=`): support it or refuse it at start
- [ ] lint: a step that cannot be taken back (a store write, a message) in a lane
- [ ] measure: a graph without a lane costs the same; a lane with many runs at once

**3. Board**
- [ ] `@board`, asked for by a parameter's type
- [ ] the trace and the flow picture show who reads and who writes it
- [ ] `Session`, `SessionOp` and public `SCRATCH` go

**4. Run context**
- [ ] `run_context()`: connection, clock, seed, ids

**5. What describes it**
- [ ] guide, `operonx know` cards, agent skills, changelog

A release is asked for separately.

## Known limits

- The draft covers writes to a cell. An object kept in a cell and changed in
  place is changed at once, whatever the lane does: return a new value.
- A thread or a request already sent cannot be taken back. Its result is dropped.
- An all-sync lane is never replaced midway: nothing else runs until it ends.
