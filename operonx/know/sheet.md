# operonx {{version}}: the sheet

Anything else: `operonx know <name>`. Signatures are read from
the code: `T?` may be None (its default); `*` in yaml: required.

{{imports graph,transform,check,Verdict,START,END,ExecOp,bootstrap,Store,Outside,Retry,Timeout,map_,JobOp,ServiceOp,operon,http,LLMOp,EmbeddingOp,DecisionOp,StoreConfig,fake_model,fake_embed,fake_decide,fake_http,operonx.core.ops.if_}}

## Blocks: called in a `@graph`, inputs as keywords; `b["port"]` reads an output

- graph: `@graph{{sig graph skip=fn}}` on `def g(a, b)`: its params are the graph's inputs; build the blocks, then `START >> x >> y >> END`. A graph called in another is one block.
- transform: `@transform{{sig op keep=retry,timeout,cache}}` on `def f(x: T, y: T = d) -> dict`: the keys are its outputs. No I/O.
- check: `@check`, the same options, on `def f(...) -> Verdict | bool`: out ok, reason and the yes result's keys. No I/O. `Verdict{{sig Verdict}}`
- llm: `LLMOp.of{{sig LLMOp.of types=LLMOp}}`; `**kwargs`: the prompt's `{name}`s and {{in LLMOp skip=prompt,messages,seed,frequency_penalty,presence_penalty,logprobs,top_logprobs,n,user}} -> {{out LLMOp}}, and one per `fields` entry (`"path as name: T"`; `path?` may be absent)
- embed: `EmbeddingOp.of{{sig EmbeddingOp.of}}` in {{in EmbeddingOp}} -> {{out EmbeddingOp}}
- decide: `DecisionOp.of{{sig DecisionOp.of}}`: {{ports DecisionOp}}
- http: `X = Outside{{sig Outside}}`; `X.call{{sig operonx.providers.ops.http.HttpOp skip=resource}}` in {{in operonx.providers.ops.http.HttpOp}} -> {{out operonx.providers.ops.http.HttpOp}}
- store: `S = Store{{sig Store}}`; `@S.reads` / `@S.writes{{sig Store.writes skip=fn}}` on `def f(db, x: T) -> ...`; called in a graph -> value
- branch: `if_{{sig operonx.core.ops.if_}}`, more `.if_(c, t)`, ended by `.else_(t)` or `.build()`: the block `br`; `br.join{{sig operonx.BranchOp.join}}`: the arm's output
- map: `map_{{sig map_}}`

Wiring: `a >> b`, `[a, b] >> c`. `b.on_error(h)` returns `h`; `h` runs only when `b` failed for good, and gets `failed`: {{attrs operonx.Failed}}; type {{values FAILURE_TYPES}}.
Other kinds ({{rare}}): `operonx know <kind>`.

## Run, entries, tests

- `ExecOp{{sig ExecOp keep=graph,params,errors,max_concurrency}}`; `await e.run(inputs)` -> outputs dict; `errors="raise"`: `OpFailed` on a failed block
- `JobOp{{sig JobOp keep=name,graph,items,inputs,key,output,concurrency,on_error,retry,timeout,fail_run}}`
- `job.run_sync(resume=False)` -> `JobRun`: {{attrs operonx.app.jobs.record.JobRun skip=job,run_id,path,started,ended,meta,resume_from,counts}}
- `@operon{{sig operon}}` holds the project's `JobOp`s and `ServiceOp{{sig ServiceOp}}`s; `http{{sig http}}`
- `bootstrap{{sig bootstrap}}` -> hub; `hub.register(StoreConfig(path=...), "store:main", persist=False)`: the store's path from an option
- `Retry{{sig Retry}}`; `Timeout{{sig Timeout}}`
- `fake_model{{sig fake_model}}`, `fake_embed{{sig fake_embed}}`, `fake_decide{{sig fake_decide}}`, `fake_http{{sig fake_http}}`: a `with` in a test

## resources.yaml: `<category>:<name>: {field: value}`, values may be `${VAR:default}`

- store: {{fields store}}
- llm: {{fields llm skip=proxy,cost_per_cached_token,cost_per_cache_write_token,generation_extras,retry_on_empty,tool_calling}}; openai, vllm add {{fields llm:openai extra=1 skip=batch_flush_interval,batch_poll_interval,batch_timeout,batch_size}}
- embed: {{fields embed skip=api_version,max_length,output_name,tokenizer_path,input_name,ssl}}
- decide: {{fields decide skip=long_context,split_on_overflow,script,model_path,meta,outputs,activation,threshold,threads}}
- http: {{fields http skip=keepalive,follow_redirects,verify_ssl}}
- every resource: `retry: {Retry's fields}`, {{also}}. Others ({{rare_resources}}): `operonx know resource <category>`.

