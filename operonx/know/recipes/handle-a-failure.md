# handle a failure

A block that fails does not raise: the run records it in `"$errors"` and skips what
depends on it.

1. [easy] A failure for a moment (timeout, 429, 5xx): retry on the resource (`retry:
   {max_attempts: 3}`) or the block (`retry=Retry(max_attempts=3)`). Never a loop in code.
2. [easy] A deadline: `timeout=Timeout(...)` on the block.
3. [easy] Another path on failure: `block.on_error(handler)`. The handler takes `failed`:
   `type`, `message`, `attempts`, `block`, `kind`.
4. [hard] Branch on `failed["type"]`: timeout, transport, refused, denied, limit,
   not_found, conflict, invalid, internal.
5. [easy] In a test or a batch script, `ExecOp(g, errors="raise")` raises at the first
   failure no handler takes.

```python
import asyncio

from operonx import END, PARENT, START, ExecOp, graph, transform


@transform
def parse(text: str) -> dict:
    return {"n": int(text)}


@transform
def told(failed: dict) -> dict:
    return {"why": failed["type"]}


@graph
def read(text):
    p = parse(text=text)
    t = told()
    p.on_error(t)
    t["why"] >> PARENT["why"]
    START >> p >> END


out = asyncio.run(ExecOp(read, params={"text": None}).run(inputs={"text": "x"}))
assert out["why"] == "internal"
```
