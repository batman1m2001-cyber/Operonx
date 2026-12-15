# tool

A tool served from outside: an MCP server. PLANNED: no block yet. Today an
agent's tool is a block, a graph or a `@tool` function of the project.
<!-- requires: operonx_agents -->

## Use when
- An agent chooses when to call it.

## Not when
- The flow always calls it: wire the block (`http`...).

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
Today: a graph as an agent's tool.
```python
import asyncio

from operonx import END, START, ExecOp, bootstrap, graph, transform
from operonx.agents import Agent, AgentOp, Model, tool


@transform
def describe(order_id: str) -> dict:
    return {"text": f"{order_id} is shipped"}


@graph
def order_report(order_id: str):
    """A report on an order.

    Args:
        order_id: The order's id, like A1.
    """
    d = describe(order_id=order_id)
    START >> d >> END


clerk = Agent(name="clerk", model=Model("assistant"),
              tools=[tool(order_report, readonly=True)])


@graph
def desk(question):
    a = AgentOp.of(agent=clerk, input=question)
    START >> a >> END


bootstrap()
out = asyncio.run(ExecOp(desk, params={"question": None})
                  .run(inputs={"question": "The order report for A1"}))
assert out["output"] == "Done: A1 is shipped"
```

## Pitfalls
- The model reads its docstring and signature.

<!-- neighbours: agent, http -->
