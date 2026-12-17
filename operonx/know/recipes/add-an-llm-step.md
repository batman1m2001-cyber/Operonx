# add an llm step

A model call inside a graph, with its failure rules. The card: `operonx know llm`.

1. [easy] Declare the model in `resources.yaml` as `llm:<name>` (`api_type`, `model`,
   `api_key: ${LLM_API_KEY}`), with `timeout:` (each request) and `retry:` (`max_attempts`,
   `initial`, `backoff`, `jitter`; 429, 5xx, timeouts, no connection). That is the only
   retry: no loop in code. Put every `${VAR}` name in `.env.example` too.
2. [easy] `ask = LLMOp.of(resource="<name>", prompt={"system": "...", "user": "... {text}"},
   text=text)`. Each keyword that is not an option fills its `{place}` (`str.format`:
   `{{` is a brace). A template read from a file is a graph input: `prompt=template`.
3. [easy] For fields, not text: `fields=["violation: str", "evidence?: list"]` (`?` may be
   absent), `parser="json"` for a JSON answer; read `ask["violation"]`. A key inside an
   object: `"result.violation as violation"`; missing, the answer did not parse.
4. [easy] An answer that does not parse, asked once more as the same request:
   `max_retries=1, retry_hint=False`. Still unparsed, the block fails `invalid`.
5. [easy] Another model when this one failed for good (not on `invalid`):
   `fallback=["<other>"]`; `ask["model_used"]` says which answered.
6. [hard] Say what a failed call does: `ask.on_error(handler)` (`operonx know handle a
   failure`). With no handler, what depends on `ask` does not run, and in a job the item
   fails with `<block>: <what happened>`: name the block after the stage (`scanner = ...`).
7. [easy] `ask["usage"]` sums every request of the block (re-asks, fallback) with
   `requests`, `ask["by_model"]` the same per model; a job item's `usage` and
   `by_model` sum its blocks (`operonx know add a job over a list`).
8. [easy] Test with a fake model: `api_type: fake` in the test's resources, or
   `operonx.testing.fake_model(...)`. Never call a real model in a test.

<!-- also: re-ask, reask, parse, unparsed, fallback, max_retries, retry_hint, fields, parser, prompt, system, messages, usage -->
