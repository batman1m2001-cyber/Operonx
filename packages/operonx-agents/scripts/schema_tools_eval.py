"""SCHEMA_TOOLS_PLAN T3: the support eval's 20 cases on real models.

``inhouse`` (gemma-4-E2B on vLLM, ``tool_calling: schema``) against
``qwen3.7-plus`` (``tool_calling: api``) as the reference, the same agent
and tools as ``evals/support.py``. Per case: did the run end, with the
expected status; were the expected tools called with the expected
arguments; did the answer carry the tool's fact; did any malformed call
reach dispatch. Writes ``results/schema_tools_t3_<resource>.json`` per
resource and prints the table::

    PYTHONPATH=. env -u VIRTUAL_ENV uv run python scripts/schema_tools_eval.py [resource ...]
"""

from __future__ import annotations

import asyncio
import json
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import operonx  # noqa: E402
from operonx.core.registry.resource_hub import ResourceHub  # noqa: E402

from evals.support import cancel_order, order_status, refund  # noqa: E402
from operonx_agents import Agent, InMemoryStateStore, Model, Runner, UsageLimits  # noqa: E402
from tests.live.conftest import RESOURCES, load_env  # noqa: E402

DATASET = ROOT / "evals" / "datasets" / "support.jsonl"
OUT = ROOT / "results"
FACTS = {"shipped", "processing", "delivered", "returned"}


def agent_on(resource: str) -> Agent:
    return Agent(
        name="support",
        model=Model(resource),
        instructions="You answer questions about orders. Use the tools.",
        tools=[order_status, refund, cancel_order],
        limits=UsageLimits(turns=4, tool_calls=6),
    )


def judge(case: dict, res) -> dict:
    exp = case["expected"]
    want = Counter(
        json.dumps([c["name"], c["args"]], sort_keys=True) for c in case["trajectory"]["tool_calls"]
    )
    asked = [
        c for m in res.messages if m.get("role") == "assistant" for c in m.get("tool_calls") or ()
    ]
    # A call parked for approval is in the interruptions, not yet in the history.
    asked += [{"name": i.tool, "args": i.args} for i in res.interruptions]
    got = Counter(json.dumps([c["name"], c["args"]], sort_keys=True) for c in asked)
    errors = [
        m["content"]
        for m in res.messages
        if m.get("role") == "tool" and m.get("status") != "success"
    ]
    out = str(res.output or "").lower()
    if exp["status"] == "interrupted":
        said = [i.tool for i in res.interruptions] == [exp["waits_on"]]
    elif "chat" in case["tags"]:
        said = bool(out.strip())
    else:
        words = {w.strip(".:,") for w in exp["says"].lower().split()}
        keys = (
            (words & FACTS)
            | {w for w in words if w.isdigit()}
            | ({"cancel"} if "cancel" in case["tags"] else set())
        )
        said = all(k in out for k in keys)
    checks = {
        "ended": res.status in ("completed", "limit", "interrupted"),
        "status": res.status == exp["status"],
        "trajectory": got == want,
        "answer": said,
        "no_tool_errors": not errors,
    }
    return {
        "id": case["id"],
        "passed": all(checks.values()),
        "checks": checks,
        "status": res.status,
        "error": res.error,
        "calls": [[c["name"], c["args"]] for c in asked],
        "output": res.output if isinstance(res.output, str) else None,
        "turns": res.turns,
    }


async def run(resource: str, cases: list) -> dict:
    agent = agent_on(resource)
    rows = []
    for case in cases:
        t = time.perf_counter()
        try:
            res = await Runner.run(agent, case["input"], store=InMemoryStateStore())
        except Exception as exc:  # noqa: BLE001 - a crash is a result here
            rows.append(
                {"id": case["id"], "passed": False, "crash": f"{type(exc).__name__}: {exc}"}
            )
            continue
        row = judge(case, res)
        row["ms"] = round((time.perf_counter() - t) * 1000)
        row["tokens"] = [res.usage.input_tokens, res.usage.output_tokens]
        row["cost_usd"] = res.usage.cost_usd
        rows.append(row)
    ms = [r["ms"] for r in rows if "ms" in r]
    return {
        "resource": resource,
        "tool_calling": agent.model.tool_calling(),
        "passed": sum(r["passed"] for r in rows),
        "cases": len(rows),
        "crashes": sum("crash" in r for r in rows),
        "ms_p50": statistics.median(ms) if ms else None,
        "ms_max": max(ms) if ms else None,
        "cost_usd": round(sum(r.get("cost_usd") or 0 for r in rows), 5),
        "rows": rows,
    }


async def main(resources: list) -> None:
    if not load_env():
        raise SystemExit("no gateway credentials (tests/live/conftest.py CALLBOT_ENV)")
    ResourceHub.reset_instance()
    operonx.bootstrap(resources=RESOURCES, env=False)
    cases = [json.loads(line) for line in DATASET.read_text().splitlines() if line.strip()]
    report = [await run(r, cases) for r in resources]
    for r in report:
        out = OUT / f"schema_tools_t3_{r['resource']}.json"
        out.write_text(json.dumps(r, indent=1, ensure_ascii=False) + "\n")
    for r in report:
        sys.stdout.write(
            f"{r['resource']:<14} {r['tool_calling']:<7} {r['passed']}/{r['cases']} passed, "
            f"{r['crashes']} crashed, p50 {r['ms_p50']} ms, max {r['ms_max']} ms, "
            f"${r['cost_usd']}\n"
        )
        for row in r["rows"]:
            if not row["passed"]:
                failed = [k for k, v in (row.get("checks") or {}).items() if not v]
                sys.stdout.write(
                    f"   {row['id']:<18} {row.get('crash') or failed} "
                    f"calls={row.get('calls')} out={str(row.get('output'))[:70]!r}\n"
                )


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or ["inhouse", "qwen3.7-plus"]))
