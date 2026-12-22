# Agents: operonx-agents

Agents live in their own package, **operonx-agents**, built on operonx and
imported as `operonx.agents` (an alias of `operonx_agents`; both names are
the same modules). The old built-in `operonx.agents` was removed in 1.16;
`MIGRATION.md` maps each of its names to the new one.

```bash
pip install operonx-agents    # until it is on PyPI: from its repository
```

An agent is a spec — `Agent(name, model, instructions, tools, limits,
...)`, data, not a class to subclass — and `Runner` runs it: model → tools
→ model, as plain async code inside one op. Every turn, model call and
tool call is recorded under that op, so a trace reads `agent → turn[i] →
model, <tool>`. For a typed, deadline-bounded single model call inside a
graph (a classifier, an extractor), use `llm_step` instead: see the
operonx-agents README.

## An agent, a tool, a run

```yaml file=resources.yaml
llm:assistant:
  api_type: openai
  api_key: ${LLM_API_KEY}
  base_url: ${LLM_BASE_URL}
  model: gpt-4o-mini
```

```python file=orders.py
from operonx.agents import Agent, Model, UsageLimits, tool

ORDERS = {"A1": "shipped", "A2": "processing"}


@tool(readonly=True)
def order_status(order_id: str) -> str:
    """The shipping status of an order.

    Args:
        order_id: The order's id, like A1.
    """
    return f"{order_id} is {ORDERS.get(order_id, 'unknown')}"


support = Agent(
    name="support",
    model=Model("assistant"),  # llm:assistant in resources.yaml
    instructions="You answer questions about orders. Use the tools.",
    tools=[order_status],
    limits=UsageLimits(turns=6, tool_calls=10),
)
```

```python
import asyncio

import operonx
from operonx.agents import Runner

from orders import support


async def main():
    operonx.bootstrap(resources="resources.yaml")
    res = await Runner.run(support, "What is the status of order A1?")
    assert res.status == "completed", res.error
    assert "A1 is shipped" in res.output
    assert res.turns == 2 and res.usage.input_tokens > 0


asyncio.run(main())
```

- `@tool` reads what the model is shown from the signature and the
  docstring (`Args:`), and validates the model's arguments before the
  function runs; a bad argument becomes one tool message naming the field,
  which the model reads and fixes. A tool is still a function: call it to
  test it.
- An agent runs only the tools it owns. A model that names another
  agent's tool gets "no tool named ...".
