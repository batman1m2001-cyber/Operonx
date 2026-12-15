# guardrail

A safety rule on text, in or out. It says pass (`ok`) or no, and why.

## Use when
- Text must not go in or out if it breaks a safety rule (a card number, abuse).

## Not when
- A rule on data, not on text safety: `check`.
- A trained model's score you route on: `decide`.

<!-- facts -->

## Config
```yaml file=resources.yaml
guard:outbound: {}  # or {on: llm:moderator} when a rule asks a model
```

## Example
```python
import asyncio
import re

from operonx import END, START, ExecOp, ResourceHub, bootstrap, graph
from operonx.providers.ops.guardrail import GuardrailOp


def no_card_number(key, method, args, kwargs):
    if re.search(r"(?:\d[ -]?){12,}", args[0]):
        raise PermissionError("no card number goes out")


@graph
def safe(text):
    judged = GuardrailOp.of(resource="guard:outbound", text=text)
    START >> judged >> END


bootstrap()
ResourceHub.guard("guard:outbound", no_card_number)
run = ExecOp(safe, params={"text": None}).run
assert asyncio.run(run(inputs={"text": "hello"}))["ok"] is True
assert asyncio.run(run(inputs={"text": "4111 1111 1111 1111"}))["ok"] is False
```

## Pitfalls
- A rule says no by raising `PermissionError`; any other exception is a failure.
- It does not rewrite the text. Branch on `ok`.

<!-- neighbours: check, decide, llm -->
