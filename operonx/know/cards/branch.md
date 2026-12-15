# branch

Chooses the path, and joins its own arms.

## Use when
- One of two or more paths runs, by a value in the graph.

## Not when
- Only "stop here or go on": a `check` with a `result`.
- One path per item of a list: `map`.
- Routes of an API: one `ServiceOp` per route, never an `if action == ...` (B4).

<!-- facts -->

## Config
None. Made with `if_(...)`, not a class.

## Example
```python
import asyncio

from operonx import END, START, ExecOp, graph, transform
from operonx.core.ops import if_


@transform
def size(n: int) -> dict:
    return {"big": n > 10}


@transform
def shrink(n: int) -> dict:
    return {"n": n // 10}


@transform
def show(n: int) -> dict:
    return {"text": f"n = {n}"}


@graph
def tidy(n):
    s = size(n=n)
    small = shrink(n=n)
    routed = if_(s["big"] == True, small).build()  # noqa: E712
    out = show(n=routed.join("n", default=n))  # the arm's n, or n
    START >> s >> routed
    out >> END


run = ExecOp(tidy, params={"n": None}).run
assert asyncio.run(run(inputs={"n": 50}))["text"] == "n = 5"
assert asyncio.run(run(inputs={"n": 3}))["text"] == "n = 3"
```

## Pitfalls
- Compare a Ref with a literal; combine with `&` `|` `~`, never `and`/`or`.
- No glue node after the arms: read `routed.join(name, default=...)`.

<!-- neighbours: check, map, graph -->
