# add an llm step

A model call inside a graph. The card: `operonx know llm`.

1. [easy] Declare the model in `resources.yaml` as `llm:<name>` (`api_type`, `model`,
   `api_key: ${LLM_API_KEY}`). Put every `${VAR}` name in `.env.example` too.
2. [easy] In the feature's graph add `ask = LLMOp.of(resource="<name>", prompt="... {text}",
   text=text)`. Each keyword that is not an option fills its `{place}` in the prompt.
3. [easy] For fields, not text: `fields=["intent: str"]`, then read `ask["intent"]`.
4. [hard] Say what a failed call does: `ask.on_error(handler)` (`operonx know handle a
   failure`). With no handler, what depends on `ask` does not run.
5. [easy] Wire it: `START >> ... >> ask >> ... >> END`.
6. [easy] Test with a fake model: `api_type: fake` in the test's resources, or
   `operonx.testing.fake_model(...)`. Never call a real model in a test.
7. [easy] Run `operonx check`.
