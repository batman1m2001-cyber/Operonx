# 1. Op types

An **op** is one step. You write ops, wire them inside a `@graph`, and run
the graph with `ExecOp`. Every example below is a complete script.

## `@op` — a Python function as an op

```python
import asyncio

from operonx import END, START, ExecOp, graph, op


@op
def add(a: int, b: int = 1) -> dict:
    return {"total": a + b}  # the returned dict's keys are the op's outputs


@op
async def double(total: int) -> dict:  # async def works the same way
    await asyncio.sleep(0)
    return {"doubled": total * 2}


@graph
def calc(a):
    s = add(a=a)  # inputs are keyword arguments: a Ref, a literal, or left to the default
    d = double(total=s["total"])  # op["key"] reads another op's output
    START >> s >> d >> END  # >> sets the order; `>> END` returns d's outputs


async def main():
    out = await ExecOp(calc, params={"a": None}).run(inputs={"a": 2})
    assert out["doubled"] == 6


asyncio.run(main())
```

- **Outputs:** return a dict literal. operonx reads its keys from the
  source, so the op must live in a `.py` file. Keys built at run time must
  be named where the op is used: `d = dyn(return_keys=["a", "b"])`.
- **`bound=`:** `def` runs inline (`"sync"`), `async def` runs as a task
  (`"io"`), and `bound="cpu"` sends a blocking `def` to a thread. Never put
  `bound="io"` on a `def`.
- **Calls are keyword-only.** A Ref may sit inside a list, tuple or dict
  argument (`texts=[q["text"], "fixed"]`): each Ref becomes an input of its
  own, named by its place (`texts[0]`), and the op gets the literal with the
  values in place.
- **Unit test an op** by calling it: `add(a=2)()` returns `{"total": 3}`.
- **`@transform`** (operonx 2) is the name for an op that only computes: no
  database, network, file, clock or unseeded randomness. It takes what `@op`
  takes but `door=`. `@op` stays, unchanged.

## Generator ops — streaming

