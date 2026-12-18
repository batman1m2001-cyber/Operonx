# add a job that drains a queue

One graph leaves work in a queue; a job takes each waiting message and ends. The card:
`operonx know queue`.

1. [easy] Declare the backend: `queue:main` in `resources.yaml` (`api_type: sqlite`,
   `path:`; `memory` only in one process).
2. [easy] Declare the queue once: `ORDERS = Queue("orders", "One sentence.",
   resource="queue:main")`.
3. [easy] The graph that leaves work: `sent = ORDERS.publish(message=order,
   key=order["id"])`. A `key` makes a second publish of it fail with `conflict`.
4. [easy] The job: `JobOp("pack", graph=pack_one, items=ORDERS, input="order")`. Each
   waiting message is one item.
5. [easy] Start it by hand (`operonx run pack`) or on a clock (`operonx know run a job on
   a clock`).
6. [hard] Make `pack_one` safe to run twice for one order: a message can come again after
   a crash.
