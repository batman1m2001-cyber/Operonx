# add a job over a list

One run per item, with a record on disk and resume.

1. [easy] Write the graph for one item. A dict item fills its parameters by name, and
   every field must be one (the key too); `input="case"` hands the whole item to one.
2. [easy] Declare it in the `@operon`: `JobOp("score", graph=score_one, items=...,
   key="id")`. `items` is a list, a function that yields dicts, or a `.jsonl` path.
3. [easy] `output="out/x.jsonl"` exports each success. `reduce=graph` runs once at the
   end with every result.
4. [easy] Run it: `operonx run score`; `operonx run score --resume` skips done keys.
5. [hard] A per-item failure: `on_error="skip"` goes on with the next item.
6. [easy] Never name a graph parameter `name`: a job builds the graph with `name=`.

```python
import asyncio

from operonx import END, START, graph, transform
from operonx.app import JobOp


@transform
def words(text: str) -> dict:
    return {"words": len(text.split())}


@graph
def count(id, text):
    w = words(text=text)
    START >> w >> END


job = JobOp("count", graph=count, items=[{"id": "a", "text": "one two"}], key="id")
run = asyncio.run(job.run())
assert run.status == "ok" and run.results["a"]["words"] == 2
```
