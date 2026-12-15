# session

State shared by the blocks of one run, gone when the run ends.

## Use when
- Several blocks of one run read and change the same live state (a call's clock).

## Not when
- It must outlive the run: `store`, or `cache` if it may be lost.
- One block hands a value to the next: wire the port.

<!-- facts -->

## Config
No resource for a session on the run. Declare it in code.

## Example
```python
import asyncio
from dataclasses import dataclass

from operonx import END, PARENT, START, ExecOp, Session, graph, op


@dataclass
class Clock:
    turns: int = 0


CALL = Session("call", "One phone call.", fields={"clock": Clock})


@CALL.writes  # a session node, verb set; the live object comes first
def next_turn(s) -> int:
    s.clock.turns += 1
    return s.clock.turns


@op(session=CALL)  # handed the live object: no node added
def say(text: str, session) -> dict:
    return {"said": f"{session.clock.turns}: {text}"}


@graph
def turn(text):
    n = next_turn()
    s = say(text=text)
    s["said"] >> PARENT["said"]
    START >> n >> s >> END


out = asyncio.run(ExecOp(turn, params={"text": None}).run(inputs={"text": "hi"}))
assert out["said"] == "1: hi"
```

## Pitfalls
- A `transform` or a `check` takes no session.
- Each job item is its own run, with its own session.

<!-- neighbours: cache, store -->
