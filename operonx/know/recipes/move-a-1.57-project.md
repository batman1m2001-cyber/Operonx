# move a 1.57 project

`operonx migrate` first, then the lint findings, one rule at a time.

1. [easy] On a clean git tree, run `operonx migrate .`: it lists what must change.
2. [easy] Run `operonx migrate . --write`: it makes only the mechanical renames
   (`ingress` to `trigger`, `Operon(g)` to `ExecOp(g)`, category names). Read the diff.
3. [easy] Run `operonx lint` and fix in this order.
4. [easy] B1: give each `@op` its kind: `@transform`, `@check`, or a library block.
5. [hard] B2: a transform that does I/O is split: the I/O goes to a block of its kind
   (`store`, `http`, `blob`...), the logic stays a transform.
6. [easy] B3: every I/O block names a resource declared in `resources.yaml`. C21, C22:
   each function migrate lists as opening a connection becomes a store operation
   (`operonx know store`).
7. [hard] B4: a flow that routes on an action becomes one `ServiceOp` and graph per route.
8. [easy] B5: delete nodes that only pass a constant or None; read a branch's
   `.join(...)`; parse with `LLMOp(fields=...)`.
9. [hard] B6: a graph whose shape reads config becomes two graphs, or takes a build
   parameter.
10. [hard] B7, B8, B9, B10: the most specific kind, an agent's tools, doors, hot blocks.
    `operonx lint --rules` says each.
11. [easy] Every llm with no `on_error` now stops what depends on it on a bad parse:
    add a handler where the old code read `error`.
12. [easy] Run `operonx check` until it says ok.
