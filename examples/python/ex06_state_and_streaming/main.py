"""06 State, Side-Channels & Interrupts — a board, EmitOp, InterruptOp.

The three mechanisms a long-lived workflow needs and a pure request/response
pipeline never does:

* **@board** — what the ops of one run share, outside the dataflow. An op
  asks for it by the type of a parameter; the run makes it, or is given one
  (``run(boards=[...])``).
* **EmitOp** — a side channel. Progress, telemetry, partial UI updates go
  out on a named channel without becoming graph outputs, so they never
  distort the topology. Fire-and-forget: no subscriber, no cost.
* **InterruptOp** — a visible node that suspends until the caller answers.
  Human-in-the-loop approval is a node in the DAG, not a hidden callback.

Tier 1 — pure compute, no API keys. Run from this directory:

    uv sync
    uv run python main.py
"""

from __future__ import annotations

import asyncio

from operonx import board
from operonx.core import END, PARENT, START, EmitOp, ExecOp, InterruptOp, graph, op

# ── @board: state that outlives a single op ─────────────────────────────


@board
class Order:
    """The order while it is worked on."""

    qty: int
    log: list


@op
def take_order(item: str, qty: int, order: Order):
    """Write the board, then hand the dataflow onward."""
    order.qty = qty
    order.log.append(f"took {qty}x{item}")
    return {"line": f"{qty} x {item}"}


@op
def price_it(line: str, unit_price: float, order: Order):
    total = round(order.qty * unit_price, 2)
    order.log.append(f"priced at {total}")
    return {"total": total}


@op
def audit(total: float, order: Order):
    return {"receipt": f"{total} | " + " -> ".join(order.log)}


@graph
def order_flow(item, qty, unit_price):
    order = take_order(item=item, qty=qty)
    priced = price_it(line=order["line"], unit_price=unit_price)
    done = audit(total=priced["total"])
    done["receipt"] >> PARENT["receipt"]
    START >> order >> priced >> done >> END


# ── EmitOp: a side channel that is not a graph output ───────────────────


@op
def step_one(n: int):
    return {"value": n * 2, "note": f"doubled {n}"}


@op
def step_two(value: int):
    return {"value": value + 1, "note": f"incremented to {value + 1}"}


@graph
def progress_flow(n):
    a = step_one(n=n)
    say_a = EmitOp(payload=a["note"], channel="progress")
    b = step_two(value=a["value"])
    say_b = EmitOp(payload=b["note"], channel="progress")

    b["value"] >> PARENT["value"]
    START >> a >> b >> END
    # An EmitOp has no outputs, so it must still reach an exit or the
    # graph reports it as unreachable.
    a >> say_a >> END
    b >> say_b >> END


# ── InterruptOp: suspend inside the DAG until a human answers ───────────


@op
def draft_refund(amount: float):
    return {"plan": f"refund {amount:.2f}"}


@op
def settle(plan: str, response: bool):
    return {"outcome": f"{'EXECUTED' if response else 'REJECTED'}: {plan}"}


@graph
def approval_flow(amount):
    draft = draft_refund(amount=amount)
    approve = InterruptOp(payload=draft["plan"], timeout=5)
    final = settle(plan=draft["plan"], response=approve["response"])
    final["outcome"] >> PARENT["outcome"]
    START >> draft >> approve >> final >> END


# ── Runners ─────────────────────────────────────────────────────────────


async def run_order() -> None:
    result = await ExecOp(
        order_flow(item=PARENT["item"], qty=PARENT["qty"], unit_price=PARENT["unit_price"])
    ).run(
        inputs={"item": "widget", "qty": 3, "unit_price": 4.5},
        boards=[Order(log=["order opened"])],  # a run may be given its board
    )
    print(f"[order]    {result['receipt']}")


async def run_progress() -> None:
    """mode='custom' yields only what EmitOp sent, filtered by channel."""
    engine = ExecOp(progress_flow(n=PARENT["n"]))
    seen = []
    async for evt in engine.stream({"n": 5}, mode="custom", channels=["progress"]):
        seen.append(evt.payload)
    print(f"[progress] {len(seen)} event(s): {seen}")


async def run_approval() -> None:
    """Answer the interrupt from outside the graph, then let it finish."""
    engine = ExecOp(approval_flow(amount=PARENT["amount"]))
    handle = engine.start(inputs={"amount": 12.5})

    async def approve_when_asked():
        state = handle.state
        for _ in range(200):  # the node registers, then waits
            if state._interrupt_responses:
                break
            await asyncio.sleep(0.01)
        for iid in list(state._interrupt_responses):
            state.resume_interrupt(iid, True)

    approver = asyncio.create_task(approve_when_asked())
    frames = [data async for _op, _ctx, data in handle]
    await approver
    outcome = next((f["outcome"] for f in frames if "outcome" in f), None)
    print(f"[approval] {outcome}")


async def main() -> None:
    await run_order()
    await run_progress()
    await run_approval()


if __name__ == "__main__":
    asyncio.run(main())

# ── the served main flow ───────────────────────────────────────────────
# One main graph, served: ingress in, the three state techniques composed
# as nested graphs, egress out.
from operonx.app.serve import egress, ingress


@op
def unpack(item=None) -> dict:
    """Payload → the fields the flows below consume."""
    item = item if isinstance(item, dict) else {}
    return {
        "item": item.get("item", "widget"),
        "qty": item.get("qty", 3),
        "unit_price": item.get("unit_price", 4.5),
        "n": item.get("n", 21),
        "amount": item.get("amount", 120.0),
    }


@graph
def main_flow():
    request = ingress()
    fields = unpack(item=request["item"])
    receipt = order_flow(item=fields["item"], qty=fields["qty"], unit_price=fields["unit_price"])
    progress = progress_flow(n=fields["n"])
    approval = approval_flow(amount=fields["amount"])
    out = egress(item=approval["outcome"])
    START >> request >> fields >> receipt >> progress >> approval >> out >> END


# ── the application ───────────────────────────────────────────────────
# What puts work into this project: `operonx serve` boots it, and
# operonx.toml points at it with `[project] app = "main:ex06_state_and_streaming"`.
from operonx.app import ServiceOp, http, operon  # noqa: E402


@operon("ex06-state-and-streaming")
def ex06_state_and_streaming():
    ServiceOp(
        "run",
        http("POST", "/run"),
        graph=main_flow,
        description="The one main flow: payload in at ingress, answer out at egress.",
    )
