"""The three-arm benchmark (docs/ONTOLOGY_PLAN.md §2) on the in-house model.

Arms, same model and questions:

- **A**: the raw schema (the database's DDL) and ``run_sql``.
- **B**: A plus what a person would add: a hand-written note on the domain
  (``<set>/hand_prompt.md``), or for BIRD each question's own evidence (its hint).
- **C**: the ontology: ``context(question)`` as instructions and its ``describe``/``query`` tools.

An answer is the last tool result that returned rows; it is graded against
the gold rows by :mod:`grade` (column-multiset execution accuracy). Every
run is written to ``results/<set>_<arm>_r<n>.json``; the summary prints
accuracy per arm, mean ± stdev over repeats, and median latency::

    source inhouse_env.sh  # LLM_API_KEY, LLM_API_URL
    env -u VIRTUAL_ENV uv run python benchmarks/run.py acme --arms A,B,C --repeat 3

``--inside N`` (arm C only) puts the set's ontology inside a generated bank of
N object types (:mod:`scale`); results go to ``<set>_C_in<N>_r<n>.json``. With
``--zone PATH`` the bank is loaded as a directory of zones and the agent gets
``onto.zone(PATH)`` (``<set>_C_in<N>_z<PATH>_r<n>.json``).
"""

from __future__ import annotations

import argparse
import asyncio
import contextvars
import functools
import json
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import scale  # noqa: E402
from grade import correct, load_questions  # noqa: E402

import operonx_ontology as onto  # noqa: E402

SETS = {
    "acme": {
        "db": HERE / "acme" / "acme.db",
        "ontology": HERE.parent / "examples" / "acme.yaml",
        "rows_about": "one row per claim → object Claim",
    },
    "bird_financial": {
        "db": HERE / "bird_financial" / "financial.db",
        "ontology": HERE.parent / "examples" / "financial.yaml",
        "rows_about": "one row per account → object Account",
    },
}
MAX_ROWS = 50

#: The rows of the last successful data call in the current run.
_answer: contextvars.ContextVar[Optional[list]] = contextvars.ContextVar("answer", default=None)


def _record(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        out = fn(*args, **kwargs)
        if isinstance(out, dict) and "rows" in out:
            _answer.get().append(out["rows"])
        return out

    return wrapper


def sql_tool(db: Path):
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, check_same_thread=False)

    def run_sql(sql: str) -> Dict[str, Any]:
        """Run one read-only SQLite query; returns its columns and rows."""
        cur = conn.execute(sql)
        rows = [list(r) for r in cur.fetchmany(MAX_ROWS + 1)]
        out = {"columns": [d[0] for d in cur.description or ()], "rows": rows[:MAX_ROWS]}
        if len(rows) > MAX_ROWS:
            out["truncated"] = f"only the first {MAX_ROWS} rows"
        return out

    return run_sql


def schema(db: Path) -> str:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = conn.execute("select sql from sqlite_master where type = 'table' order by name")
    return "\n".join(r[0] for r in rows)


ANSWER = (
    "Answer the question by calling a tool: the rows the last successful call returns are "
    "your answer, so make that call return exactly what was asked: one row per thing asked "
    'about, with the columns the question names ("by policy number" means one row per policy '
    "number, with the policy number as a column; it is not a filter). Filter only on values "
    "the question gives. If a call fails, read the error, fix the call and try again. Then "
    "reply in one short sentence."
)


def build_agent(arm: str, name: str, q: dict, inside: int = 0, zone: str = ""):
    from operonx_agents import Agent, Model, UsageLimits, tool

    s = SETS[name]
    if arm in ("A", "B"):
        text = f"You answer questions from a SQLite database. Its schema:\n\n{schema(s['db'])}"
        if arm == "B" and q.get("evidence"):
            text += f"\n\nHint for this question: {q['evidence']}"
        elif arm == "B":
            text += "\n\n" + (HERE / name / "hand_prompt.md").read_text()
        tools = [tool(_record(sql_tool(s["db"])), name="run_sql", readonly=True)]
    else:
        o = _ontology(name, inside, zone)
        text = "You answer questions from data described by this ontology.\n\n" + o.context(
            q["question"]
        )
        text += (
            "\n\nCall `query` with the object type the answer's rows are about "
            f"({s['rows_about']}) and paths from it; `describe` shows one type."
        )
        tools = [
            tool(
                _record(d.fn),
                name=d.name,
                description=d.description,
                schema=d.schema,
                readonly=True,
            )
            for d in o.tools()
        ]
    return Agent(
        name=f"{name}_{arm}",
        model=Model("inhouse"),
        instructions=f"{text}\n\n{ANSWER}",
        tools=tools,
        limits=UsageLimits(turns=6, tool_calls=8),
    )


