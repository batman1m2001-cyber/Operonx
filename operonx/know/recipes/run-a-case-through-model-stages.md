# run a case through model stages

One graph per case: gates, model stages, each of which may end the case, and a last
stage whose failure is only recorded. Over a list of cases: `operonx know add a job
over a list`. Fewer pages to read: this one is the whole shape.

1. [easy] A gate: `@check ... -> Verdict`. `Verdict(False, "why", result=row)` ends the
   case: its outputs' `result` is `row` (never `result={"result": row}`); `Verdict(True)`
   goes on.
2. [easy] A stage that ends the case or goes on with what it worked out: one check,
   `return Verdict(True, result={"state": state})`; the next block reads `ok["state"]`.
   The dict is written in the call: its keys are read from the source.
3. [easy] A model stage: `LLMOp.of(resource=..., prompt=template, fields=[...],
   parser="json", max_retries=1, retry_hint=False, **values)`. A template read from a
   file is a graph input. A key that must be there: `"result.violation as violation"`
   (missing: re-asked, then the block fails `invalid`); `?` marks one that may be absent.
4. [easy] Another model when one failed for good: `fallback=["<other>"]`; read
   `ask["model_used"]`. `ask["usage"]` sums its requests.
5. [hard] A stage whose failure must not fail the case: `ask.on_error(h)`, then
   `h >> nxt` beside `ask >> nxt`, and `nxt` gives each read a default. Inside a branch
   too (`nxt` is the block after the join). Not a declared cell: after a failed block
   nothing runs.
6. [easy] A stage only some cases take: `if_(cond, ask).build()`, read `.join("x",
   default=None)` (`operonx know branch`).
7. [easy] Every end gives `result` in one shape, the last block's too.
8. [easy] Pure rules (windows, rendering, reading answers) are plain functions the
   transforms call: test them without a graph.

```python
import asyncio

from operonx import END, START, ExecOp, Verdict, check, graph, transform
from operonx.providers.ops import LLMOp
from operonx.testing import fake_model


@check
def flagged(violation: bool, reason: str = "") -> Verdict:
    "No violation ends the case; else it goes on with what was found."
    if not violation:
        return Verdict(False, "clean", result={"exit": "clean"})
    return Verdict(True, result={"state": {"reason": reason}})


@transform
def told(failed: dict) -> dict:
    return {"err": failed["type"]}


@transform
def finish(state: dict, soft: str = None, err: str = None) -> dict:
    return {"result": {"exit": "scored", "reason": soft or state["reason"], "error": err}}


@graph
def score(text):
    scan = LLMOp.of(
        resource="flash",
        prompt={"system": "Judge.", "user": "{text}"},
        text=text,
        fields=["result.violation as violation: bool", "result.reason? as reason: str"],
        parser="json",
        max_retries=1,
        retry_hint=False,
    )
    ok = flagged(violation=scan["violation"], reason=scan["reason"])
    soften = LLMOp.of(
        resource="flash",
        prompt={"system": "Soften.", "user": "{state}"},
        state=ok["state"],
        fields=["result.reason as soft: str"],
        parser="json",
    )
    h = told()
    soften.on_error(h)
    fin = finish(state=ok["state"], soft=soften["soft"], err=h["err"])
    START >> scan >> ok >> soften >> fin >> END
    h >> fin


def run(*script):
    with fake_model(*script, key="flash"):
        return asyncio.run(ExecOp(score, params={"text": None}).run(inputs={"text": "t"}))["result"]


said = '{"result": {"violation": true, "reason": "rude"}}'
assert run(said, '{"result": {"reason": "curt"}}')["reason"] == "curt"
assert run('{"result": {"violation": false}}') == {"exit": "clean"}
failed = run(said, {"status": 400})
assert failed["reason"] == "rude" and failed["error"]
```

<!-- also: pipeline, stages, gate, scorer, scoring, flagged, soften, early exit, go on after failure -->
