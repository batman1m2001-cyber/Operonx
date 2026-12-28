# write a command-line program

`python tool.py <command> --option ...`, one run per command, an exit status at the end.

1. [easy] `operonx.toml` holds `[project]` and `name = "..."`, no `app`: no `@operon` until
   there is a service or a job. The file the command line names stays at the root and
   ends in `if __name__ == "__main__":`; it may `print` its result (lint C16, C8).
2. [easy] It holds argparse and the exit status. Each command runs one graph:
   `await ExecOp(g, params={...}, errors="raise").run(inputs=...)`; an error out of it is
   the failed exit status. A batch (many items, in parallel, resumable): a `JobOp` made
   in `main` and `job.run_sync()` (`operonx know add a job over a list`).
3. [easy] Every outside thing and every number that tunes it in `resources.yaml`, from
   the environment: `base_url: ${QC_EMBED_URL:${QC_MODEL_URL:http://127.0.0.1:8765}}`,
   `timeout: ${QC_TIMEOUT:30}`, `retry:` with `max_attempts: ${QC_ATTEMPTS:3}`. Never
   `os.environ` in code. `bootstrap()` after argparse loads it (and `./.env`); list each
   name in `.env.example`. `operonx know resource embed:vllm`: every field. An `llm:` or
   `embed:` resource needs the providers extra: `uv add "operonx[providers]"` first.
4. [easy] A store at a path given as an option: register it again after `bootstrap()`
   (below). SQL in `src/<feature>/store.py`; `operonx know store`.
5. [easy] Rebuilding a store as a whole, the old one kept if anything fails:
   `@X.writes(replace=True)` (`operonx know add a store and its operations`). A store with
   `schema=` makes its tables in any file it opens: to check a file someone gave, leave
   `schema=` out and make the tables in the write.
6. [easy] Messages go to `LOGGER` (`from operonx.core.loggings import LOGGER`).
7. [easy] `operonx check` after every wiring change: lint, the tests, and every graph the
   program defines built (its entry file imported, its `__main__` not run; and `src/`).
   Each wiring error is one line, `path:line: graph <name>: what is wrong, and the fix`:
   found there, not by a batch run.

```toml file=operonx.toml
[project]
name = "notes"
```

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
        print(f"add failed: {e}", file=sys.stderr)
        return 2
    print(json.dumps({"count": out["value"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

```python
from notes import main

assert main(["add", "--db", "out/n.db", "--text", "milk"]) == 0
```

<!-- also: cli, command line, argparse, script, bootstrap, ExecOp, exit status, settings, environment, environment variable, env, os.environ, C16 -->
