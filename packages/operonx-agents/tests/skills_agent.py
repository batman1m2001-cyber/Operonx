"""A toy agent with both kinds of skill (``skills_toy/``): ``late_delivery``,
a guide, and ``refund_order``, a procedure of two tools and an op."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from operonx import op
from pydantic import BaseModel

from operonx_agents import Agent, Model, ModelRetry, Skills, tool
from tests.agents import RAN

TOY = Path(__file__).parent / "skills_toy"


class Order(BaseModel):
    order_id: str
    amount: int
    paid: bool = True


@tool(idempotent=False)
async def lookup_order(order_id: str) -> Order:
    """Fetch an order (not idempotent here, so a second run is a fault)."""
    RAN.append(f"lookup:{order_id}")
    if order_id == "unpaid":
        return Order(order_id=order_id, amount=5, paid=False)
    if order_id == "none":
        raise ModelRetry("no such order")
    return Order(order_id=order_id, amount=900)


@tool(idempotent=False, destructive=True)
async def refund(order_id: str, amount: int, reason: str = "not said") -> str:
    """Pay an order back."""
    RAN.append(f"refund:{order_id}:{amount}:{reason}")
    return f"refunded {amount} on {order_id}"


@op
def check_refund_rules(order: Dict[str, Any]) -> dict:
    RAN.append(f"check:{order['order_id']}")
    if not order["paid"]:
        raise ValueError("the order is not paid")
    return {"qualifies": True}


def support(**changes: Any) -> Agent:
    spec: Dict[str, Any] = dict(
        name="support",
        model=Model("m"),
        instructions="You resolve order problems.",
        tools=[lookup_order, refund],
        skills=Skills(TOY, ops=[check_refund_rules]),
    )
    return Agent(**{**spec, **changes})
