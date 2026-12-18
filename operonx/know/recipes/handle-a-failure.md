# handle a failure

A block that fails does not raise: the run records it in `"$errors"` and skips what
depends on it.

1. [easy] A failure for a moment (timeout, 429, 5xx, no connection, also inside a block's
   own error): retry on the resource (`retry:` with `max_attempts:`, `initial:`, numbers or
   `${VAR}`: `llm:`, `embed:`, `decide:`) or on the block (`retry=Retry(max_attempts=3,
   initial=1)`). Never a loop in code. An error the resource retried is not retried again.
2. [easy] A deadline: `timeout:` on the resource (each request), or
   `timeout=Timeout(run=30)` on the block (each attempt).
3. [easy] Another path on failure: `block.on_error(handler)`. The handler takes `failed`:
   `type`, `message`, `attempts`, `block`, `kind`.
4. [hard] Go on after the failure: wire the handler to the block's next one too
   (`START >> ask >> nxt`, `h >> nxt`); `nxt` reads both with defaults
   (`content=ask["content"], err=h["err"]`, `def nxt(content=None, err=None)`) and runs
   after whichever ran. Also when `ask` sits in a branch: `nxt` is the block after the
   join. Not a declared cell: after a failed block nothing runs, so nothing reads it
   (`operonx check` refuses that form at the reader's line).
5. [hard] Branch on `failed["type"]`: timeout, transport, refused, denied, limit,
   not_found, conflict, invalid, internal.
6. [easy] In a test or a batch script, `ExecOp(g, errors="raise")` raises at the first
   failure no handler takes.
7. [easy] The log: a failure a handler takes, or an attempt a job runs again, is one line
   (`Op ask failed, and its on_error handler takes it: ...`); an unhandled one, and an
   item's last attempt, its traceback. Every failure's traceback is in its trace node.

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

<!-- also: retry, Retry, timeout, Timeout, failure_type, TRANSIENT, on_error, error, errors, backoff, attempts, 429, 5xx -->
