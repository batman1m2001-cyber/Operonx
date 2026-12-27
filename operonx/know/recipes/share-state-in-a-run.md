# share state in a run

Where a value of a run goes. The card: `operonx know board`.

1. [easy] The next block needs it: wire the output (`b(x=a["x"])`).
2. [easy] The next *item* needs it (a history, a counter): a cell,
   `PARENT.declare(turns=[])`, read `PARENT["turns"]`, written `a["turns"] >> PARENT["turns"]`.
3. [easy] A block already running must see it now (a clock, a stop flag), or it cannot be
   copied (a client, an `asyncio.Event`): a `@board` class with typed fields. A block asks
   for it with a parameter of that type (`board: CallBoard`); nothing is wired.
4. [easy] The run's id, its caller's connection, what the caller passed:
   `run_context().run_id`, `.connection`, `.context`. The time and a seed of a pure block:
   parameters named `now` and `seed`.
5. [hard] It must outlive the run: a `store` (or a `cache`), never a board.
6. [easy] A test gives the run its board: `run(inputs, boards=[CallBoard(clock=fake)])`.
