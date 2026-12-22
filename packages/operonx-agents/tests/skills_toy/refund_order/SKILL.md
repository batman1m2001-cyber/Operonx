---
name: refund_order
description: Refund an order when the customer asks and the order qualifies.
tools: [lookup_order, refund]
inputs: {order_id: str, reason: str?}
---

Refund only paid orders younger than 30 days. Say what was refunded.

## Steps
1. `lookup_order` as order — fetch the order
2. `check_refund_rules` — the order qualifies, or the reason it does not
3. `refund` — pay the money back
