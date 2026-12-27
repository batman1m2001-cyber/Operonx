# board

What the blocks of one run share while they run; gone when it ends.

## Use when
- A running block must see a change *now*: a clock, a stop flag, a live client.

## Not when
- One block hands a value to the next: wire the port.
- The next item needs it: `PARENT.declare`.
- It outlives the run: `store`, or `cache` if it may be lost.

<!-- facts -->

## Config
None. A class with typed fields.

## Example
```python
import asyncio
from dataclasses import dataclass

from operonx import END, START, ExecOp, board, graph, op


@dataclass
class Clock:
    turns: int = 0


@board
class CallBoard:
    "One phone call."

    clock: Clock  # made with no arguments
    keys: list = []  # fresh for each run


@op
def next_turn(board: CallBoard) -> dict:  # asked for by its type, never wired
    board.clock.turns += 1
    return {"turn": board.clock.turns}


@op
def say(text: str, board: CallBoard) -> dict:
    return {"said": f"{board.clock.turns}: {text}"}


@graph
def turn(text):
    n = next_turn()
    s = say(text=text)
    START >> n >> s >> END


out = asyncio.run(ExecOp(turn, params={"text": None}).run(inputs={"text": "hi"}))
assert out["said"] == "1: hi"
```

## Pitfalls
- A `transform` or a `check` takes no board; a graph with one takes no `journal=`.
- A test gives its own: `run(inputs, boards=[CallBoard(...)])`.

<!-- neighbours: cache, store -->
