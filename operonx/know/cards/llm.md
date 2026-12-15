# llm

A model call: text in, text or parsed fields out.

## Use when
- You want free text, or fields parsed from it.

## Not when
- A label or score from a trained model: `decide`.
- The model picks its own steps: `agent`.
- A fixed rule, yes or no: `check`.

<!-- facts -->

## Config
```yaml file=resources.yaml
llm:assistant:
  api_type: openai  # or azure, vllm, gemini, anthropic
  api_key: ${LLM_API_KEY}
  base_url: ${LLM_BASE_URL}
  model: gpt-4o-mini
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, bootstrap, graph
from operonx.providers.ops import LLMOp


@graph
def intent(message):
    ask = LLMOp.of(
        resource="assistant",
        prompt="Intent of: {message}, as <intent>x</intent>",
        fields=["intent: str"],  # gives out["intent"]
        message=message,
    )
    START >> ask >> END


bootstrap()  # ./resources.yaml
out = asyncio.run(ExecOp(intent, params={"message": None}).run(inputs={"message": "refund"}))
assert out["intent"] == "refund"
```

## Pitfalls
- An answer that does not parse fails (`invalid`): `on_error`.
- `stream=True` streams `content`.
- Retry is set on the resource (`retry:`).

<!-- neighbours: decide, agent, check -->
