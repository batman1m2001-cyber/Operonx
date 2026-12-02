"""Build the ACME insurance benchmark from data.world's cwd-benchmark-data.

    python build.py <path to cwd-benchmark-data/ACME_Insurance>

Writes ``acme.db`` (SQLite, one table per CSV, names lower-cased) and
``questions.json`` (each inquiry's prompt, its gold SQL, and the gold rows run
on that database). The source is Apache-2.0: https://github.com/datadotworld/cwd-benchmark-data
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).parent


def typed(v: str):
    if v == "":
        return None
    for cast in (int, float):
        try:
            return cast(v)
        except ValueError:
            pass
    return v


def load(src: Path, db: Path) -> None:
    db.unlink(missing_ok=True)
    con = sqlite3.connect(db)
    for f in sorted((src / "data").glob("*.csv")):
        with f.open(newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
        head, body = rows[0], rows[1:]
        cols, seen = [], set()
        for h in head:  # Agreement.csv names Agreement_Type_Code twice
            name = re.sub(r"\W+", "_", h.strip()).lower()
            while name in seen:
                name += "_2"
            seen.add(name)
            cols.append(name)
        table = f.stem.lower()
        con.execute(f'create table "{table}" ({", ".join(chr(34) + c + chr(34) for c in cols)})')
        con.executemany(
            f'insert into "{table}" values ({",".join("?" * len(cols))})',
            [[typed(v) for v in r] + [None] * (len(cols) - len(r)) for r in body if r],
        )
    con.commit()
    con.close()


def inquiries(ttl: str):
    blocks = re.split(r"\n(?=dwt:)", ttl)
    by_id = {b.split()[0]: b for b in blocks if b.startswith("dwt:")}
    for bid, b in by_id.items():
        if "QandA:Inquiry" not in b:
            continue
        prompt = re.search(r'QandA:prompt\s+"((?:[^"\\]|\\.)*)"', b).group(1)
        expects = re.search(r"QandA:expects\s+([^;.]+(?:,\s*[^;.]+)*)", b)
        ids = [x.strip() for x in expects.group(1).split(",")] if expects else []
        sql = None
        for qid in ids:
            q = by_id.get(qid, "")
            if "dwt:SqlQuery" in q:
                text = re.search(r'QandA:queryText\s+"((?:[^"\\]|\\.)*)"', q).group(1)
                sql = json.loads(f'"{text}"')
        yield bid.removeprefix("dwt:"), json.loads(f'"{prompt}"'), sql


def main(src: str) -> None:
    src = Path(src)
    load(src, HERE / "acme.db")
    con = sqlite3.connect(HERE / "acme.db")
    out = []
    for qid, prompt, sql in inquiries((src / "investigation" / "acme-benchmark.ttl").read_text()):
        if not sql:
            print("no SQL for", qid, prompt, file=sys.stderr)
            continue
        sqlite_sql = re.sub(  # data.world's DATE_DIFF(a, b, "day") is a - b in days
            r'DATE_DIFF\(([^,]+),\s*([^,]+),\s*"day"\)', r"(julianday(\1) - julianday(\2))", sql
        )
        try:
            cur = con.execute(sqlite_sql)
            cols = [d[0] for d in cur.description]
            rows = [list(r) for r in cur.fetchall()]
        except sqlite3.Error as exc:
            print("gold failed", qid, exc, sql, file=sys.stderr)
            continue
        out.append({"id": qid[3:15], "question": prompt, "sql": sql, "columns": cols, "rows": rows})
    out.sort(key=lambda q: q["question"])
    (HERE / "questions.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    print(len(out), "questions")


if __name__ == "__main__":
    main(sys.argv[1])
