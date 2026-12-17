# write a command-line program

`python tool.py <command> --option ...`, one run per command, an exit status at the end.
No `@operon`, `operonx.toml` or job is needed until there is a service or a job.

1. [easy] The file the command line names holds only argparse and the exit status. Each
   command runs one graph: `await ExecOp(g, params={...}, errors="raise").run(inputs=...)`,
   and an error out of it is the failed exit status. Many calls (a list cut in pieces):
   one `asyncio.run` of an `async def` that awaits the same `ExecOp` in a loop.
2. [easy] Every outside thing in `resources.yaml`, its settings from the environment
   there: `${QC_EMBED_URL:${QC_MODEL_URL:http://127.0.0.1:8765}}`, `${QC_API_KEY:}`.
   `bootstrap()` after argparse loads it (and `./.env`); list each name in `.env.example`.
3. [easy] Numbers that tune a block (attempts, waits, seconds) are read once in
   `src/_shared/config.py` (the only place that reads the environment) and given to
   `Retry(...)` and `Timeout(...)` on the block: a `retry:` table takes no `${VAR}`.
4. [easy] A store at a path given as an option: register it again after `bootstrap()`
   (below). SQL in `src/<feature>/store.py`; `operonx know store`.
5. [hard] Replacing a store as a whole, the old one kept if anything fails: write the new
   one at a temporary path in the same folder, then `os.replace(tmp, path)`. A store with
   `schema=` makes its tables in any file it opens: to check a file someone gave, leave
   `schema=` out and make the tables in the write.
6. [easy] What the command prints as its result: `print(...)  # operonx: allow[C8]`;
   messages go to `LOGGER` (`from operonx.core.loggings import LOGGER`).
7. [easy] Check with `operonx lint` (`operonx check` needs an `operonx.toml` and an app,
   which this has not). A root file the requirements fix (C16) stays where it is.

```yaml file=resources.yaml
store:main:
  api_type: sqlite
  path: data/notes.db
```

```python file=src/notes/store.py
from operonx import Store

NOTES = Store("notes", "What we were told.", resource="store:main", tables=["notes"],
              schema="create table if not exists notes (text text primary key);")


@NOTES.writes(idempotent=True)
def keep(db, text: str) -> int:
    db.execute("insert or ignore into notes values (?)", (text,))
    return db.execute("select count(*) from notes").fetchone()[0]
```

```python file=notes.py
import argparse
import asyncio
import json
import sys

from operonx import END, START, ExecOp, bootstrap, graph
from operonx.providers.stores import StoreConfig
from src.notes.store import keep


@graph
def add(text):
    k = keep(text=text)
    START >> k >> END


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="notes.py")
    sub = ap.add_subparsers(dest="command", required=True)
    a = sub.add_parser("add")
    a.add_argument("--db", required=True)
    a.add_argument("--text", required=True)
    args = ap.parse_args(argv)
    hub = bootstrap()  # ./resources.yaml, ./.env
    hub.register(StoreConfig(path=args.db), "store:main", persist=False)  # the option wins
    run = ExecOp(add, params={"text": None}, errors="raise")
    try:
        out = asyncio.run(run.run(inputs={"text": args.text}))
    except Exception as e:  # a block failed for good
        print(f"add failed: {e}", file=sys.stderr)  # operonx: allow[C8]
        return 2
    print(json.dumps({"count": out["value"]}))  # operonx: allow[C8]
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

```python
from notes import main

assert main(["add", "--db", "out/n.db", "--text", "milk"]) == 0
```

<!-- also: cli, command line, argparse, script, bootstrap, ExecOp, exit status, settings, environment, env, os.replace -->
