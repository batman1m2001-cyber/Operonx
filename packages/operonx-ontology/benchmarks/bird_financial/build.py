"""Build the BIRD ``financial`` benchmark: its database and mini-dev questions.

    python build.py [<financial.sqlite> <mini_dev_sqlite.json>]

Without paths the two files are downloaded from Hugging Face (BIRD,
CC BY-SA 4.0: https://bird-bench.github.io). Writes ``financial.db`` (not
committed: 71 MB) and ``questions.json``: each financial question of the
2025-07-04 mini-dev release with its evidence (BIRD's hint), its gold SQL
and the gold rows run on that database. ``EXCLUDED`` lists the questions
left out, each with the reason.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
HF = "https://huggingface.co/datasets/birdsql"
DB_URL = f"{HF}/bird-critic-1.0-sqlite/resolve/main/database/financial/financial_template.sqlite"
QS_URL = (
    f"{HF}/bird_mini_dev/resolve/main/archive/bird_mini_dev_2025-07-04/data/"
    "mini_dev_sqlite-00000-of-00001.json"
)
MAX_ROWS = 50  # what run.py shows a model of one result
EXCLUDED = {
    120: f"the gold answer is more than {MAX_ROWS} rows",
    145: f"the gold answer is more than {MAX_ROWS} rows",
    149: f"the gold answer is more than {MAX_ROWS} rows",
    159: f"the gold answer is more than {MAX_ROWS} rows",
    194: "the gold answer (an age) depends on today's date",
}


def fetch(url: str, to: Path) -> Path:
    with urllib.request.urlopen(url) as r, to.open("wb") as f:  # noqa: S310 - fixed https URLs
        shutil.copyfileobj(r, f)
    return to


def main(db_src: str = "", qs_src: str = "") -> None:
    db = HERE / "financial.db"
    if db_src:
        shutil.copyfile(db_src, db)
    elif not db.exists():
        fetch(DB_URL, db)
    qs_path = Path(qs_src) if qs_src else fetch(QS_URL, HERE / "mini_dev_sqlite.json")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    out = []
    for q in json.loads(qs_path.read_text()):
        if q["db_id"] != "financial" or q["question_id"] in EXCLUDED:
            continue
        rows = [list(r) for r in con.execute(q["SQL"]).fetchall()]
        out.append(
            {
                "id": str(q["question_id"]),
                "question": q["question"],
                "evidence": q["evidence"],
                "difficulty": q["difficulty"],
                "sql": q["SQL"],
                "rows": rows,
            }
        )
    (HERE / "questions.json").write_text(json.dumps(out, indent=1) + "\n")
    if not qs_src:
        qs_path.unlink()
    sys.stdout.write(f"{len(out)} questions, {len(EXCLUDED)} excluded\n")


if __name__ == "__main__":
    main(*sys.argv[1:3])
