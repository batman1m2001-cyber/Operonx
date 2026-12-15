# agent

A model that picks its own steps among a closed list of tools.
<!-- requires: operonx_agents -->

## Use when
- The model should choose the steps and tools for each question.

## Not when
- The path is fixed: write a `graph` of blocks.
- One model call answers it: `llm`.

<!-- facts -->

## Config
```yaml file=resources.yaml
llm:assistant:
  api_type: openai
  api_key: ${LLM_API_KEY}
  base_url: ${LLM_BASE_URL}
  model: gpt-4o-mini
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, bootstrap, graph
from operonx.agents import Agent, AgentOp, Model, tool


@tool(readonly=True)
def order_status(order_id: str) -> str:
    """The shipping status of an order.

    Args:
        order_id: The order's id, like A1.
    """
    return f"{order_id} is shipped"


support = Agent(name="support", model=Model("assistant"), tools=[order_status])


@graph
def desk(question):
    a = AgentOp.of(agent=support, input=question)  # out: output
    START >> a >> END


bootstrap()
out = asyncio.run(ExecOp(desk, params={"question": None})
                  .run(inputs={"question": "Status of order A1?"}))
assert "A1 is shipped" in out["output"]
```

## Pitfalls
- It calls only what is in `tools=[...]`: blocks, graphs, `@tool` functions (B8).
- A block used as a tool keeps its kind.

<!-- neighbours: graph, llm, tool, memory -->
