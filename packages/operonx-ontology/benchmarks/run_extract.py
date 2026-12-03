"""The O4 extraction benchmark (docs/ONTOLOGY_PLAN.md): extract-then-query vs ``kb.ask``.

The group-1 set: 60 multi-step questions over corpus_vi's 200 documents
(md, html, txt, docx, pdf; the 40 Vietnamese ones state three facts each
about one unit), 15 of each kind: ``compare`` (two units, "how many more"),
``bridge`` (the unit is named only by another of its facts), ``hop`` (that
unit's team in another region) and ``argmax`` (which unit of a region or
team has the most / least). Answers are computed from the corpus's seeded
facts, not by a model. Same in-house model in both arms:

- **kb**: ``kb.ask(searches=6)`` (the research loop) over a hybrid
  collection (lexical vi + local e5 + concept graph), as in kb 0.2.8's 59/60.
- **onto**: ``Ontology.extract`` reads every document into table ``Unit``
  (``corpus_vi/unit.yaml``), then an agent answers with ``context(question)``
  and the ``describe`` / ``query`` tools.

Both are graded mechanically (the numbers, the answer or the unit must be in
the reply; no judge model). The extraction is also scored per fact against
the corpus's seeded facts: recall (stated facts found with the right value)
and precision (filled cells that are a stated fact)::

    source inhouse_env.sh
    python benchmarks/run_extract.py --arms onto,kb --set /path/to/wiki-trial/set
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import re
import sqlite3
import sys
import time
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
GOLDEN = HERE.parents[1] / "operonx-kb" / "tests" / "golden"
COLL = "corpus_vi"

import operonx_ontology as onto  # noqa: E402
from operonx_ontology.extract import normalize_key  # noqa: E402

#: make_corpus.VI_FACTS name → {slot: Unit property}
FACT_PROPS = {
    "nghi_phep": {"n": "leave_days"},
    "taxi": {"m": "taxi_max_dong"},
    "mat_khau": {"n": "password_days"},
    "mua_hang": {"b": "purchase_approval_over_dong"},
    "phong_hop": {"f": "meeting_floor", "a": "meeting_app"},
    "ca_truc": {"h": "support_start_hour", "e": "support_end_hour"},
    "may_tinh": {"n": "laptop_days"},
    "hop_dong": {"b": "contract_over_dong", "n": "contract_review_days"},
    "an_trua": {"m": "lunch_dong"},
    "su_co": {"x": "security_extension", "n": "security_minutes"},
    "lam_them": {"p": "holiday_overtime_percent"},
    "sao_luu": {"n": "backup_months", "c": "backup_city"},
    "dao_tao": {"n": "training_hours"},
    "tu_xa": {"n": "remote_days_per_week"},
}

INSTRUCTIONS = (
    "You answer questions about a company's internal rules. The rules have been read into the "
    "table below: one row per unit (khối) with its team, region and the facts its documents "
    "state; a fact that is null was not stated. Look facts up with `query` (object Unit) — filter "
    "by team and region, or by the fact that names a unit — and work step by step: first find the "
    "unit, then its fact. For most / least, leave out units where the fact is null. Then answer "
    "in Vietnamese in one or two sentences, naming the unit(s) and giving the values used."
)


# -- grading (wiki-trial's mechanical check) ---------------------------------------------------


def norm(s: str) -> str:
    s = unicodedata.normalize("NFC", s).casefold().replace("*", "")
    s = re.sub(r"(?<=\d)[.,](?=\d{3})", "", s)
    return re.sub(r"\s+", " ", s)


def answer_ok(expected: str, text: str) -> bool:
    e, t = norm(expected), norm(text)
    nums = re.findall(r"\d+", e)
    if nums:
        return all(re.search(rf"(?<!\d){n}(?!\d)", t) for n in nums)
    return e in t or " ".join(e.split()[-2:]) in t


def correct(case: dict, text: str | None) -> bool:
    if not text:
        return False
    chk = case["expected"].get("check", {})
    if "numbers" in chk:
        return all(re.search(rf"(?<!\d){n}(?!\d)", norm(text)) for n in chk["numbers"])
    if "answer" in chk:
        return answer_ok(chk["answer"], text)
    want = chk.get("team") or chk.get("unit", "")
    return norm(want.replace("khối ", "")) in norm(text)


def sign_test(wins: int, losses: int) -> float:
    """Two-sided exact sign test p-value (ties dropped)."""
    n = wins + losses
    if n == 0:
        return 1.0
    k = min(wins, losses)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2 * p)


# -- gold facts ----------------------------------------------------------------------------


def gold_facts() -> List[dict]:
    """(doc, unit, team, region, property, value) for every fact corpus_vi states."""
    sys.path.insert(0, str(GOLDEN))
    import make_corpus as mc

    out = []
    for index, doc in enumerate(mc.corpus_plan(200)):
        if index % 5:
            continue
        rng = random.Random(10_000 + index)
        unit = mc.vi_unit(index)
        team = mc.VI_TEAMS[mc.TEAMS[index % len(mc.TEAMS)]]
        region = mc.VI_REGIONS[(index // 5) // len(mc.TEAMS)]
        for name, _st, _q, _a, slots in rng.sample(mc.VI_FACTS, 3):
            values = {k: rng.choice(v) for k, v in slots.items()}
            for slot, prop in FACT_PROPS[name].items():
                out.append({"doc": doc, "unit": unit, "team": team, "region": region,
                            "prop": prop, "value": values[slot]})  # fmt: skip
    return out


def _num(v: Any) -> Optional[int]:
    t = normalize_key(v)
    m = re.fullmatch(r"([\d.,\s]+?)\s*(trieu)?", t)
    if not m or not re.search(r"\d", m.group(1)):
        return None
    n = int(re.sub(r"[.,\s]", "", m.group(1)))
    return n * 1_000_000 if m.group(2) else n


def same(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return False
    na, nb = _num(a), _num(b)
    if na is not None and nb is not None:
        return na == nb
    return normalize_key(a) == normalize_key(b)


def _unit_key(name: str) -> str:
    return re.sub(r"^khoi\s+", "", normalize_key(name))


def score_extraction(db: Path) -> Dict[str, Any]:
    """Map each row to its gold unit (by name, with or without 'khối', else by team and
    region), then count gold facts found (recall) and filled cells that are right
    (precision). Two rows for one unit are counted as duplicates, not merged."""
    facts = gold_facts()
    conn = sqlite3.connect(db)
    cols = [r[1] for r in conn.execute('PRAGMA table_info("Unit")')]
    rows = [dict(zip(cols, r)) for r in conn.execute('SELECT * FROM "Unit"')]
    conn.close()
    units = {_unit_key(f["unit"]): f for f in facts}
    by_tr = {(f["team"], f["region"]): k for k, f in units.items()}

    def unit_of(r: dict) -> Optional[str]:
        k = _unit_key(r["name"] or "")
        return k if k in units else by_tr.get((r.get("team"), r.get("region")))

    by_unit = defaultdict(list)
    for r in rows:
        by_unit[unit_of(r)].append(r)
    found = [
        f
        for f in facts
        if any(same(r.get(f["prop"]), f["value"]) for r in by_unit.get(_unit_key(f["unit"]), []))
    ]
    gold = {(_unit_key(f["unit"]), f["prop"]): f["value"] for f in facts}
    filled = right = 0
    for r in rows:
        u = unit_of(r)
        for p, v in r.items():
            if p in ("name", "team", "region", "_docs") or v is None:
                continue
            filled += 1
            right += same(v, gold.get((u, p)))
    tagged = [(r, units[u]) for r in rows if (u := unit_of(r))]
    team_ok = sum(r.get("team") == g["team"] for r, g in tagged)
    region_ok = sum(r.get("region") == g["region"] for r, g in tagged)
    return {
        "rows": len(rows),
        "gold_units": len(units),
        "units_found": len({u for u in by_unit if u}),
        "duplicate_rows": sum(len(v) - 1 for u, v in by_unit.items() if u),
        "rows_no_unit": len(by_unit.get(None, [])),
        "facts": len(facts),
        "recall": round(len(found) / len(facts), 3),
        "precision": round(right / filled, 3) if filled else None,
        "filled_cells": filled,
        "team_right": f"{team_ok}/{len(tagged)}",
        "region_right": f"{region_ok}/{len(tagged)}",
    }


# -- the arms ---------------------------------------------------------------------------------


async def extract(corpus: Path, db: Path, concurrency: int, schema: bool = False) -> dict:
    from operonx_ontology.operonx import llm_fn

    db.unlink(missing_ok=True)
    o = onto.load(HERE / "corpus_vi" / "unit.yaml")
    t = time.perf_counter()
    # with the schema every property is written (null when not stated): more tokens
    llm = llm_fn("llm:inhouse", max_tokens=3000 if schema else 1500)
    rep = await o.aextract(sorted(corpus.iterdir()), llm, into=db, chunk_chars=6000,
                           concurrency=concurrency, schema=schema)  # fmt: skip
    o.sources.close()
    return {"rows": rep.rows, "calls": rep.calls, "conflicts": [p.message for p in rep.conflicts],
            "problems": [p.message for p in rep.problems],
            "seconds": round(time.perf_counter() - t)}  # fmt: skip


async def ask_onto(db: Path, case: dict, sem: asyncio.Semaphore) -> dict:
    from operonx_agents import Agent, InMemoryStateStore, Model, Runner, UsageLimits, tool

    q = case["input"]["query"]
    async with sem:
        o = onto.load(HERE / "corpus_vi" / "unit.yaml", sources={"default": db})
        agent = Agent(
            name="units",
            model=Model("inhouse"),
            instructions=f"{INSTRUCTIONS}\n\n{o.context(q)}",
            tools=[
                tool(
                    d.fn,
                    name=d.name,
                    description=d.description,
                    schema=d.schema,
                    readonly=d.readonly,
                )
                for d in o.tools()
            ],  # fmt: skip
            limits=UsageLimits(turns=8, tool_calls=10),
        )
        t = time.perf_counter()
        try:
            res = await Runner.run(agent, q, store=InMemoryStateStore())
        except Exception as exc:  # noqa: BLE001 - a crash is a result
            return {"error": f"{type(exc).__name__}: {exc}"[:300]}
        finally:
            o.sources.close()
        calls = [[c["name"], c["args"]] for m in res.messages if m.get("role") == "assistant"
                 for c in m.get("tool_calls") or ()]  # fmt: skip
        return {"text": res.output if isinstance(res.output, str) else str(res.output),
                "calls": calls, "ms": round((time.perf_counter() - t) * 1000),
                "tokens": [res.usage.input_tokens, res.usage.output_tokens]}  # fmt: skip


async def build_kb(corpus: Path, work: Path):
    from operonx_kb import ChunkerSpec, CollectionSpec, DenseIndexSpec, GraphSpec, KnowledgeBase
    from operonx_kb.model.collection import AnalyzerSpec, LexicalIndexSpec

    kb = KnowledgeBase()
    kb.create_collection(COLL, CollectionSpec(
        chunker=ChunkerSpec(),
        lexical=LexicalIndexSpec(
            collection=COLL, analyzer=AnalyzerSpec(kind="vi", fold_diacritics=True)
        ),
        dense=DenseIndexSpec(embedder="e5", store=f"vector_store:{COLL}", batch_size=64,
                             passage_template="passage: {text}", query_template="query: {text}"),
        graph=GraphSpec(), language="vi"))  # fmt: skip
    for p in sorted(corpus.iterdir()):
        await kb.add(COLL, str(p), key=p.name)
    return kb


async def ask_kb(kb, case: dict, sem: asyncio.Semaphore) -> dict:
    async with sem:
        t = time.perf_counter()
        try:
            a = await kb.ask(COLL, case["input"]["query"], llm="inhouse", mode="hybrid", searches=6)
        except Exception as exc:  # noqa: BLE001 - recorded per question
            return {"error": f"{type(exc).__name__}: {exc}"[:300]}
        u = a.get("usage") or {}
        return {"text": a.get("text"), "searches": (a.get("research") or {}).get("searches"),
                "ms": round((time.perf_counter() - t) * 1000),
                "tokens": [u.get("prompt_tokens"), u.get("completion_tokens")]}  # fmt: skip


def resources(work: Path) -> Path:
    base = (HERE / "resources.yaml").read_text()
    text = (
        base
        + f"""
