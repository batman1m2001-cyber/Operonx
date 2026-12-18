# add a job over a list

One run per item, with a record on disk and resume.

1. [easy] Write the graph for one item. A dict item fills its parameters by name, and
   every field must be one (the key too); `input="case"` hands the whole item to one.
2. [easy] `JobOp("score", graph=score_one, items=..., key="id", concurrency=4)`: in the
   `@operon`, or in a command-line program's `main`. `items` is a list, a function that
   yields dicts, or a `.jsonl` path.
3. [easy] Run it: `operonx run score` (`--resume` skips done keys), or in a program
   `run = job.run_sync(resume=False)`. `run.results[key]` is that item's graph outputs,
   `run.errors[key]` a failed item's error, `run.items` each item's `key`, `status`, `error`.
4. [hard] An item that fails does not stop the others (`on_error="skip"`, the default).
   Its error reads `<block>: <what happened>`; a block is named after its variable, so
   `scanner = LLMOp.of(...)` fails as `scanner: ...`. `fail_run=False`: the run is ok anyway.
5. [easy] `output="out/x.jsonl"` or `output=fn` (`fn(key, outputs)`) exports each success
   as it ends; `reduce=graph` runs once at the end with every result.
6. [easy] Never name a graph parameter `name`: a job builds the graph with `name=`.
7. [easy] What the services spent, counted by the library from what each answered:
   `run.usage` and `run.cost_usd`, per kind of block `run.by_kind["llm"]` and
   `run.by_kind["embed"]` (the embedding service's `prompt_tokens`, `requests`), per
   resource `run.by_model["flash"]`, `run.by_model["bge"]` (each `{"usage", "cost_usd"}`;
   a fallback's answers under its own name; a failed attempt is no request); each item's
   too (`run.items`), in `run.json` and `items.jsonl`. Never count usage yourself.

```python
from operonx import END, START, graph, transform
from operonx.app import JobOp


@transform
def words(text: str) -> dict:
    return {"words": len(text.split())}


@graph
def count(id, text):
    w = words(text=text)
    START >> w >> END


job = JobOp("count", graph=count, items=[{"id": "a", "text": "one two"}, {"id": "b"}], key="id")
run = job.run_sync()
assert run.results["a"]["words"] == 2 and "b" in run.errors
```

<!-- also: JobOp, JobRun, ItemResult, run_sync, results, on_item, fail_run, concurrency, resume, batch, usage, cost, cost_usd, by_kind, by_model, tokens, prompt_tokens, run record, embedding usage, requests -->
