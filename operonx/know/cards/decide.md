# decide

A trained model that classifies or scores. No free text out.

## Use when
- A yes/no, a choice or a score from a trained model, with a probability.
- Your own classifier in an ONNX file: verb `classify`, `api_type: onnx`.

## Not when
- The answer is text, or the model must explain: `llm`.
- A fixed rule decides: `check`.

<!-- facts -->

## Config
```yaml file=resources.yaml
decide:jev:
  api_type: fake  # real: typesafe, openrouter, run; onnx (classify)
  script: [{refund: {noul: 0.9}}]
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, bootstrap, graph
from operonx.providers.ops import DecisionOp

ASK = {"refund": {"type": "noul", "instructions": "The customer asks for a refund."}}


@graph
def judge(state):
    d = DecisionOp.of(resource="decide:jev", state=state, questions=ASK)
    START >> d >> END


bootstrap()
out = asyncio.run(ExecOp(judge, params={"state": None}).run(inputs={"state": "money back"}))
assert out["answers"]["refund"]["noul"] == 0.9
```

## Pitfalls
- `questions` is a static dict: name -> question (noul, choice, score, box).
- A reply that does not answer the questions fails with `invalid`.
- `classify`: `input` is name -> array; one the model does not take is `invalid`.

<!-- neighbours: llm, check, guardrail -->