kb_catalog:main:
  path: {work}/kb/catalog.db
kb_blob:main:
  root: {work}/kb/blobs
kb_lexical:main:
  path: {work}/kb/lexical.db
embedding:e5:
  api_type: hf
  model: intfloat/multilingual-e5-small
vector_store:{COLL}:
  api_type: faiss
  metric: cosine
  dim: 384
"""
    )
    path = work / "resources.yaml"
    path.write_text(text)
    return path


def table(results: Dict[str, List[dict]], cases: List[dict]) -> str:
    kinds = sorted({c["kind"] for c in cases})
    arms = list(results)
    lines = ["| kind | " + " | ".join(arms) + " |", "|---" * (len(arms) + 1) + "|"]
    for k in kinds + ["all"]:
        idx = [i for i, c in enumerate(cases) if k in ("all", c["kind"])]
        cells = [f"{sum(results[a][i]['ok'] for i in idx)}/{len(idx)}" for a in arms]
        lines.append(f"| {k} | " + " | ".join(cells) + " |")
    if len(arms) == 2:
        a, b = arms
        for k in kinds + ["all"]:
            idx = [i for i, c in enumerate(cases) if k in ("all", c["kind"])]
            w = sum(results[a][i]["ok"] and not results[b][i]["ok"] for i in idx)
            lo = sum(results[b][i]["ok"] and not results[a][i]["ok"] for i in idx)
            lines.append(f"- {k}: {a} alone right {w}, {b} alone right {lo}, "
                         f"sign test p = {sign_test(w, lo):.3g}")  # fmt: skip
    return "\n".join(lines)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="/home/thanglq/ref/wiki-trial/set")
    ap.add_argument("--arms", default="onto,kb")
    ap.add_argument("--work", default=str(HERE / "results" / "extract"))
    ap.add_argument("--reuse", action="store_true", help="keep an extracted units.db")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--schema", action="store_true", help="the server enforces the answer's schema")
    a = ap.parse_args()

    import operonx
    from operonx.core.registry.resource_hub import ResourceHub

    work = Path(a.work)
    (work / "kb").mkdir(parents=True, exist_ok=True)
    ResourceHub.reset_instance()
    operonx.bootstrap(resources=resources(work), env=False)
    set_dir = Path(a.set)
    cases = [json.loads(x) for x in (set_dir / "multi.jsonl").read_text().splitlines() if x]
    cases = cases[: a.limit] if a.limit else cases
    sem = asyncio.Semaphore(a.concurrency)
    results: Dict[str, List[dict]] = {}
    for arm in a.arms.split(","):
        t = time.perf_counter()
        if arm == "onto":
            db = work / "units.db"
            if not (a.reuse and db.exists()):
                rep = await extract(set_dir / "corpus", db, a.concurrency, a.schema)
                (work / "extract_report.json").write_text(
                    json.dumps(rep, indent=1, ensure_ascii=False)
                )
                n = len(rep["problems"])
                sys.stderr.write(
                    f"extracted: {rep['rows']} rows, {rep['calls']} calls, "
                    f"{n} problems, {rep['seconds']}s\n"
                )
            facts = score_extraction(db)
            (work / "extract_score.json").write_text(json.dumps(facts, indent=1))
            sys.stderr.write(f"extraction vs the seeded facts: {facts}\n")
            rows = await asyncio.gather(*(ask_onto(db, c, sem) for c in cases))
        else:
            kb = await build_kb(set_dir / "corpus", work)
            rows = await asyncio.gather(*(ask_kb(kb, c, sem) for c in cases))
        for c, r in zip(cases, rows):
            r.update(id=c["id"], kind=c["kind"], ok=correct(c, r.get("text")))
        results[arm] = rows
        (work / f"answers_{arm}.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False))
        sys.stderr.write(f"{arm}: {sum(r['ok'] for r in rows)}/{len(rows)} "
                         f"in {time.perf_counter() - t:.0f}s\n")  # fmt: skip
    out = table(results, cases)
    (work / "summary.md").write_text(out + "\n")
    sys.stdout.write(out + "\n")


if __name__ == "__main__":
    asyncio.run(main())
