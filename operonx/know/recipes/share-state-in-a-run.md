# share state in a run

Where a value of a run goes. The card: `operonx know board`.

1. [easy] The next block needs it: wire the output (`b(x=a["x"])`).
2. [easy] The next *item* needs it (a history, a counter): a cell,
   `PARENT.declare(turns=[])`, read `PARENT["turns"]`, written `a["turns"] >> PARENT["turns"]`.
   Blocks that may write it at once need `reducers={"turns": operator.add}` (or
   `operonx.reducers.add_messages`): `fn(what it holds, what was written)`. Without one the
   build fails; `allow_race=["turns"]` says the last write may win.
3. [easy] A block already running must see it now (a clock, a stop flag), or it cannot be
   copied (a client, an `asyncio.Event`): a `@board` class with typed fields. A block asks
   for it with a parameter of that type (`board: CallBoard`); nothing is wired.
4. [easy] The run's id, its caller's connection, what the caller passed:
   `run_context().run_id`, `.connection`, `.context`. The time and a seed of a pure block:
   parameters named `now` and `seed`.
5. [hard] It must outlive the run: a `store` (or a `cache`), never a board.
6. [easy] A test gives the run its board: `run(inputs, boards=[CallBoard(clock=fake)])`.

```python
import asyncio
import operator

from operonx import END, PARENT, START, ExecOp, graph, transform


@transform
def note(word: str) -> dict:
    return {"notes": [word]}


@graph
def collect(word):
    PARENT.declare(notes=[], reducers={"notes": operator.add})  # two writers: joined
    a = note(word=word)
    b = note(word=word)
    a["notes"] >> PARENT["notes"]
    b["notes"] >> PARENT["notes"]
    START >> [a, b] >> END


out = asyncio.run(ExecOp(collect, params={"word": None}).run(inputs={"word": "hi"}))
assert out["$cells"]["notes"] == ["hi", "hi"]  # the cell at the end of the run
```
<!-- also: PARENT, PARENT.declare, declare, declared cell, cell, cells, shared, shared state, shared variable, global state, reducer, reducers, operator.add, add_messages, allow_race, race, last write wins, counter, history, loop state -->
