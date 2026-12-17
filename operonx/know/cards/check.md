# check

A rule on the data: yes or no, and why. A no with a `result` ends its graph.

## Use when
- A fixed rule decides if the rest of the graph should run, or if data is valid.

## Not when
- It changes the data: `transform`.
- A trained model judges: `decide`. A safety rule on text: `guardrail`.

<!-- facts -->

## Config
None. Outputs: `ok`, `reason`.

## Example
```python
import asyncio

from operonx import END, START, ExecOp, Verdict, check, graph, transform


@check
def long_enough(text: str) -> Verdict:
    "Three words at least; else the case ends as skipped."
    if len(text.split()) >= 3:
        return Verdict(True)
    return Verdict(False, "too short", result={"label": "skipped"})


@transform
def label(text: str) -> dict:
    return {"label": "read"}


@graph
def triage(text):
    gate = long_enough(text=text)
    lab = label(text=text)
    START >> gate >> lab >> END


run = ExecOp(triage, params={"text": None}).run
assert asyncio.run(run(inputs={"text": "one two three"}))["label"] == "read"
assert asyncio.run(run(inputs={"text": "hi"}))["result"] == {"label": "skipped"}
```

## Pitfalls
- A `bool` only says no; `Verdict(False, why, result=...)` ends the graph.
- An ending check's `result` wins over the normal path's. `decided` is reserved.
- No I/O (B2). A raise fails as `invalid`.
- `Verdict(True, result={"s": v})` goes on with `gate["s"]`; dict in the call.
- After `END`, a no stops the chain.

<!-- neighbours: transform, decide, guardrail, branch -->
