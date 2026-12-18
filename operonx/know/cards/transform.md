# transform

Plain code between blocks: it shapes data, computes, formats. No I/O.

## Use when
- You change data: build a prompt input, pick fields, compute a total.

## Not when
- It only says yes or no: `check`.
- It reads or writes anything outside (a database, the network, a file): use the
  block of that kind (`store`, `http`, `blob`...).

## The time and a random number
A parameter `now` or `seed` left unwired is given by the run: an aware UTC
`datetime`, an `int`; once per run, on its trace. Replay: `scratch={"$now": ..,
"$seed": ..}`. Draw from `random.Random(seed)`.

<!-- facts -->

## Config
None. A transform names no resource, by rule.

## Example
```python
import asyncio

from operonx import END, START, ExecOp, graph, transform


@transform
def total(prices: list) -> dict:
    "The sum of the prices, rounded to cents."
    return {"total": round(sum(prices), 2)}


@graph
def bill(prices):
    t = total(prices=prices)
    START >> t >> END


out = asyncio.run(ExecOp(bill, params={"prices": None}).run(inputs={"prices": [1.5, 2.25]}))
assert out["total"] == 3.75
```

## Pitfalls
- No `sqlite3`, `httpx`, `requests`, `open(`, `subprocess`, clock or hub in the body
  or its helpers: lint B2 fails it.
- Return a dict: its keys are the outputs. Write a one-line docstring.
- `@op` is the 1.x name; prefer `@transform`.

<!-- neighbours: check, store, http -->
