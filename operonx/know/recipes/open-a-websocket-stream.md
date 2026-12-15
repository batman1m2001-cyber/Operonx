# open a websocket stream

One run per connection; many items in and out. The cards: `operonx know trigger`,
`operonx know reply`.

1. [easy] In the graph, take items with `src = ingress()`: one item per frame.
2. [easy] Work on `src["item"]` with ordinary blocks.
3. [easy] Send back with `egress(item=...)`, once per answer. One `reply` for each kind
   of answer (lint B9).
4. [easy] Declare it: `ServiceOp("echo", websocket("/echo"), graph=echo,
   max_inflight=8)` in the `@operon`.
5. [hard] Live state of the connection (a clock, a gate) goes in a `session`
   (`operonx know share state in a run`).
6. [hard] A block that runs for every packet is hot: `@trigger(transient=True)` or
   `@reply`. Put nothing between two hot blocks (B10).
7. [easy] Test with `TestClient(...).websocket_connect(path)`: see the trigger card.