@functools.lru_cache(maxsize=None)
def _ontology(name: str, inside: int = 0, zone: str = ""):
    s = SETS[name]
    if inside and name != "acme":
        raise SystemExit("--inside is built for acme only")
    if zone:
        root = Path(tempfile.mkdtemp(prefix="bank")) / "bank"
        scale.write_dir(scale.bank(inside, acme=True), root)
        return onto.load(root, sources={"default": s["db"]}).zone(zone)
    if inside:
        return onto.load(scale.flat(scale.bank(inside, acme=True)), sources={"default": s["db"]})
    return onto.load(s["ontology"], sources={"default": s["db"]})


async def one(
    arm: str, name: str, q: dict, sem: asyncio.Semaphore, inside: int = 0, zone: str = ""
) -> dict:
    from operonx_agents import InMemoryStateStore, Runner

    async with sem:
        calls: list = []
        _answer.set(calls)
        t = time.perf_counter()
        row: Dict[str, Any] = {"id": q["id"]}
        try:
            res = await Runner.run(build_agent(arm, name, q, inside, zone), q["question"].strip(),
                                   store=InMemoryStateStore())  # fmt: skip
        except Exception as exc:  # noqa: BLE001 - a crash is a result
            row.update(correct=False, crash=f"{type(exc).__name__}: {exc}")
            return row
        asked = [
            [c["name"], c["args"]]
            for m in res.messages
            if m.get("role") == "assistant"
            for c in m.get("tool_calls") or ()
        ]
        errors = sum(
            1 for m in res.messages if m.get("role") == "tool" and m.get("status") != "success"
        )
        answer = calls[-1] if calls else None
        row.update(
            correct=answer is not None and correct(q["rows"], answer),
            answered=answer is not None,
            status=res.status,
            calls=asked,
            tool_errors=errors,
            rows=answer[:10] if answer else None,
            output=res.output if isinstance(res.output, str) else None,
            ms=round((time.perf_counter() - t) * 1000),
            tokens=[res.usage.input_tokens, res.usage.output_tokens],
        )
        return row


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("set", choices=sorted(SETS))
    ap.add_argument("--arms", default="A,B,C")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--limit", type=int, default=0, help="only the first N questions")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--out", default=str(HERE / "results"))
    ap.add_argument("--inside", type=int, default=0, help="arm C inside a bank of N types")
    ap.add_argument("--zone", default="", help="with --inside: the agent gets onto.zone(ZONE)")
    a = ap.parse_args()
    if a.inside and a.arms != "C":
        raise SystemExit("--inside goes with --arms C")
    if a.zone and not a.inside:
        raise SystemExit("--zone goes with --inside")

    import operonx
    from operonx.core.registry.resource_hub import ResourceHub

    ResourceHub.reset_instance()
    operonx.bootstrap(resources=HERE / "resources.yaml", env=False)
    qs = load_questions(HERE / a.set)
    if a.limit:
        qs = qs[: a.limit]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    sem = asyncio.Semaphore(a.concurrency)
    summary: Dict[str, List[dict]] = {}
    for arm in a.arms.split(","):
        for r in range(1, a.repeat + 1):
            rows = await asyncio.gather(*(one(arm, a.set, q, sem, a.inside, a.zone) for q in qs))
            tag = f"{arm}_in{a.inside}" if a.inside else arm
            tag += f"_z{a.zone}" if a.zone else ""
            report = {
                "set": a.set,
                "arm": tag,
                "repeat": r,
                "correct": sum(x["correct"] for x in rows),
                "questions": len(rows),
                "crashes": sum("crash" in x for x in rows),
                "rows": rows,
            }
            (out / f"{a.set}_{tag}_r{r}.json").write_text(
                json.dumps(report, indent=1, default=str) + "\n"
            )
            summary.setdefault(tag, []).append(report)
            ms = [x["ms"] for x in rows if "ms" in x]
            sys.stdout.write(
                f"{a.set} {tag} r{r}: {report['correct']}/{len(rows)} correct, "
                f"{report['crashes']} crashed, p50 {statistics.median(ms) if ms else '-'} ms\n"
            )
            sys.stdout.flush()
    for arm, reps in summary.items():
        acc = [x["correct"] / x["questions"] for x in reps]
        sd = statistics.stdev(acc) if len(acc) > 1 else 0.0
        sys.stdout.write(f"{arm}: {statistics.mean(acc):.1%} ± {sd:.1%} over {len(acc)} run(s)\n")


if __name__ == "__main__":
    asyncio.run(main())
