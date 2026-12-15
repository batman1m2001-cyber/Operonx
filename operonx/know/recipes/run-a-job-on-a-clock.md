# run a job on a clock

A clock belongs to a job, never to a `ServiceOp`.

1. [easy] Write the job as for a list (`operonx know add a job over a list`).
2. [easy] Add the clock: `JobOp(..., schedule=schedule(every="5m"))` or
   `schedule(at="07:00")`. `from operonx.app import schedule`.
3. [easy] `port=PORT` on the schedule runs the clock on the routes' server.
4. [easy] It runs inside `operonx serve`. A run still going when the clock ticks is
   skipped; a failed run does not stop the clock.
5. [hard] Items that change each tick: give `items=` a function; it is called on every run.
6. [easy] Try it once by hand first: `operonx run NAME`.
