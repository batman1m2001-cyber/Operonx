"""Execution accuracy: does an answer hold the gold columns?

An answer is right when every gold column's values (as a multiset) appear
as one of the answer's columns; extra answer columns are allowed and the
names never matter. Values are compared loosely: numbers (or strings that
read as numbers) to 2 decimals, the rest as lowercase text. This is the
benchmark's own measure (column-multiset execution accuracy), so an answer
with the right rows in another order, or with more columns, still counts.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Sequence


def norm(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return str(v).lower()
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v).strip().lower()
    return f"{round(f, 2):.2f}"


def column_bags(rows: Sequence[Sequence[Any]]) -> List[Counter]:
    width = max((len(r) for r in rows), default=0)
    return [Counter(norm(r[i]) for r in rows if i < len(r)) for i in range(width)]


def correct(gold_rows: Sequence[Sequence[Any]], rows: Sequence[Sequence[Any]]) -> bool:
    if len(gold_rows) != len(rows):
        return False
    if not gold_rows:
        return True
    left = column_bags(rows)
    for bag in column_bags(gold_rows):
        for i, have in enumerate(left):
            if have == bag:
                del left[i]
                break
        else:
            return False
    return True


def load_questions(folder: Path) -> List[Dict[str, Any]]:
    """``questions.json`` with ``corrections.json`` applied (gold rows the
    source got wrong, each with the reason)."""
    qs = json.loads((folder / "questions.json").read_text())
    fix_path = folder / "corrections.json"
    fixes = json.loads(fix_path.read_text()) if fix_path.exists() else {}
    for q in qs:
        if q["id"] in fixes:
            q["rows"] = fixes[q["id"]]["rows"]
            q["corrected"] = fixes[q["id"]]["why"]
    return qs
