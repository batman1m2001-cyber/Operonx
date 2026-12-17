# llm

A model call: text in, text or parsed fields out.

## Use when
- Free text, or fields parsed from it.

## Not when
- A trained model's label: `decide`; the model picks steps: `agent`.

<!-- facts -->

## Config
```yaml file=resources.yaml
llm:assistant:
  api_type: openai  # azure, vllm, gemini, anthropic
  api_key: ${LLM_API_KEY}
  base_url: ${LLM_BASE_URL}
  model: gpt-4o-mini
  retry: {max_attempts: 3, initial: 1}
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
        prompt={"system": "Name the intent.", "user": "{message}, as <intent>x</intent>"},
        fields=["intent: str"],  # out["intent"]
        max_retries=1, retry_hint=False,  # unparsed: sent again as it was
        message=message,
    )
    START >> ask >> END


bootstrap()
out = asyncio.run(ExecOp(intent, params={"message": None}).run(inputs={"message": "refund"}))
assert out["intent"] == "refund"
```

## Pitfalls
- Still unparsed: `invalid`; any failure: `ask.on_error(h)`.
- `usage` sums every request, re-asks too.

<!-- neighbours: decide, agent, check -->
