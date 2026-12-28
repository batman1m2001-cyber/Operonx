"""A starting ontology file from the data you have.

    text = draft("shop.db")            # a SQLite file, or an open connection
    text = draft("exports/")           # a folder of CSV files, or one file

One object type per table, a property per column, a link per foreign key.
Where the database declares nothing, the draft guesses and says so in a
comment: a key from the column names, a type from the values, a link from
a column named after another table. A ``*_id`` column it could not link is
listed at the top; ``links={"transactions.counter_id": "accounts"}`` links
it. It is a file to review, not to trust: names, descriptions, rules and
actions are the person's.
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

__all__ = ["draft"]

_SUFFIX = ("_identifier", "_id")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
#: A text column with this many values or fewer is drafted as an enum.
_ENUM_MAX = 12


@dataclass
class _Table:
    name: str
    columns: List[str]
    declared: Dict[str, str] = field(default_factory=dict)  # column → declared SQL type
    pk: List[str] = field(default_factory=list)
    fks: Dict[str, str] = field(default_factory=dict)  # column → table it points at
    sample: List[tuple] = field(default_factory=list)
    count: int = 0
    values: Dict[str, List[Any]] = field(default_factory=dict)  # column → its few values
    bound: bool = True  # False for a CSV file: nothing to bind to yet
    faults: str = ""  # what the data says against the key the draft picked


def draft(
    source: Union[str, Path, sqlite3.Connection],
    name: Optional[str] = None,
    links: Optional[Dict[str, str]] = None,
) -> str:
    """The YAML text of a starting ontology for ``source``.

    Args:
        links: Links the names do not tell: a column (``counter_id``, or
            ``transactions.counter_id`` for one table's) → the table it
            points at (``accounts``, or its drafted type name ``Accounts``).

    Raises:
        FileNotFoundError: no such file or folder.
        TypeError: a source that is not SQLite or CSV.
        ValueError: a ``links`` column or table that is not there.
    """
    if isinstance(source, sqlite3.Connection):
        return _write(_sqlite(source), name or "drafted", "a SQLite connection", links)
    path = Path(source)
    if not path.exists():
        raise FileNotFoundError(f"draft: no file or folder {path}")
    if path.is_dir() or path.suffix.lower() == ".csv":
        files = sorted(path.glob("*.csv")) if path.is_dir() else [path]
        if not files:
            raise FileNotFoundError(f"draft: no .csv file in {path}")
        return _write([_csv(f) for f in files], name or _word(path.stem), path.name, links)
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return _write(_sqlite(conn), name or _word(path.stem), path.name, links)
    except sqlite3.DatabaseError as exc:
        raise TypeError(f"draft reads a SQLite file or CSV files; {path.name}: {exc}") from None
    finally:
        conn.close()


# -- reading ---------------------------------------------------------------------------------


def _sqlite(conn: sqlite3.Connection) -> List[_Table]:
    names = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        )
    ]
    tables = []
    for name in names:
        q = _q(name)
        info = conn.execute(f"PRAGMA table_info({q})").fetchall()
        t = _Table(name, [r[1] for r in info])
        t.declared = {r[1]: r[2] or "" for r in info}
        t.pk = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
        t.fks = {r[3]: r[2] for r in conn.execute(f"PRAGMA foreign_key_list({q})")}
        t.sample = conn.execute(f"SELECT * FROM {q} LIMIT 200").fetchall()
        t.count = conn.execute(f"SELECT COUNT(*) FROM {q}").fetchone()[0]
        for i, col in enumerate(t.columns):
            if any(isinstance(row[i], str) for row in t.sample):
                c = _q(col)
                got = conn.execute(
                    f"SELECT DISTINCT {c} FROM {q} WHERE {c} IS NOT NULL LIMIT {_ENUM_MAX + 1}"
                )
                t.values[col] = [r[0] for r in got]
        if not t.pk and t.columns:  # a declared key, one column or several, holds
            k = _q(_key(t)[0])
            none, twice = conn.execute(
                f"SELECT COUNT(*) - COUNT({k}), COUNT({k}) - COUNT(DISTINCT {k}) FROM {q}"
            ).fetchone()
            said = [f"{none} row(s) have none"] * bool(none) + [f"{twice} repeat one"] * bool(twice)
            t.faults = ", ".join(said)
        tables.append(t)
    return tables


def _csv(path: Path) -> _Table:
    with path.open(newline="", encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))[:201]
    head = rows[0] if rows else []
    sample = [tuple(_cell(v) for v in r) + (None,) * (len(head) - len(r)) for r in rows[1:]]
    t = _Table(path.stem, head, sample=sample, count=len(sample), bound=False)
    for i, col in enumerate(head):
        seen = list(dict.fromkeys(r[i] for r in sample if isinstance(r[i], str)))
        if seen:
            t.values[col] = seen[: _ENUM_MAX + 1]
    return t


def _cell(text: str) -> Any:
    if text == "":
        return None
    for cast in (int, float):
        try:
            return cast(text)
        except ValueError:
            pass
    return text


# -- guessing --------------------------------------------------------------------------------


def _word(text: str) -> str:
    """``text`` as a name: letters, digits and ``_``, not starting with a digit."""
    out = re.sub(r"\W+", "_", text).strip("_") or "x"
    return "_" + out if out[0].isdigit() else out


def _camel(text: str) -> str:
    return "".join(p[:1].upper() + p[1:] for p in _word(text).split("_") if p)


def _stem(column: str) -> str:
    """``customer_id`` → ``customer``; a column with no such ending is its own stem."""
    low = column.lower()
    for s in _SUFFIX:
        if low.endswith(s) and len(low) > len(s):
            return column[: -len(s)]
    return column


def _key(t: _Table) -> Tuple[str, str]:
    """The key column and a note when it is a guess."""
    if len(t.pk) == 1:
        return t.pk[0], ""
    if len(t.pk) > 1:  # composite: written as a list by _write
        return t.pk[0], ""
    low = {c.lower(): c for c in t.columns}
    name = t.name.lower()
    for want in ("id", *(n + s for n in (name, name.rstrip("s")) for s in (*_SUFFIX, "_code"))):
        if want in low:
            return low[want], "guessed: the table declares no primary key"
    if len(t.columns) == 1:
        return t.columns[0], ""
    return t.columns[0], "guessed (the first column): the table declares no primary key"


def _type(t: _Table, col: str) -> str:
    declared = t.declared.get(col, "").upper()
    values = [r[t.columns.index(col)] for r in t.sample]
    values = [v for v in values if v is not None]
    for word, typ in (
        ("BOOL", "bool"),
        ("DATETIME", "datetime"),
        ("TIMESTAMP", "datetime"),
        ("DATE", "date"),
        ("INT", "int"),
        ("DEC", "decimal"),
        ("NUMERIC", "decimal"),
        ("REAL", "float"),
        ("FLOA", "float"),
        ("DOUB", "float"),
    ):
        if word in declared:
            return typ
    if declared or not values:
        return "str"
    if all(isinstance(v, int) for v in values):
        return "int"
    if all(isinstance(v, (int, float)) for v in values):
        return "float"
    if all(isinstance(v, str) and _DATE.match(v) for v in values):
        return "date"
    if all(isinstance(v, str) and _DATETIME.match(v) for v in values):
        return "datetime"
    return "str"


def _target(col: str, t: _Table, tables: Dict[str, _Table], keys: Dict[str, str]) -> Optional[str]:
    """The table a column points at, by its name: ``customer_id`` in a
    database with a ``customers`` table, or a column named like the key of
    exactly one other table."""
    stem, low = _stem(col).lower(), col.lower()
    mine = col == keys[t.name]
    for name in tables:
        n = name.lower()
        named = stem in (n, n.rstrip("s")) or stem.endswith(("_" + n, "_" + n.rstrip("s")))
        if stem != low and named and not (name == t.name and mine):
            return name
    same = [
        name
        for name, key in keys.items()
        if name != t.name
        and _stem(key) != key  # `id` or `name` is the key of anything
        and (low == key.lower() or low.endswith("_" + key.lower()))
    ]
    return same[0] if len(same) == 1 and not mine else None


# -- writing ---------------------------------------------------------------------------------


def _told(tables: Sequence[_Table], links: Optional[Dict[str, str]]) -> Dict[Tuple[str, str], str]:
    """``links`` as (table, column) → the table it points at.

    Raises:
        ValueError: a column or a table that is not there.
    """
    out: Dict[Tuple[str, str], str] = {}
    names = {t.name: t.name for t in tables} | {_camel(t.name): t.name for t in tables}
    bad = []
    for col, to in (links or {}).items():
        table, _, column = col.rpartition(".")
        hits = [(t.name, column) for t in tables if column in t.columns and table in ("", t.name)]
        if not hits:
            bad.append(f"no column {col!r}")
        if to not in names:
            bad.append(f"{col}: no table {to!r} (tables: {', '.join(t.name for t in tables)})")
        out.update(dict.fromkeys(hits, names.get(to, "")))
    if bad:
        raise ValueError("draft links: " + "; ".join(bad))
    return out


def _write(
    tables: Sequence[_Table], name: str, origin: str, told: Optional[Dict[str, str]] = None
) -> str:
    asked = _told(tables, told)
    left: List[str] = []  # the *_id columns no link was drafted for
    by_name = {t.name: t for t in tables}
    # a table with a composite key is no link's end: a column is not named after its key
    keys = {t.name: _key(t)[0] if len(t.pk) < 2 else "" for t in tables}
    links: List[Tuple[str, List[str]]] = []
    objects: List[str] = []
    steps: Dict[str, set] = {t.name: {_word(c) for c in t.columns} for t in tables}

    def step(owner: str, want: str) -> str:
        """``want``, or a variant no property or step of ``owner`` has yet."""
        got, n = want, 2
        while got in steps[owner]:
            got, n = f"{want}_{n}", n + 1
        steps[owner].add(got)
        return got

    for t in tables:
        pointing = {}
        for col in t.columns:
            to = asked.get((t.name, col)) or t.fks.get(col) or _target(col, t, by_name, keys)
            if to in by_name and len(by_name[to].pk) < 2:
                known = col in t.fks or (t.name, col) in asked
                pointing[col] = (to, "" if known else "guessed from the column's name")
            elif _stem(col) != col and col != keys[t.name]:
                left.append(f"{t.name}.{col}")
        if len(t.columns) == 2 and len(pointing) == 2 and not t.pk and t.bound:
            (a, (ta, _)), (b, (tb, _)) = pointing.items()
            lines = [
                f"  {step(ta, _word(t.name))}:  # a table of pairs",
                f"    from: {_camel(ta)}",
                f"    to: {_camel(tb)}",
                f"    bind: {{sql: {json.dumps(f'SELECT {_q(a)}, {_q(b)} FROM {_q(t.name)}')}}}",
                f"    inverse: {step(tb, _word(t.name) + '_of')}",
            ]
            links.append((t.name, lines))
            continue
        key, note = _key(t)
        if t.faults:
            note = f"{note or 'guessed'}; not a key in the data: {t.faults}"
        said = f"[{', '.join(map(_word, t.pk))}]" if len(t.pk) > 1 else _word(key)
        lines = [f"  {_camel(t.name)}:", f"    key: {said}" + (f"  # {note}" if note else "")]
        lines.append("    properties:")
        for col in t.columns:
            typ = _type(t, col)
            values = t.values.get(col, [])
            few = 1 < len(values) <= _ENUM_MAX and t.count >= 3 * len(values)
            if typ == "str" and few and col != key and col not in t.pk and col not in pointing:
                listed = ", ".join(json.dumps(v, ensure_ascii=False) for v in values)
                lines.append(f"      {_word(col)}: {{enum: [{listed}]}}")
            else:
                lines.append(f"      {_word(col)}: {typ}")
        if not t.bound:
            lines.append(f"    # bind: load {t.name}.csv into a table, or name a python function")
        elif all(_word(c) == c for c in t.columns):
            lines.append(f"    bind: {{table: {json.dumps(t.name)}}}")
        else:
            cols = ", ".join(f"{_q(c)} AS {_word(c)}" for c in t.columns)
            lines.append(f"    bind: {{sql: {json.dumps(f'SELECT {cols} FROM {_q(t.name)}')}}}")
        objects.append("\n".join(lines))
        for col, (to, why) in pointing.items():
            link = [
                f"  {step(t.name, _word(t.name + '_' + _stem(col)))}:"
                + (f"  # {why}" if why else ""),
                f"    from: {_camel(t.name)}",
                f"    to: {_camel(to)}",
                f"    via: {_word(col)}",
                f"    inverse: {step(to, _word(t.name))}",
            ]
            links.append((t.name, link))
    # a link whose end became a table of pairs has no object type to point at
    made = {o.split(":")[0].strip() for o in objects}
    kept = [
        "\n".join(ls)
        for _, ls in links
        if all(
            line.split(": ")[1] in made for line in ls if line.startswith(("    from", "    to"))
        )
    ]
    out = [
        f"# Drafted from {origin} by operonx-ontology. Every name, type, enum and link below is",
        "# read or guessed from the data: review it, then add descriptions, rules and actions.",
    ]
    if left:
        out += [
            "# Not linked: these columns look like another table's key, but name no table the",
            "# draft could tell (or one whose key is several columns):",
            *(f"#   {c}" for c in left),
            "# Add a link for each, or draft again telling it: links={COLUMN: TABLE} in Python,",
            "# --link COLUMN=TABLE on the command line (COLUMN may be TABLE.COLUMN).",
        ]
    out += [
        f"ontology: {_word(name)}",
        "",
        "objects:",
        "\n\n".join(objects),
    ]
    if kept:
        out += ["", "links:", "\n".join(kept)]
    return "\n".join(out) + "\n"


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'
