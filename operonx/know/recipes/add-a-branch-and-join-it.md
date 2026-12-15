# add a branch and join it

One of several paths runs; what follows reads one value from the arm that ran. The card:
`operonx know branch`.

1. [easy] Compute the condition in a block: `s = size(n=n)` gives `s["big"]`.
2. [easy] `routed = if_(s["big"] == True, arm_a).else_(arm_b).build()`. Leave out
   `.else_()` when the other path does nothing.
3. [easy] Read the result: `routed.join("name", default=...)`. It is the output `name` of
   the arm that ran, or `default` when no arm gives it.
4. [easy] Wire `START >> s >> routed`. The block that reads the join needs no edge.
5. [hard] Combine conditions with `&`, `|`, `~` on Refs, never `and`/`or`/`not`.
6. [hard] Do not add a node that only merges the arms or passes a constant (B5).
7. [easy] Test each arm.
