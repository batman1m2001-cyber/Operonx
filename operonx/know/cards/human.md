# human

Waits for a person's answer (`InterruptOp`), then goes on with it.

## Use when
- A person must approve or answer before the next block runs.

## Not when
- You only tell a person: `notify`.
- A rule or a model can decide: `check`, `decide` or `llm`.

<!-- facts -->

## Config
None. `timeout=` in seconds; 0 waits for ever. With a journal the run parks.

## Example
```python
import asyncio

from operonx import END, START, ExecOp, InterruptOp, graph, transform


@transform
def plan(x: int) -> dict:
    return {"plan": f"delete {x} rows"}


@transform
def execute(plan: str, approved: str = None) -> dict:
    return {"done": plan if approved == "yes" else "skipped"}


@graph
def guarded(x):
    p = plan(x=x)
    ask = InterruptOp(payload=p["plan"])  # out: response, timed_out
    ex = execute(plan=p["plan"], approved=ask["response"])
    START >> p >> ask >> ex >> END


async def main():
    engine = ExecOp(guarded, params={"x": None})
    async for event in engine.stream({"x": 3}, mode="interrupts"):
        assert event.payload == "delete 3 rows"
        assert event.resume("yes")


asyncio.run(main())
```

## Pitfalls
- A served run that asks a person needs a journal (`[durable]`) to wait long.

<!-- neighbours: notify, check -->
