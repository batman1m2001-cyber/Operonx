# let a newer item replace the older run

<!-- also: lane, barge-in, interrupt a reply, switchmap, take latest -->
A lane: a graph of which one run lives at a time. For work a newer item makes pointless: a
spoken answer cut by the caller, a search while someone types. Never for work that must
finish (saving, sending, paying): keep it outside the lane (lint B11).

1. [easy] Put the steps that may be cut in one graph and mark it: `@graph(lane=True)`.
   Use it as any graph: `reply = answer(text=heard["text"])`. A newer item stops the run
   still going and takes its place; a run that ended keeps its result.
2. [hard] Branch before the lane on what the item means:
   `heard >> if_(heard["kind"] == "new", reply).if_(heard["kind"] == "unsure",
   reply.hold).else_(reply.resume)`. `reply.stop`, `.hold` and `.resume` are nodes; an op
   body never holds the lane.
3. [easy] What the next run must know goes in a declared cell (`PARENT.declare`); then the
   answer is written out too (`t["text"] >> PARENT["text"]`). A run's writes are a draft until its first result leaves the lane: cut before that, it wrote
   nothing; cut after, what it wrote stays. `reply.stop` before that drops them too.
4. [hard] In a lane an op reads a copy of a cell: return the new value, a change in place is
   lost. A `@board` is not a draft: a write on it is seen at once and stays.
5. [hard] Clean up in the op's `finally`: it runs beside the new run, so touch only the
   op's own things there. A cut op cannot `yield` a last word: say it in an op before the
   lane, on the way in (`heard >> hush >> reply`: fade out, tell the caller's side to stop).
6. [easy] No `.parallel()` or `.collect()` on an edge into a lane, and no `journal=`: both
   are refused. The trace marks each run `kept` or `dropped`, and by which item.