- `res.status` is `completed`, `limit` (a `UsageLimits` cap ran out:
  `res.limit_hit`), `interrupted` (a call waits for a human), `blocked` (a
  hook's tripwire) or `failed` (`res.error`, never a silent `{}`).
- `Runner.stream(agent, input)` yields the events as they happen
  (`RunStarted`, `TextDelta`, `ToolCallStarted`/`Finished`,
  `ApprovalRequired`, ..., `RunFinished` with the result).
- `session=` (`InMemorySession`, `RedisSession`, `SQLiteSession`) keeps a
  conversation across runs.

## Approvals: a run that stops for a human

A tool with `approval=` does not run until someone says yes. The run does
not wait in the process: it saves its state and ends `interrupted`, and
`Runner.resume` finishes it — in any process that opens the same store.

```python
import asyncio

import operonx
from operonx.agents import Agent, Approve, Model, Runner, SQLiteStateStore, tool

REFUNDED = []


@tool(idempotent=False, approval=lambda ctx, args: args["amount"] > 500)
def refund(order_id: str, amount: int) -> str:
    """Refund an order. Over 500 needs a human."""
    REFUNDED.append((order_id, amount))
    return f"refunded {amount} on {order_id}"


cashier = Agent(name="cashier", model=Model("assistant"), tools=[refund])


async def main():
    operonx.bootstrap(resources="resources.yaml")
    store = SQLiteStateStore("runs.db")
    res = await Runner.run(cashier, "Please refund 900 on A1", store=store)
    assert res.status == "interrupted" and REFUNDED == []
    (asked,) = res.interruptions
    assert (asked.tool, asked.args) == ("refund", {"order_id": "A1", "amount": 900})

    # later, anywhere the same store is open
    done = await Runner.resume(cashier, res.run_id, store=store, approvals={asked.id: Approve()})
    assert done.status == "completed" and REFUNDED == [("A1", 900)]


asyncio.run(main())
```

- `Deny("reason")` refuses the call; the model reads the refusal and the
  reason. An interruption left unanswered keeps waiting with the same id.
- `approval="always"` asks for every call; a `ToolPolicy` can `ask` or
  `deny` per tool. A policy's `deny` never reaches a human.
- `verify=(ctx, args, result) -> True | str` checks a call's effect after it
  runs (the row written, the status changed): `@tool(verify=lambda ctx, args,
  result: orders.status(args["order_id"]) == "refunded" or "not refunded")`.
  Only `True` confirms; a reason, an exception or a timeout reaches the model
  as an error saying the call ran but did not take effect, so it cannot report
  a success that did not happen. The verdict is in the trace
  (`operonx.tool.verified`).

## Long-term memory: a few items per person

A session is what was said; a memory item is what is kept of it — a
preference, a goal, a fact, a constraint — short, sourced, and listed to
the person it is about so they can correct or delete it.

A memory is a store the library writes: the `store:` resource (sqlite or
postgres) says where, `Memory(...)` says what, and its three operations
`recall`, `keep` and `forget` run on the store's handle, in the same
transaction as any other store on that resource.

```yaml
store:main:
  api_type: sqlite
  path: data/app.db
```

```python norun
import time

from operonx_agents.memory import Memory, memory_tools

MEMORY = Memory("assistant", "What the assistant keeps about each person.",
                resource="store:main")  # kinds=, id_length=, refresh_expires= if not the defaults

a = MEMORY.keep(owner="ann", item={"kind": "preference", "text": "Prefers short reports",
                                   "source": {"conversation": "c1"}})["item"]
again = MEMORY.keep(owner="ann", item={"kind": "preference", "text": "prefers  SHORT reports"})
assert again["item"]["id"] == a["id"]  # the same thing twice is one item, refreshed
MEMORY.keep(owner="ann", item={"kind": "fact", "text": "Renting until June",
                               "expires": time.time() + 180 * 86400})
MEMORY.keep(owner="bob", item={"kind": "goal", "text": "Buy a car"})
assert [i["text"] for i in MEMORY.recall(owner="ann", query="short report")["items"]] == [
    "Prefers short reports"]
assert len(MEMORY.recall(limit=None)["items"]) == 3  # owner=None: every owner

tools = memory_tools(
    MEMORY,
    owner=lambda ctx: ctx.deps,  # the run's person: never an argument the model fills
    check=lambda text: "an amount" if any(c.isdigit() for c in text) else None,
    confirm=True,  # remember / forget wait for the person's approval
)
assert [t.spec.name for t in tools] == ["recall", "remember", "forget"]
```

- `owner=` is a scope: given, an operation sees only that owner's items;
  `memory_tools` always passes the run's owner (`owner(ctx)`), so a model
  cannot ask for someone else's. With no owner, `recall` lists every owner
  and `keep(key=...)` may move an item to another owner.
- `keep` gives the item back, with its id; `forget` gives `done`.
- `check(text)` is your rule on what may be kept; `remember` refuses with
  its reason. `remember` and `forget` read their effect back (`verify`).
- `expires` stops an item counting. A `codec=` (`encode/decode(text,
  place)`) seals the text at rest.
- A project operation that reads the memory with other stores marks it as
  any store: `@MEMORY.reads @LEDGER.reads def household(db): ...`; inside
  it, `MEMORY.recall(...)` runs on that handle.

**As a block of a graph.** Called in a `@graph`, an operation is a node of
kind `memory` (`MemoryOp`): `recall` (`owner`, `query` or `key`, `limit` →
`items`), `keep` (`item`, `owner`, `key` → `item`), `forget` (`key`,
`owner` → `done`).

```python norun
@graph
def answer(person: str, question: str):
    known = MEMORY.recall(owner=person, query=question)
    replied = AgentOp.of(agent=assistant, input=question, deps=known["items"])
    START >> known >> replied >> END
```

It fails as a `store` block (`conflict`, `timeout`, `denied`); a `keep` is
never retried. Recall by meaning is not built.

## Serve it: `agent_service`

`agent_service(agent, listener, store=...)` is an operonx `ServiceOp`:
make it in the project's `@operon` like any other, and `operonx serve` runs it.

```python file=shop.py
from operonx.app import http, operon
from operonx.agents import Agent, InMemoryStateStore, Model, agent_service, tool


@tool(idempotent=False, approval=lambda ctx, args: args["amount"] > 500)
def refund(order_id: str, amount: int) -> str:
    """Refund an order. Over 500 needs a human."""
    return f"refunded {amount} on {order_id}"


cashier = Agent(name="cashier", model=Model("assistant"), tools=[refund])


@operon
def shop():
    agent_service(cashier, http("POST", "/cashier"), store=InMemoryStateStore())
```

```toml file=operonx.toml
[project]
app = "shop:shop"
```

```python
import json

from operonx.app import Application
from starlette.testclient import TestClient

with TestClient(Application.find(".").asgi()) as client:
    parked = client.post("/cashier", json={"input": "Refund 900 on A1"}).json()
    assert parked["status"] == "interrupted"
    (asked,) = parked["interruptions"]

    answer = {"run_id": parked["run_id"], "approvals": {asked["id"]: "approve"}}
    done = client.post("/cashier/resume", json=answer).json()
    assert done["status"] == "completed" and done["output"] == "Done: refunded 900 on A1"

    # the same door, read as it happens: one server-sent event per event
    stream = client.post(
        "/cashier", json={"input": "Refund 20 on A2"}, headers={"accept": "text/event-stream"}
    )
    events = [json.loads(x[6:]) for x in stream.text.splitlines() if x.startswith("data: ")]
    assert events[0]["type"] == "RunStarted" and events[-1]["type"] == "RunFinished"
    assert events[-1]["result"]["output"] == "Done: refunded 20 on A2"
```

- A run is `{"input": "...", "session_id"?: "..."}` (or a bare string); a
  resume is `{"run_id": ..., "approvals": {"<id>": "approve" | "deny" |
  {"deny": "<reason>"}}}`, sent to `POST <path>/resume` — the route
  `ServiceOp(resume=)` adds to an http door.
- A JSON caller gets the result: `status`, `output`, `run_id`,
  `interruptions`, `usage`, `turns`, `error`. A caller sending `Accept:
  text/event-stream`, and every `websocket(...)` door, gets each event as
  it happens, the last `RunFinished` with that result. A websocket's
  requests (runs and resumes) run in turn on its connection.
- A body it cannot read is answered `{"status": "invalid", "error": ...}`
  and runs nothing.
- `store=` is required: an interrupted run waits there, so use
  `SQLiteStateStore` or `RedisStateStore` when the process can restart.

## In a graph: `AgentOp`

```python
import asyncio

import operonx
from operonx import END, START, ExecOp, graph, op
from operonx.agents import AgentOp

from orders import support


@op
def shout(answer: str) -> dict:
    return {"loud": answer.upper()}


@graph
def flow(question):
    answered = AgentOp.of(agent=support, input=question)
    s = shout(answer=answered["output"])
    START >> answered >> s >> END


async def main():
    operonx.bootstrap(resources="resources.yaml")
    out = await ExecOp(flow, params={"question": None}).run(
        {"question": "What is the status of order A2?"}
    )
    assert out["loud"] == "DONE: A2 IS PROCESSING"


asyncio.run(main())
```

An agent is a spec, not an op: `AgentOp.of(agent=..., input=...)` runs it as
one step, like `LLMOp.of(...)`, with `session_id` and `deps` as optional
inputs. Its outputs are `output`, `status`, `usage`, `interruptions`,
`state_id`, `error` and `messages`: the conversation the model last saw,
its tool messages included, for a step that checks the answer against what
the tools returned. `AgentOp.of(agent=..., stream=True, input=...)` is a
transient `event` stream for an `EmitOp` instead.

## Tools that are ops and graphs

An `@op` or a `@graph` is a tool as it is: put it in `tools=[...]`, or wrap it in `tool(...)` for
the flags. What the model is shown comes from its function's signature and docstring, as for
`@tool`. A call runs it as a step of the agent's run (`operonx.invoke`), so its ops are in the
trace under that tool call, and the studio opens the call onto the graph.

```python
import asyncio

import operonx
from operonx import END, START, ExecOp, graph, op
from operonx.agents import Agent, AgentOp, Model, tool


@op
def fetch_order(order_id: str) -> dict:
    return {"row": {"id": order_id, "state": "shipped"}}


@op
def describe(row: dict) -> dict:
    return {"text": f"{row['id']} is {row['state']}"}


@graph
def order_report(order_id: str):
    """A one-line report on an order.

    Args:
        order_id: The order's id, like A1.
    """
    f = fetch_order(order_id=order_id)
    d = describe(row=f["row"])
    START >> f >> d >> END


clerk = Agent(
    name="clerk",
    model=Model("assistant"),
    instructions="You report on orders. Use the tools.",
    tools=[tool(order_report, readonly=True)],
)


@graph
def desk(question):
    a = AgentOp.of(agent=clerk, input=question)
    START >> a >> END


async def main():
    operonx.bootstrap(resources="resources.yaml")
    handle = ExecOp(desk, params={"question": None}).start(
        {"question": "Give me the order report for A1"}
    )
    out = await handle.result()
    assert out["output"] == "Done: A1 is shipped"
    names = {n.op_full_name for n in handle.trace.nodes}
    # the tool call, the graph's own run, and its ops, each under the one before
    assert {"desk.a.turn.order_report", "desk.a.turn.order_report.order_report",
            "desk.a.turn.order_report.order_report.d"} <= names  # fmt: skip


asyncio.run(main())
```

- The model reads the target's outputs: one output is its value, several are a JSON object.
- Every tool rule holds: arguments are validated before it runs, the policy and approvals apply,
  and a failure inside it (`OpFailed`) is a message the model reads, not a failed run.
- An op or a graph runs on its arguments alone, so it cannot take a `RunContext`. A tool that
  needs `ctx.deps` is a `@tool` function that reads them and `await invoke(...)`s the op.
- `agent.describe()` is the agent as JSON: model, instructions, limits, context and each tool's
  kind (`function`, `op`, `graph`, `agent`, `mcp`) with what the policy decides for it, and its
  skills. The studio draws the agent card from it.

## Skills: ways of doing things

A tool is one action; a skill is how to do a kind of task. Each is a folder with a `SKILL.md`
(Claude Code's format), and `skills=` gives an agent the ones in a folder.

- A **guide** is words. The system prompt ends with one line per guide, and the model reads the
  rest with a `load_skill` tool when a task needs it, the other files of the folder too.
- A **procedure** has a `## Steps` section whose lines name targets. The agent gets it as one
  tool, whose arguments are `inputs:`, and its steps run in order.

```markdown file=skills/late_delivery/SKILL.md
---
name: late_delivery
description: Answer a customer whose parcel is late.
---

Say where the parcel is and give the new date. Over 7 days late, offer a refund.
```

```markdown file=skills/refund_order/SKILL.md
---
name: refund_order
description: Refund an order when the customer asks and the order qualifies.
tools: [find_order, pay_back]
inputs: {order_id: str, reason: str?}
---

Refund only paid orders. Say what was refunded.

## Steps
1. `find_order` as order — fetch the order
2. `check_rules` — the order qualifies, or the reason it does not
3. `pay_back` — pay the money back
```

```python
import asyncio

import operonx
from operonx import op
from operonx.agents import Agent, Approve, InMemoryStateStore, Model, Runner, Skills, tool

RAN = []


@tool(readonly=True)
def find_order(order_id: str) -> dict:
    """Fetch an order."""
    RAN.append("find_order")
    return {"order_id": order_id, "amount": 900, "paid": True}


@op
def check_rules(order: dict) -> dict:
    if not order["paid"]:
        raise ValueError("the order is not paid")
    return {"qualifies": True}


@tool(idempotent=False, approval="always")
def pay_back(order_id: str, amount: int) -> str:
    """Pay an order back."""
    RAN.append("pay_back")
    return f"refunded {amount} on {order_id}"


clerk = Agent(
    name="clerk",
    model=Model("assistant"),
    tools=[find_order, pay_back],
    skills=Skills("skills", ops=[check_rules]),
)


async def main():
    operonx.bootstrap(resources="resources.yaml")
    store = InMemoryStateStore()
    res = await Runner.run(clerk, "Please refund order A1", store=store)
    (asked,) = res.interruptions  # the third step waits, with its real arguments
    assert (asked.tool, asked.args) == ("pay_back", {"order_id": "A1", "amount": 900})

    done = await Runner.resume(clerk, res.run_id, store=store, approvals={asked.id: Approve()})
    assert done.output == "Done: refunded 900 on A1"
    assert RAN == ["find_order", "pay_back"]  # the finished steps did not run again


asyncio.run(main())
```

- A step is ``1. `target` — what it does``. The target is a tool the agent owns, or an `@op` /
  `@graph` in `Skills(ops=[...])`; `as name` names its result. A type in `inputs:` is `str`, `int`,
  `float`, `bool`, `list` or `dict`; `?` makes it optional.
- Steps are wired by name: a parameter takes the input, or the key of an earlier step's result,
  with its name, the latest winning. The whole result is there too, under the `as` name or the
  target's. Steps hand each other plain JSON data: annotate a parameter to get its type back.
- A step is a call like any other: the policy, hooks, approvals and `verify` apply, and it has its
  own step in the trace. The first one that fails or is refused ends the procedure, and the model
  reads which one, why, and what already ran. The answer of the last step is the skill's.
- Mark a tool or an op that must not run twice `idempotent=False` (`ops=[tool(charge,
  idempotent=False)]`): after a crash it is reported as unknown, never run again.
- A path is from the current directory; `only=["refund_order"]` takes some of the folder. A skill
  that cannot work raises `SkillError` when the agent is made, with the file, line, rule and fix.
- `operonx skills list`, `show NAME` and `lint` read the project's skills. `lint` checks: S1 the
  frontmatter, S2 a one-line description, S3 a target that names nothing, S4 a tool the agent does
  not own or `tools:` does not list, S5 a step whose value nobody gives, S6 a name that is taken.

## Check the path: trajectory evals

An agent eval is an operonx `Eval` (page 7) of the service's graph. The
evaluators read how the answer was reached from the case's trace.

```json file=datasets/orders.jsonl
{"id": "a1", "input": "What is the status of order A1?", "trajectory": {"tool_calls": [{"name": "order_status", "args": {"order_id": "A1"}}]}}
{"id": "a2", "input": "Order A2: what is its status?", "trajectory": {"tool_calls": [{"name": "order_status", "args": {"order_id": "A2"}}]}}
{"id": "hello", "input": "Hello", "trajectory": {"tool_calls": []}}
```

```python
import operonx
from operonx.app import http
from operonx.app.evals import Eval, trajectory
from operonx.agents import InMemoryStateStore, agent_service
from operonx.agents.evals import no_tool_errors, output_valid, tool_not_called, turns_at_most

from orders import support

service = agent_service(support, http("POST", "/support"), store=InMemoryStateStore())

operonx.bootstrap(resources="resources.yaml")
ev = Eval(
    "orders",
    graph=service.graph,
    dataset="dataset:orders",
    evaluators=[
        trajectory.tool_calls(mode="strict", args="subset"),  # the case's "trajectory"
        no_tool_errors(),
        turns_at_most(3),
        tool_not_called("refund"),
        output_valid(str),
    ],
)
s = ev.run_sync().meta["eval"]
assert (s["cases"], s["pass_rate"]) == (3, 1.0)
```

- Also: `tool_called(name, args=..., times=...)`, `cost_at_most(usd)`.
  Each takes `agent=` to judge one agent's steps (an `as_tool` sub-agent
  records its own).
- `dataset_from_runs(store, RunFilter(...))` turns recorded runs into
  cases: what the agent was asked, the calls it made as the reference
  trajectory, its answer as `expected`.

## In tests: a scripted model

```python
import asyncio

from operonx.agents import Runner
from operonx.agents.testing import ScriptedLLM, asks, says, scripted

from orders import support


async def main():
    model = ScriptedLLM(asks(("order_status", {"order_id": "A2"})), says("A2 is on its way."))
    with scripted(assistant=model):  # llm:assistant answers from the script
        res = await Runner.run(support, "where is A2?")
    assert res.output == "A2 is on its way." and model.calls == 2


asyncio.run(main())
```

A script item may also be a function `(messages, params) -> reply`, for a
model that answers by rule.

## Tools on an endpoint without tool calling: `tool_calling`

An `llm:` resource says how it carries tool calls: `tool_calling: api`
(the default: `tools=` on the request), `schema`, or `none`. A vLLM server
started without `--tool-call-parser` answers 400 to `tools=` but enforces
a json_schema; declare it `schema` (with `structured_output: native`) and
the same agent runs its tools there:

```yaml
llm:inhouse:
  api_type: openai
  model: google/gemma-4-E2B-it
  base_url: ${LLM_API_URL}
  structured_output: native
  tool_calling: schema
```

On `schema` the tools are listed in the system prompt and each reply is
one JSON object, `{"tool": "order_status", "args": {...}}` or
`{"final": ...}`, constrained by the schema; the last budgeted turn may
only answer. The stored history, approvals, limits, compaction and the
streamed text are the same as on `api`. A reply that is neither is
re-asked (it counts against `output_retries`). `operonx-agents probe`
measures which value an endpoint needs.

Refused before any request: a `Model(..., fallback=[...])` whose resources
declare different values, and an agent with tools on a `none` resource.
`agent.describe()["tool_calling"]` shows the value per resource.

```python
import asyncio

from operonx.agents import Runner
from operonx.agents.testing import ScriptedLLM, says, scripted

from orders import support


async def main():
    model = ScriptedLLM(
        says('{"tool": "order_status", "args": {"order_id": "A2"}}'),
        says('{"final": "A2 is on its way."}'),
        structured_output="native",
        tool_calling="schema",
    )
    with scripted(assistant=model):
        res = await Runner.run(support, "where is A2?")
    assert res.output == "A2 is on its way."
    assert "tools" not in model.requests[0]  # the tools went in the system prompt


asyncio.run(main())
```
