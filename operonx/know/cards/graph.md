# graph

A graph of blocks, run as one node of another graph.

## Use when
- The path is fixed and you wire it yourself.
- A group of blocks is used in several graphs, or reads better as one node.

## Not when
- The model should pick each step: `agent`.
- The same steps per item of a list: `map`.

<!-- facts -->

## Config
None. Write it with `@graph`; its parameters are its inputs.

## Example
```python
import asyncio

from operonx import END, START, ExecOp, graph, transform


@transform
def double(x: int) -> dict:
    return {"result": x * 2}


@transform
def label(value: int) -> dict:
    return {"text": f"= {value}"}


@graph
def inner(x):
    d = double(x=x)
    START >> d >> END


@graph
def outer(n):
    sub = inner(x=n)  # a graph used as a node; its outputs are sub["..."]
    t = label(value=sub["result"])
    START >> sub >> t >> END


out = asyncio.run(ExecOp(outer, params={"n": None}).run(inputs={"n": 5}))
assert out["text"] == "= 10"
```

## Pitfalls
- Every `@graph` at module level. Wiring only: no logic, no I/O, no Python `if`.
- A setting is a graph input; a different shape is another graph (B6).
- A newer item should replace the run still going: `@graph(lane=True)` (`operonx know lane`).
- The answer is the outputs of the blocks wired to `END`.

<!-- neighbours: agent, map, branch -->
