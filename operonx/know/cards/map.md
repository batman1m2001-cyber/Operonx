# map

One graph or block per item of a list; what follows runs once, after every item.

## Use when
- The same steps for each item of a list inside one run (each turn of a call).

## Not when
- Each item should be its own run, with a record and resume: a `JobOp` over the list.
- One of several paths: `branch`.

<!-- facts -->

## Config
None. Made with `map_(block_or_graph, over=list_ref)`.

## Example
```python
import asyncio

from operonx import END, START, ExecOp, graph, map_, transform


@transform
def words(text: str) -> dict:
    return {"items": text.split()}


@transform
def shout(word: str) -> dict:
    return {"loud": word.upper()}


@graph
def loud(text):
    w = words(text=text)
    each = map_(shout, over=w["items"], parallel=4)  # out: results, failures
    START >> w >> each >> END


out = asyncio.run(ExecOp(loud, params={"text": None}).run(inputs={"text": "a b"}))
assert [r["loud"] for r in out["results"]] == ["A", "B"]
```

## Pitfalls
- A failed item is in `failures` (with its `failed`), not in `results`.
- `on_item_failed="fail"` makes the map fail once every item has run.
- An item's graph that ends early never ends the graph around the map.

<!-- neighbours: branch, graph -->
