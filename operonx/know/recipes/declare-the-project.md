# declare the project

The project is one tree: `@operon` > entries (`ServiceOp`, `JobOp`) > graphs. A zone is
an `@operon` called inside another.

1. [easy] In one module (`main.py`), write `@operon def shop():` and make each entry
   inside it: `ServiceOp(...)`, `JobOp(...)`.
2. [easy] Point `operonx.toml` at it: `[project] app = "main:shop"`.
3. [easy] A part of the project with its own entries: another `@operon` (`reports`),
   called inside the root: `reports()`. Its entries are `reports/<name>`.
4. [hard] Only entries go in an `@operon`: no `>>`, no block or graph called directly.
   Two entries never share a name, in any zone.
5. [easy] Check it: `operonx run --list` and `operonx serve --list`, or in Python:

```toml file=operonx.toml
[project]
name = "shop"
app = "main:shop"
```

```python file=main.py
from operonx import END, START, graph, transform
from operonx.app import JobOp, operon


@transform
def hello(who: str) -> dict:
    return {"text": f"hello {who}"}


@graph
def greet(who):
    h = hello(who=who)
    START >> h >> END


@operon
def reports():
    JobOp("weekly", graph=greet, items=[{"who": "ann"}], key="who")


@operon
def shop():
    JobOp("greet", graph=greet, items=[{"who": "bo"}], key="who")
    reports()  # a zone: its job is reports/weekly
```

```python
from operonx.app import Application

app = Application.find(".")  # the tree named in operonx.toml
run = app.run_sync("reports/weekly")
assert run.status == "ok" and run.results["ann"]["text"] == "hello ann"
```
