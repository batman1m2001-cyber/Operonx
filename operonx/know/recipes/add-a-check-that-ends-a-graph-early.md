# add a check that ends a graph early

A rule that stops the graph with an answer when it says no. The card: `operonx know check`.

1. [easy] Write `@check def name(...) -> Verdict:` with a one-line docstring. It reads its
   inputs only: no I/O (lint B2).
2. [easy] Return `Verdict(True)` to go on; `Verdict(True, result={"state": s})` goes on
   with a value, read `gate["state"]` (the dict written in the call). One check, not a
   check and a transform working the same thing out twice.
3. [easy] Return `Verdict(False, "bot", result={"exit": "bot"})` to end the graph: its
   outputs are `{"result": {"exit": "bot"}, "decided": True}` (one `result`, never wrap
   it in another). `Verdict(False, "why")` with no `result` only says no.
4. [easy] Wire it first: `START >> gate >> the_rest`. The blocks after it run only on yes.
5. [hard] Make the `result` the same shape the graph gives when it runs to the end, so
   callers read one shape. The normal path may give `result` too (`last >> END`); when the
   check ended the graph, its result wins. Only `decided` is the check's alone.
6. [easy] Test both: one input that passes, one that ends early.