A function that `yield`s is a streaming op: every yielded dict runs the
ops downstream of it once. See [control flow](03-control-flow.md#streaming).

```python
import asyncio

from operonx import END, START, ExecOp, graph, op


@op
def words(text: str):
    for w in text.split():
        yield {"word": w}


@op
def shout(word: str) -> dict:
    return {"loud": word.upper()}


@graph
def flow(text):
    w = words(text=text)
    s = shout(word=w["word"])
    START >> w >> s >> END


async def main():
    out = await ExecOp(flow, params={"text": None}).run(inputs={"text": "hi there"})
    assert out["loud"] == ["HI", "THERE"]  # one value per item: a list


asyncio.run(main())
```

**Transient ops:** `@op(transient=True)` on a high-rate generator (audio
frames, a long stream) frees each item once it is consumed, so memory stays
flat. A transient output may have only one consumer, cannot feed a
`PARENT.declare` cell, and cannot be `.collect()`ed.

**Stores:** the project's own data (a group of tables on one resource) is
declared once, in the module that holds the code touching it, and each function
there is one of its operations, a read or a write (below, "A store's
operations"). An op declares nothing: it calls an operation, and `operonx
extract` follows the calls from the op's function to the operations it reaches.
The studio's project picture draws a thread between a flow and a store from
that, which is how two flows that never call each other are seen to work
together.

Something outside the project (another company's API, a service you do not
own) is declared with `Outside`; `@binance.calls` marks a function that calls
it, and with an `http:` resource it makes `http` nodes (below, "An API
outside"):

```python
# src/binance/source.py
from operonx import Outside

binance = Outside("binance", "The exchange's API: balances and trades.")


@binance.calls
def fetch_balances() -> list[dict]: ...
```

A model in `resources.yaml` is already an outside thing and needs nothing more.

What `operonx lint` holds: SQL lives in a `store.py` or a marked function, and
the project opens no database connection of its own (C21); a function of a
`store.py` that other code calls and that holds SQL is marked, an operation
opens no connection, and its SQL names only its stores' tables (C22); a flow and a store do not share a name, since a store
is a noun (`ledger`) and a flow says what it does (`keep_ledger`) (C23). Only
calls made by name are followed: a function handed in as a value is not seen, so
mark the function that touches the store.

**A store's operations (operonx 2).** The resource says where, the `Store` says
what, the library opens. Give the `Store` its resource, its tables and, if the
library is to make them, its `schema=`: DDL safe to run twice (`create table if
not exists`), run once on a write connection at the first handle the resource's
backend opens, so a read on a new file finds its tables, empty. Each marked
function *is* an operation: its first parameter is the backend's handle, given
by the library (`sqlite`: a `sqlite3.Connection` with `sqlite3.Row` rows;
`postgres`: a psycopg connection, from a pool; `redis`: the redis-py client,
text replies, `cluster: true` for a cluster). In a `@graph` an operation is a
node of kind `store` with one output, `value`; anywhere else it runs at once. A
write runs in one database transaction, and is never retried unless it says
`idempotent=True`. An operation takes keywords only. A `Store` with no
`resource=` has no operations: `@X.reads` refuses it.

The location is only in the resources file (a relative `path:` is read from its
folder). It is looked up when a handle first opens, so a project whose tests
never open a store needs no `${PG_DSN}`; and again after the hub changed, so a
test points a store at its own file by registering the resource again
(`hub.register(StoreConfig(path=...), "store:main", persist=False)`).

```yaml file=stores.yaml
store:main:
  api_type: sqlite        # or postgres, with dsn: ${PG_DSN}
  path: data/state.db
```

```python
import asyncio

from operonx import END, START, ExecOp, ResourceHub, Store, graph

NOTES = Store(
    "notes",
    "What we were told.",
    resource="store:main",
    tables=["notes"],
    schema="create table if not exists notes (text text primary key);",
)


@NOTES.writes(idempotent=True)  # the same call twice is one change: it may be retried
def keep(db, text: str) -> int:
    db.execute("insert or ignore into notes values (?)", (text,))
    return db.execute("select count(*) from notes").fetchone()[0]


@NOTES.reads
def texts(db, like: str = "%") -> list:
    return [r["text"] for r in db.execute("select text from notes where text like ?", (like,))]


@graph
def remember(text):
    k = keep(text=text)  # a node of kind `store`, verb `write`, on store:main
    t = texts()
    START >> k >> t >> END


async def main():
    ResourceHub.set_instance(ResourceHub.from_yaml("stores.yaml"))
    out = await ExecOp(remember, params={"text": None}).run(inputs={"text": "milk"})
    assert out["value"] == ["milk"]
    assert texts(like="m%") == ["milk"]  # outside a graph it runs on a handle of its own


asyncio.run(main())
```

An operation may call another on the same resource, of its store or another,
with keywords (`keep(text=text)`): it runs on the caller's handle, in the same
transaction. Refused: a write called inside a read (a read's handle reads only),
and a plain `def` operation inside an `async def` one or the reverse (an `async
def` operation gets the backend's async handle). A plain `def` node runs in a
worker thread, never on the event loop. Do not call `executescript` in a write:
Python's `sqlite3` commits first, and the write is no longer one transaction.
A unique key that is taken fails with type `conflict`, a missing table
`not_found`, a lock not given in time `timeout`, a read that tries to write
`denied`, and a database that cannot be reached `transport`: at once for a
postgres host that refuses or a name that does not resolve, after `timeout`
for one that does not answer (guide 06,
"`op.on_error(handler)`"). `operonx extract` writes each store node's
`operation` (stores, name, verb, tables, parameters, return).

A read of several stores on one resource carries each one's mark:
`@LEDGER.reads` over `@PRICES.reads` over `def worth(db)` is one operation of
both, on one handle, and the picture draws a thread to each. The marks share
one verb, one `idempotent=` and one resource, or the definition is refused at
its line. Lint C22 warns when an operation's SQL names a table that none of its
stores lists in `tables=`.

A message that names a store's database takes it from `NOTES.where`: the file's
path for sqlite, `host:port/database` for postgres, `host:port,host:port/db` for
redis, never a user or a password. Nothing connects to give it.

A redis store has no transaction: a write is its commands, one by one or in a
pipeline, and one that fails halfway leaves what it sent. Write it so the same
call twice is one change (`SET`, `SADD`, `EXPIRE`) and declare it
`idempotent=True`, or it is never retried; `schema=` is refused.

**An API outside (operonx 2).** An `Outside` with an `http:` resource makes
`http` nodes, `HttpOp`: the resource holds the base URL, the headers every call
sends (a key from the environment as `${VAR}`) and a `rate_limit`; the call says
the method, the path (with `{name}` places filled from `params`), and how to
read the answer (`parse="json"`, `"text"`, `"bytes"`).

```yaml
http:binance:
  base_url: https://api.binance.com
  headers: {X-MBX-APIKEY: "${BINANCE_API_KEY}"}
```

A host whose TLS certificate the image cannot check (a private CA) takes
`verify_ssl: false`, on `http:` and on `speech:` as on `auth:`; unset, the
certificate is checked.

`http:` follows redirects (`follow_redirects: true`, the default; `false` gives
the 3xx as the answer). A loop or more than 20 hops fails with type `invalid`.
With `auth:` a redirect to another host is refused the same way, so a signed
query or a token is never re-sent to a host the resource does not name.

```python norun
BINANCE = Outside("binance", "The exchange's API.", resource="http:binance")


@graph
def spot(secret, now_ms):
    sign = signed(params={"omitZeroBalances": "true"}, secret=secret, now_ms=now_ms)  # a transform
    account = BINANCE.call(method="GET", path="/api/v3/account", query=sign["query"])
    START >> sign >> account >> END  # account gives status, body, headers
```

An API that takes a token it hands out itself names an `auth:` resource:
every call carries `Authorization: Bearer` with that token, fetched and
refreshed for you. A model's resource names it the same way, `api_key:
auth:<name>`.

```yaml
auth:databricks:
  api_type: oauth2          # or keycloak (keycloak: and oauth2: until 1.57, still read)
  token_url: https://workspace.cloud.databricks.com/oidc/v1/token
  client_id: ${DATABRICKS_CLIENT_ID}
  client_secret: ${DATABRICKS_CLIENT_SECRET}
http:workspace:
  base_url: https://workspace.cloud.databricks.com
  auth: auth:databricks
```

A status that is not success (2xx unless `ok=[...]` says more) fails with its
type: `denied` (401, 403), `not_found` (404), `limit` (429), `refused` (another
4xx), `transport` (5xx, or no answer), `timeout`; a body that does not parse is
`invalid`. A `GET` is retried by default on a timeout, a transport failure or a
rate limit; another method only when declared `idempotent=True`, and otherwise
never.

**A cache, a folder of bytes, a queue (operonx 2).** Each is a block on its own
resource, and the block says which verb it carries out.

```yaml file=data.yaml
cache:main:
  api_type: memory        # redis is to come
  ttl: 3600               # seconds a value lives unless the set says otherwise
blob:proofs:
  api_type: local         # s3 is to come
  root: data/proofs
queue:main:
  api_type: sqlite        # memory for one process; postgres and redis are to come
  path: data/queue.db
```

```python
import asyncio

from operonx import END, PARENT, START, ExecOp, ResourceHub, graph
from operonx.providers.ops.blob import BlobOp
from operonx.providers.ops.cache import CacheOp


@graph
def keep(name, photo):
    seen = CacheOp.of(resource="cache:main", verb="set", key=name, value=True)
    kept = BlobOp.of(resource="blob:proofs", verb="put", key=name, data=photo)
    START >> seen >> kept >> END  # kept gives a ref: {key, size, type}


@graph
def look(name):
    hit = CacheOp.of(resource="cache:main", verb="get", key=name)  # value and hit
    raw = BlobOp.of(resource="blob:proofs", verb="get", key=name)  # data: the bytes
    hit["hit"] >> PARENT["hit"]
    raw["data"] >> PARENT["data"]
    START >> hit >> raw >> END


async def main():
    ResourceHub.set_instance(ResourceHub.from_yaml("data.yaml"))
    await ExecOp(keep, params={"name": None, "photo": None}).run(
        inputs={"name": "a.png", "photo": b"\x89PNG"}
    )
    out = await ExecOp(look, params={"name": None}).run(inputs={"name": "a.png"})
    assert (out["hit"], out["data"]) == (True, b"\x89PNG")


asyncio.run(main())
```

A cache miss is not a failure (`hit` is `False`); a blob `get` of a key that is
not there is `not_found`, a key outside the folder `denied`. A `queue` hands work
from one graph to a job: `ORDERS.publish(message=...)` is the node that sends,
and `JobOp(..., items=ORDERS)` runs one item per message waiting when it starts.
A `key=` published twice fails with `conflict`.

```python norun
ORDERS = Queue("orders", "Orders paid and not yet packed.", resource="queue:main")


@graph
def take_order(order: dict):
    sent = ORDERS.publish(message=order, key=order["id"])
    START >> sent >> END


@operon
def shop():
    ServiceOp("orders_in", http("POST", "/orders"), graph=take_order)
    JobOp("pack", graph=pack_one, items=ORDERS, input="order")
```

**A board: what the blocks of one run share.** A call bot's clock changes while
the run goes on, and a block that is speaking must see it at once. Write a class
with typed fields and mark it `@board`; a block asks for it by the type of a
parameter. It is not wired: the run makes one, and drops it when it ends.

```python
import asyncio
from dataclasses import dataclass

from operonx import END, PARENT, START, ExecOp, board, graph, op


@dataclass
class Clock:
    turns: int = 0


@board
class CallBoard:
    """One phone call."""

    clock: Clock  # made with no arguments
    keys: list = []  # a fresh list for each run


@op
def next_turn(board: CallBoard) -> dict:
    board.clock.turns += 1
    return {"turn": board.clock.turns}


@op
def say(text: str, board: CallBoard) -> dict:
    return {"said": f"{board.clock.turns}: {text}"}


@graph
def turn(text):
    n = next_turn()
    s = say(text=text)
    s["said"] >> PARENT["said"]
    START >> n >> s >> END


engine = ExecOp(turn, params={"text": None})
out = asyncio.run(engine.run(inputs={"text": "hello"}))
assert out["said"] == "1: hello"  # the next run starts again from 0

mine = CallBoard(clock=Clock(turns=9))  # a test gives the run its own
out = asyncio.run(engine.run(inputs={"text": "hello"}, boards=[mine]))
assert out["said"] == "10: hello"
```

- `@op`, `@trigger` and `@reply` take boards, as many as they name. A
  `@transform` and a `@check` do not: they answer from their inputs alone.
- A field the class does not declare raises (`board.clok = 1`). A type that needs
  arguments takes a default: `field(default_factory=...)`.
- A block with a board is never memoised, and retried only when it says `retry=`
  itself: a second try would change the board twice.
- A graph with a board takes no `journal=`: a resumed run would start with an
  empty one.
- Where each value goes: [Cells, boards and the run](03-control-flow.md#cells-boards-and-the-run).

**A step that reads the step before it.** A report reads the record the score
job left; the read is a block, so the picture shows the thread. `runs:<job>` is
a resource: the project gives each of its jobs one, its record folder (`[jobs]
dir`), so the graph names only the job. Outside a project, declare it in
`resources.yaml` (`runs:score: {dir: ...}`); the input `record_dir` overrides
both.

```python norun
from operonx.app.jobs import RunsOp


@graph
def report():
    scored = RunsOp.of(resource="runs:score")  # run_id= for one run
    said = summarize(run=scored["run"])  # a JobRun: the last run, or None
    START >> scored >> said >> END
```

`verb="runs"` lists the job's runs instead, newest first: `runs` (each
`{run_id, status, started}`) and `ids`, filtered by `limit`, `before` (a run
id), `having` (a key in the run's files) and `status`; none yet is empty lists.

**Speech, OCR, telling someone (operonx 2).** Each is a block on its own
resource. `speech` has three verbs: `stt` (`audio` → `text`, `segments`, and the
model's `embedding` when it gives one), `tts` (`text` → `audio`) and `vad` (a
stream of `frame`s → one item for each utterance: `utterance`, `start`, `end`, in
ms). Audio is 16-bit PCM, mono.

```yaml file=speech.yaml
speech:stt:
  api_type: kserve          # a KServe v2 model, binary tensors; openai: /audio/transcriptions
  base_url: ${STT_URL}
  model: fastconformer_asr
  headers: {x-api-key: ${STT_API_KEY}}
speech:vad:
  api_type: onnx            # a Silero model, in the process (operonx[onnx])
  model_path: models/silero_vad.onnx
ocr:receipts:
  api_type: fake            # http is to come
notify:ops:
  on: http:chat             # or queue:<name>
  path: /hooks/ops
  template: {text: "Order {order_id} is {status}"}
  key: "order-{order_id}"   # optional: the same message twice is one
```

```python norun
from operonx.providers.ops.notify import NotifyOp
from operonx.providers.ops.ocr import OcrOp
from operonx.providers.ops.speech import SpeechOp
from operonx.providers.speech import VadState


@board
class Stream:
    """One audio stream."""

    vad: VadState


@graph
def listen(frame: bytes):
    # hot (one block for each packet): its state is on the board, not in the op
    turn = SpeechOp.of(resource="speech:vad", verb="vad", board=Stream, frame=frame, transient=True)
    heard = SpeechOp.of(resource="speech:stt", verb="stt", audio=turn["utterance"])
    START >> turn >> heard >> END


@graph
def paid(order: dict, photo: bytes):
    read = OcrOp.of(resource="ocr:receipts", image=photo)  # text, blocks (text and box)
    told = NotifyOp.of(resource="notify:ops", data=order)  # sent, id
    START >> read >> told >> END
```

Each fails with `timeout`, `transport`, `invalid` (audio or an image the backend
does not take) and what an HTTP status says. A `notify` fails as the kind it
stands on; it is retried three times when its resource sets a `key`, and never
when it sets none. Neither `tts` nor `vad` is memoised.

**A rule on text: `guardrail` (operonx 2).** A `guard:` resource holds rules;
`GuardrailOp` judges one text by them and says `ok`, and `reason` when not.
The rules are resource guards (`ResourceHub.guard`), added on the resource's
key; each reads the text as `args[0]` and raises `PermissionError` to say no.

```yaml
guard:memory: {}            # rules that ask nothing outside
guard:outbound:
  on: llm:moderator         # rules that ask a model (shown on the picture)
```

```python norun
import re

from operonx.core.registry import ResourceHub
from operonx.providers.ops.guardrail import GuardrailOp


def no_numbers(key, method, args, kwargs):
    if re.search(r"\d{3,}", args[0]):
        raise PermissionError("no amount or account number is kept")


ResourceHub.guard("guard:memory", no_numbers)


@graph
def keep_if_allowed(candidate: str):
    judged = GuardrailOp.of(resource="guard:memory", text=candidate)  # ok, reason, text
    routed = if_(judged["ok"] == True, kept).else_(refused)  # noqa: E712
    START >> judged >> routed >> END
```

A no is an answer, not a failure: `ok` is false and the run goes on. Any other
exception a rule raises fails the block as what it stands on (a model that
times out is `timeout`). Nothing rewrites the text: `text` goes out as it came
in.

## `@graph` — a graph, and a graph inside a graph

A `@graph` function wires ops. Its parameters are the graph's inputs, and
calling it inside another graph makes it a sub-graph op.

```python
import asyncio

from operonx import END, START, ExecOp, graph, op


@op
def double(x: int) -> dict:
    return {"result": x * 2}


@op
def label(value: int) -> dict:
    return {"text": f"= {value}"}


@graph
def inner(x):
    d = double(x=x)  # `x` already is PARENT["x"] here: use the parameter
    START >> d >> END


@graph
def outer(n):
    sub = inner(x=n)  # a graph used as an op; its outputs are sub["..."]
    t = label(value=sub["result"])
    START >> sub >> t >> END


async def main():
    engine = ExecOp(outer, params={"n": None})  # None: `n` is a runtime input
    assert (await engine.run(inputs={"n": 5}))["text"] == "= 10"
    fixed = ExecOp(outer, params={"n": 7})  # a value: baked in at build time
    assert (await fixed.run(inputs={}))["text"] == "= 14"


asyncio.run(main())
```

- A graph parameter becomes a runtime input only when you pass `None`
  (or a Ref) for it in `params=`. Omitting it raises `TypeError`.
- **Use a parameter by its name.** Inside the body a runtime-input
  parameter already is `PARENT["x"]`, so `double(x=x)` is the whole of it;
  `double(x=PARENT["x"])` beside a parameter `x` says the same thing twice.
  Keep `PARENT[...]` for what the graph does not declare: a loop cell
  (`PARENT.declare`) or a write-back (`op["n"] >> PARENT["n"]`).
- A `JobOp` given a `@graph` builds it with every parameter as a runtime
  input (`params={name: None}`), so a default in the signature never
  applies there. Give the value in `JobOp(inputs=...)`.
- **Build parameters reach an entry.** A job takes
  `graph=ExecOp(g, params={"item": None, "redis": True})` and keeps the
  project's trace, retry and journal for what the `ExecOp` does not set
  itself; a service binds them with `variants={"main": {"redis": True}}`.
  A plain Python `if redis:` in the graph's body then picks its shape when
  it is built (lint C10 and B6 pass it; a runtime input there is a Ref and
  refuses a truth value). Write `if not redis:`, never `if redis is False:`
  (C10 refuses `is` / `is not` on a parameter: never true of a runtime input).
  The picture of a door with `variants` builds a parameter they bind with the
  default of the graph's signature, so give it the value the picture shows;
  without a default, an `if` on it fails the extract.
- `run()` returns the outputs of the ops wired `>> END`, plus `"$state"`,
  plus `"$errors"` when an op raised. A key that got several values
  (streaming, loops) holds a list.
- The graph takes the name of the variable its engine is assigned to
  (`engine` above), else its function's name (`outer`). An op takes the
  name of its variable (`d = double(...)` is `d`). Do not write `name=` by
  habit: only when other code reads the name (see
  [names](04-gotchas.md#names-come-from-variables)).

## `LLMOp` — a model call

Models are resources: declare them in `resources.yaml`, refer to them by
name.

```yaml file=resources.yaml
llm:assistant:
  api_type: openai          # openai | azure | vllm | gemini | anthropic
  api_key: ${LLM_API_KEY}
  base_url: ${LLM_BASE_URL}
  model: gpt-4o-mini
```

```python
import asyncio

import operonx
from operonx import END, START, ExecOp, graph
from operonx.providers.ops import LLMOp


@graph
def answer(question):
    llm = LLMOp.of(
        resource="assistant",  # the key without "llm:"
        prompt={"system": "Answer in one line.", "user": "{question}"},
        question=question,  # every other keyword fills the template
    )
    START >> llm >> END


@graph
def classify(message):
    llm = LLMOp.of(
        resource="assistant",
        prompt="Give the intent of: {message}. Reply as <intent>...</intent>",
        fields=["intent: str"],  # parsed into its own output
        message=message,
    )
    START >> llm >> END


async def main():
    operonx.bootstrap(resources="resources.yaml")  # before any ExecOp() that uses a model
    out = await ExecOp(answer, params={"question": None}).run(inputs={"question": "Hello?"})
    assert out["content"]  # also: usage, cost_usd, finish_reason, model_used
    out = await ExecOp(classify, params={"message": None}).run(
        inputs={"message": "I want my money back"}
    )
    assert out["intent"] == "refund"  # a reply that does not parse fails the op


asyncio.run(main())
```

- `prompt` is a string (one user message) or `{"system": ..., "user": ...}`
  with `{placeholders}`; `messages=[...]` passes a ready message list.
- `stream=True` makes it a streaming op that yields `content` deltas
  (to a client as server-sent events: `egress(item=s["content"])` on an
  `http(..., sse=True)` door, [composition](02-composition.md#doors-for-streams)).
  The last frame has `final=True`, an empty `content` and the whole
  answer in `full_content`, so joining every frame's `content` gives the
  answer once. Read `full_content` for the whole text, streamed or not.
- Name template variables after what they hold (`question`, `message`).
  Never `{user}`, `{temperature}` and the like: those are model settings,
  and such a placeholder raises `PromptError` when the op is built.
- `fields=` types are checked, not guessed: `int` from `"2.5"` or `bool`
  from `"maybe"` (it takes true/false/yes/no/1/0) sets `error`, and
  `max_retries=N` asks the model again. A `list` field is a list even
  with one item. The JSON parser reads the first fenced block, or the
  first `{...}` in the text, so prose around the answer is fine.
- `validators=` takes literal values. A Ref there raises `TypeError`;
  check values that arrive at run time in an op after the LLM.
- `usage` sums every answer the call got back (a re-ask, a refused primary
  before its fallback, an empty answer retried), with `requests` saying how
  many; `cost_usd` prices them, each at its own resource's rates, and is
  `None` unless the resource sets `cost_per_input_token` or
  `cost_per_output_token`. Cache reads and writes are priced by
  `cost_per_cached_token` and `cost_per_cache_write_token` (unset: the input
  rate). A job's record totals them: `JobRun.usage`, `JobRun.cost_usd`.
- `tool_calls` is a list of `{"id", "name", "args"}` whichever provider
  answered; `args` is a dict, or the model's text when it is not a JSON
  object. Put them back in an assistant message as they are.
- An `llm:` resource takes `timeout:` (seconds for each network wait of a
  request; without it a silent gateway holds a call for 120 s) and
  `structured_output: native | tool | prompted` (how the layer above asks
  it for schema-shaped answers; default `prompted`), and `tool_calling:
  api | schema | none` (how it carries tool calls: `tools=`, inside a
  json_schema for an endpoint without tool calling, or not at all; default
  `api`; `schema` needs `structured_output: native`).
- **Tests need no model:** `api_type: fake` answers from a `script:` of
  turns, in order (the last repeats) — a string, `{tool_calls: [{name:
  lookup, args: {id: 7}}]}`, `{status: 429}` (raises the SDK's error),
  `{delay: 0.5, text: ...}`, `{echo: "Echo: "}` (the last user message
  back). No network; `hub.get("llm:<key>").calls` holds what it was sent.
  One test scripts its own turns for a `with` block, whatever `conftest.py`
  installed: `with operonx.testing.fake_model({"status": 503}, "ok",
  retry={"max_attempts": 3}) as model:` (`key="llm:assistant"` by default;
  other keywords are the resource's own, `chunk_size=` too); the old model
  is back after the block.

## Prompts — objects in `prompts/`, asked for by name

A prompt that matters is an object in the project's `prompts/`, with an id
(`pr_` and 8 hex digits) that stays when it is renamed. Two kinds:

- **text** — `prompts/<name>.md`, the text as the model gets it. `{{x}}` is
  data, filled in; any other brace is text (the JSON a prompt shows needs no
  escaping). Front matter (`---` … `---`) holds `id` and `description`.
- **composite** — `prompts/<name>.yaml`, links to other objects. `kind: chat`
  has `system:` and `user:`; `kind: text` (the default) has `parts:`. A part
  is one of:
  - `use: <name>` (or the bare name) — that object;
  - `pick: <var>` + `cases: {<value>: <name>}` + `else: <name> | none` — one
    object, chosen by a value (no `else`: a value with no case raises);
  - `when: <var>` + `use: <name>` — that object when the value is true;
  - `var: <x>` — data, as given;
  - `text: "…"` — literal text, kept as written.

  Parts are joined with `join:` (default a blank line); a part that renders
  empty drops out, with its join.

```python
import asyncio
from pathlib import Path

from operonx import END, START, ExecOp, graph
from operonx.prompts import prompt
from operonx.providers.ops import LLMOp
from operonx.testing import fake_model

Path("prompts/billing").mkdir(parents=True, exist_ok=True)
Path("prompts/guard.md").write_text('Reply with JSON only: {"intent": "..."}\n')
Path("prompts/billing/rules.md").write_text("Refunds within {{days}} days.\n")
Path("prompts/intake.yaml").write_text(
    """\
kind: chat
system:
  - text: You help {{customer}}.
  - pick: team
    cases: {billing: billing/rules}
    else: none
  - guard
user:
  - var: message
"""
)


@graph
def intake(customer, team, days, message):
    llm = LLMOp.of(
        resource="assistant",
        prompt=prompt("intake"),
        customer=customer,
        team=team,
        days=days,
        message=message,
    )
    START >> llm >> END


async def main():
    params = {"customer": None, "team": None, "days": None, "message": None}
    handle = ExecOp(intake, params=params).start(
        {
            "customer": "Lan",
            "team": "billing",
            "days": 30,
            "message": "money back please",
        }
    )
    await handle.result()
    return handle.trace.nodes


with fake_model('{"intent": "refund"}') as model:
    nodes = asyncio.run(main())

sent = model.calls[0]
sent = sent.get("messages", sent) if isinstance(sent, dict) else sent
assert sent[0]["content"].startswith("You help {{customer}}.\n\nRefunds within 30 days.")
row = next(n for n in nodes if n.op_name == "llm")
# the run says which objects, which versions, and what the pick chose
assert [r["name"] for r in row.attrs["prompts"]] == ["intake", "billing/rules", "guard"]
```

- `prompt("name")` is read when the graph is built: a name the project does
  not have, a link to one, or a malformed composite raises there (so
  `operonx check` and `operonx lint` catch it). A composite given to
  `prompt=` is rendered from the op's values; `prompt("intake")["system"]` is
  one role of it, and `.render(**data)` renders it yourself (a chat gives
  `.system`, `.user`, `.messages`).
- A `text:` part is literal: `{{customer}}` in it stays as written. Data goes
  in through `var:` or a text object's `{{x}}`.
- **A variable is data, never a prompt.** Which text goes in is a link —
  `use`, `pick`, `when` — so the run row and `operonx prompt show` can say
  it. A prompt given as a composite's value raises `TypeError`.
- `operonx prompt show intake` prints a composite's tree (every case of every
  pick) and the variables it needs; `list` shows each object's kind and id;
  `mv OLD NEW` renames an object and rewrites every link to it (published
  versions included), keeping its id.
- **Versions and labels.** `operonx prompt publish intake --label
  production` gives the object an id if it has none, freezes the working
  text as the next number (`prompts/.versions/intake/1.yaml`) and points the
  label at it (`prompts/labels.toml`). A composite's links are loaded at the
  same label. A process serves the label in `OPERONX_PROMPT_LABEL` (default
  `production`); an object without that label is served from its working
  text. Roll back by moving the label: `operonx prompt label intake
  production 1`. Also `diff`, `log`. Labels are read when the graph is
  built: a moved label takes a restart. Commit `prompts/` — the history is
  the repository's. To try one version while every other prompt keeps its
  label: `OPERONX_PROMPT_PINS="classifier=4"` (comma-separated; a
  composite's links are pinned by their own names).
- **A service that runs from an older build.** Set a prompt store — a
  Postgres address, as a setting of the project:
  `[prompts]` `store = "${PROMPT_STORE_DSN}"` in `operonx.toml`, the address in
  the environment or `.env`. `operonx prompt publish` / `label` then also copy
  the versions (with their id and kind) and labels there (`operonx prompt
  push` copies all of them, `operonx prompt store` shows what it serves), and
  `prompt("name")` in a process with the store set gives what the store's
  label points at — a version published after the image was built included.
  One way only: the files are where a prompt is written; a store that cannot
  be reached serves the files. A process re-reads the store every 15 s in the
  background (`OPERONX_PROMPT_STORE_EVERY`); code that builds its prompts once
  compares `operonx.prompt_store.generation()` and builds them again when it
  went up.
- Every run row of that op carries `attrs.prompts` — `[{part, name, id,
  version, label, hash}]`, each object it linked (`version` is `None` for the
  working text; `hash` is of the text) — and, for a composite,
  `attrs.prompt_tree`: the objects as linked, and the value each `pick` and
  `when` was given.
- **A prompt object is not a string.** `str(prompt("x"))` is its text as
  written; `LLMOp(prompt=…)`, `.render(**data)` and `.fill(data)` fill its
  `{{x}}` and leave every other brace as written. `{{> other}}` inside a text
  object does not load — link the two from a composite.
- `operonx lint` (C19): an object that does not load and a prompt given as a
  value to `.render(...)` are errors; `<<x>>` and single-brace `{x}` left in
  a text object, text built with `.format` / `.replace` on a prompt, and
  prose written into `LLMOp(prompt="…")` in the code are warnings.

## Agents — a model that calls tools

Agents are the **operonx-agents** package: an `Agent` spec, `Runner`, and
`AgentOp.of(agent=..., input=...)` for a step of a graph — see the
operonx-agents guide (`.operonx/guide/agents/` once it is installed). The older built-in `operonx.agents`
(`build_react_agent`, `@tool(schema=...)`) was removed in 1.16;
`MIGRATION.md` maps it to the new API.

## Flow ops

- **`if_` / `.else_()`** — branching; see [control flow](03-control-flow.md#ifelse).
- **`EmitOp(payload=ref, channel="progress")`** sends a side event to
  `engine.stream(inputs, mode="custom")` without changing the data flow.
- **`InterruptOp(payload=ref, timeout=0)`** pauses for a human answer.
  `engine.stream(inputs, mode="interrupts")` yields an `InterruptEvent`
  when it pauses (`mode="updates"` yields it among the updates); answer
  with `event.resume(value)`, and the op outputs `response=value`.

```python
import asyncio

from operonx import END, START, EmitOp, ExecOp, graph, op


@op
def work(n: int) -> dict:
    return {"value": n * 2, "note": f"doubled {n}"}


@graph
def progress(n):
    w = work(n=n)
    say = EmitOp(payload=w["note"], channel="progress")
    START >> w >> END
    w >> say >> END  # a side branch; it must reach END too


async def main():
    engine = ExecOp(progress, params={"n": None})
    seen = [e.payload async for e in engine.stream({"n": 4}, mode="custom", channels=["progress"])]
    assert seen == ["doubled 4"]


asyncio.run(main())
```

```python
import asyncio

from operonx import END, START, InterruptOp, ExecOp, graph, op


@op
def plan(x: int) -> dict:
    return {"plan": f"delete {x} rows"}


@op
def execute(plan: str, approved: str = None) -> dict:
    return {"done": plan if approved == "yes" else "skipped"}


@graph
def guarded(x):
    p = plan(x=x)
    ask = InterruptOp(payload=p["plan"])
    ex = execute(plan=p["plan"], approved=ask["response"])
    START >> p >> ask >> ex >> END


async def main():
    engine = ExecOp(guarded, params={"x": None})
    async for event in engine.stream({"x": 3}, mode="interrupts"):
        assert event.payload == "delete 3 rows"
        assert event.resume("yes")  # False if the op was no longer waiting


asyncio.run(main())
```

## Retrieval ops

All take `resource=` (a `resources.yaml` key) and are built with `.of(...)`:

| Op | Inputs | Outputs |
|---|---|---|
| `EmbeddingOp` | `texts` | `embeddings` |
| `RerankOp` | `query`, `documents`, `top_k`, `threshold` | `reranks` |
| `VectorSearchOp` | `query_vector`, `top_k`, `filter`, `collection` | `ids`, `scores`, `metadata`, `empty_index` |
| `VectorUpsertOp` | `ids`, `vectors`, `metadata`, `collection` | `upserted` |
| `VectorDeleteOp` | `ids` or `filter`, `collection` | `deleted` |
| `DocFetchOp` | `ids`, `collection`, `fields` | `rows`, `missing` |

Import them from `operonx.providers.ops`. A vector store is an index
derived from your store of record: write to it when a document arrives,
delete from it when one goes.

```yaml file=resources.yaml
vector:docs:                # vector_store: until 1.57, still read
  api_type: faiss   # in memory, no server; pgvector and qdrant take the same ops
  metric: ip
  dim: 3
```

```python
import asyncio

import operonx
from operonx import END, START, ExecOp, graph
from operonx.providers.ops import VectorDeleteOp, VectorSearchOp, VectorUpsertOp


@graph
def sync(ids, vectors, removed, query):
    write = VectorUpsertOp.of(resource="docs", ids=ids, vectors=vectors)
    drop = VectorDeleteOp.of(resource="docs", ids=removed)
    hits = VectorSearchOp.of(resource="docs", query_vector=query, top_k=2)
    START >> write >> drop >> hits >> END


async def main():
    operonx.bootstrap(resources="resources.yaml")
    params = {"ids": None, "vectors": None, "removed": None, "query": None}
    out = await ExecOp(sync, params=params).run(
        inputs={
            "ids": [1, 2, 3],
            "vectors": [[1, 0, 0], [0.9, 0.1, 0], [0, 1, 0]],
            "removed": [2],
            "query": [1, 0, 0],
        }
    )
    assert out["ids"] == [1, 3]  # 2 was deleted
    assert out["empty_index"] is False


asyncio.run(main())
```

- `VectorDeleteOp` takes `ids=` **or** `filter=`. Neither, both, or an
  empty filter raise: none of them means "delete everything". `ids=[]`
  deletes nothing, and a missing id is not an error.
- `deleted` is `None` on Qdrant, which does not report a count.
- A search on an index that holds no vectors logs a WARNING and sets
  `empty_index`; under a `filter`, no hits is just the answer.

## Decisions — `DecisionOp`

`DecisionOp` (kind `decide`) asks a `decide:` resource (`decision:` until 1.57,
still read) typed questions about a state and
gets probabilities back, all questions in one request, with no text
generated. The backend is TypeSafe's Jev, reached directly or through
OpenRouter. The questions use Jev's own wire format: name → `{type,
instructions, criteria}`, where `type` is `noul` (a yes/no probability),
`choice`, `score` or `box`.

```yaml file=resources.yaml
decide:jev:
  api_type: fake            # openrouter | typesafe for the real thing:
  script:                   #   api_key: ${OPENROUTER_API_KEY}
    - {refund: {noul: 0.93}, tone: {choice: angry}}   #   model: typesafe/jev-1.14
```

```python
import asyncio

import operonx
from operonx import END, START, ExecOp, graph, op
from operonx.providers.decisions import verdict
from operonx.providers.ops import DecisionOp

QUESTIONS = {
    "refund": {"type": "noul", "instructions": "The customer asks for a refund."},
    "tone": {
        "type": "choice",
        "instructions": "The customer's tone.",
        "criteria": {"calm": None, "angry": None},
    },
}


@op
def route(answers: dict):
    # True / False / None: None is "not sure", its own outcome
    return {"refund": verdict(answers["refund"], at=0.7)}


@graph
def triage(message):
    ask = DecisionOp.of(resource="jev", state=message, questions=QUESTIONS)
    pick = route(answers=ask["answers"])
    START >> ask >> pick >> END


async def main():
    operonx.bootstrap(resources="resources.yaml")
    out = await ExecOp(triage, params={"message": None}).run(inputs={"message": "Money back, now!"})
    assert out["refund"] is True


asyncio.run(main())
```

- Outputs: `answers` (name → the server's answer, with `confidence`
  added to a noul), `usage`, `cost_usd`, `model_used`. The run row counts
  the call as a priced model call.
- `state` may be a string, a dict or a list. A dict is sent as JSON, and
  Jev reads structure well.
- Keep thresholds in an `@op` (`verdict`), not in `if_()`.
- Context: TypeSafe direct takes 64k tokens, or 262k with
  `long_context: true`. OpenRouter takes up to 262k as it is. A request over
  the limit is split by question and merged, unless you set
  `split_on_overflow: false`.
- 429 and 5xx are retried by the resource (`retry:`). A 4xx raises
  `DecisionError` with the server's message. Where a failed decision must
  not fail the run (a model asked in shadow), route it: `ask.on_error(handler)`
  (page 6).
- A Jev model served on your own network: `api_type: run` with `base_url:`
  the endpoint's whole URL (`https://jev.internal/api/run`). The request is
  wrapped as `{model, request: {state, questions}}` and the answer read from
  its envelope; a non-200 `status` or a `problem` there raises, and a 429 or
  5xx in it is retried. A host that takes the System One body at another
  path: `api_type: typesafe` with your `base_url:` and `path: /decisions`.
  Off TypeSafe's and OpenRouter's own hosts `api_key` is optional.
- It fails with `timeout`, `transport`, `invalid` (a reply that is not an
  answer to the questions) and what a status says (`limit`, `denied`...).
- An llm in a graph and a decide block in its place: choose by a build
  parameter (`ExecOp(graph, params={"jev": "decide:jev"})` and `if jev:` in
  the graph), not by config read in the graph's body.
- A classifier of your own in an ONNX file is a `decide:` resource too, with
  `api_type: onnx` (`model_path`, `meta`, `outputs`, `activation: none |
  sigmoid`, `threshold`, `threads`; paths from the resources file's folder),
  run by the verb `classify`:
  `DecisionOp.of(resource="decide:prefilter", verb="classify", input=features)`.
  `input` is name → array (or one array for a one-input model), each cast
  to the dtype the model declares; out come `scores` (output name → list),
  `score` (the first output when it holds one value), `label`
  (`score >= threshold`) and `meta` (the `meta:` file's numbers). The other
  verb on a resource is refused at warmup. An input the model does not
  take fails with `invalid`; a missing file with `not_found`.

## Doors — how a served graph meets its caller

A served graph's parameters are what the caller sends and its outputs are
the reply — no door needed. A run that handles many items (a call, a
socket) reads them with `ingress()`, which yields each item a client sends,
and answers with `egress(item=...)`. Either shape runs unchanged as a web
service and as a job; see [composition](02-composition.md).

In operonx 2 a door is of kind `trigger` (what takes items in) or `reply` (what
answers). A project writes its own only for a hot block on the caller's
connection, one that runs for every packet: `@trigger(transient=True)` and
`@reply` are the names of `@op(door="ingress")` and `@op(door="egress")`,
which still work.
