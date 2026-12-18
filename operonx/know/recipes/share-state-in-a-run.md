# share state in a run

Live state that several blocks of one run read and change (a session). The card:
`operonx know session`.

1. [easy] Declare it once: `CALL = Session("call", "One sentence.", fields={"clock":
   Clock})`. Each field is a type made with no arguments.
2. [easy] An operation: `@CALL.writes def next_turn(s) -> int:` (or `@CALL.reads`). `s`
   is the live object. In a graph it is a node with one output, `value`.
3. [easy] A block that only reads it: `@op(session=CALL)` gets it as the parameter
   `session`. No node is added.
4. [hard] What must outlive the run goes to a `store` (or a `cache`), not the session.
5. [easy] A `transform` or a `check` takes no session.