## Rules that cause mistakes

1. A check's yes names its outputs in the call, `Verdict(True, result={"words": n})`; a no with `result=` ends the graph, and every end gives `result` in one shape.
2. An `on_error` handler's value is read through an edge: `h >> nxt`, and `nxt` gives that parameter a default. Never a cell: after a failed block nothing runs.
3. Retry and timeout: on the resource (`retry:`, `timeout:`), never a loop in code.
4. Usage and cost: read `run.usage`, `run.by_model`; never thread them by hand.
5. Settings come from `${VAR:default}` in resources.yaml; never `os.environ` in code. `bootstrap()` after argparse.
6. A transform or check does no I/O; files are read and written by the entry around the run.
7. A job's results are its last block's outputs; never name a graph parameter `name`.
8. `operonx check` runs by itself after each edit; run it yourself only for the full verdict.
9. Never read the library's source: `operonx know <Name>`.
10. A model answer unparsed, or rejected by `validators=` (`{field: [allowed, ...]}`, or a function of the parsed dict giving a bool), is asked again `max_retries` times, then fails as `invalid` to `on_error`.

## Example: `python notes.py tag --input data/notes.txt`, one note per line

```toml file=operonx.toml
[project]
name = "notes"
```

```yaml file=resources.yaml
store:main: {api_type: sqlite, path: data/notes.db}
llm:fast: {api_type: vllm, base_url: "${NT_URL:http://127.0.0.1:8000/v1}", api_key: "${NT_KEY:EMPTY}", model: small, timeout: 30, retry: {max_attempts: 3}}
llm:big: {api_type: openai, base_url: "https://api.openai.com/v1", api_key: "${NT_BIG_KEY:EMPTY}", model: gpt-4o-mini, timeout: 60}
```

```text file=.env.example
NT_URL=
NT_KEY=
NT_BIG_KEY=
```

```python file=notes.py
import argparse, json, sys
from operonx import END, START, Store, Verdict, bootstrap, check, graph, transform
from operonx.app import JobOp
from operonx.providers.ops import LLMOp

NOTES = Store(
    "notes",
    "Each note's tag.",
    resource="store:main",
    tables=["tags"],
    schema="create table if not exists tags (id text primary key, tag text);",
)


@NOTES.writes(idempotent=True)
def save(db, id: str, tag: str = None) -> int:
    db.execute("insert or replace into tags values (?, ?)", (id, tag))
    return 1


@check
def long_enough(id: str, text: str) -> Verdict:
    if len(text.split()) < 3:  # no: the graph ends with this result
        return Verdict(False, "too short", result={"id": id, "tag": None, "error": None})
    return Verdict(True, result={"words": len(text.split())})


@transform
def ask_failed(failed: dict) -> dict:  # runs only when `ask` failed for good
    return {"error": failed["type"]}


@transform
def finish(id: str, tag: str = None, error: str = None) -> dict:
    return {"result": {"id": id, "tag": tag, "error": error}}


@graph
def tag_note(id, text):
    ok = long_enough(id=id, text=text)
    ask = LLMOp.of(
        resource="fast",
        fallback=["big"],
        text=text,
        fields=["tag: str"],
        prompt={"system": "Tag the note. Answer JSON with a key tag.", "user": "{text}"},
        parser="json",
        max_retries=1,
        retry_hint=False,
    )  # unparsed: asked again
    failed = ask_failed()
    ask.on_error(failed)
    kept = save(id=id, tag=ask["tag"])
    end = finish(id=id, tag=ask["tag"], error=failed["error"])
    START >> ok >> ask >> kept >> end >> END
    failed >> kept


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="notes.py")
    ap.add_argument("command", choices=["tag"])
    ap.add_argument("--input", required=True)
    args = ap.parse_args(argv)
    bootstrap()
    with open(args.input, encoding="utf-8") as f:
        items = [{"id": str(i), "text": t} for i, t in enumerate(f.read().splitlines())]
    run = JobOp("tag", graph=tag_note, items=items, key="id").run_sync()
    print(json.dumps({"tags": [r["result"] for r in run.results.values()], "usage": run.usage}))
    return 1 if run.failed else 0


if __name__ == "__main__":
    sys.exit(main())
```
