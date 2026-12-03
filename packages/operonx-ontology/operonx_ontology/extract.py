"""Extraction (group 1): documents → instances of the ontology's object types.

Experimental: not part of the documented API. On the O4 benchmark (a small
inhouse model, 200 documents, 60 multi-fact questions) it recovered 21% of the
facts and the agent answered 1/60 from them; with ``schema=True`` (the server
enforces the answer's JSON schema) 96% and 12/60, against 34/60 for
``operonx_kb``'s ``kb.ask`` on the same documents (docs/ONTOLOGY_PLAN.md, O4).

A model reads each document with the object types' properties in front of
it and answers with the instances the document states facts about. Each
instance is checked against its type (an unknown property, a value outside
an enum, a number that is not one are reported and left out) and matched to
the instances already extracted or already in the table: by its key, the
same once case, spacing and diacritics are set aside ("Khối Nhân sự miền
Bắc" is "khối nhân sự Miền Bắc"). A property the instance has no value for
yet is filled; a different value is a conflict, reported, and the first
value stays. Rows go to the SQLite table each object type binds to (one
named after the type when it has no ``bind``), created from the properties,
with a ``_docs`` column saying which documents each row came from::

    report = o.extract(["policy.md", "faq.html"], llm, into="extracted.db")
    report.rows        # {"Unit": 40}
    o.query({"object": "Unit", "select": ["name"], "order_by": ["-training_hours"], "limit": 1})

``llm`` is any callable from a prompt to the model's text, sync or async:
the core calls no model itself (:func:`operonx_ontology.operonx.llm_fn` makes
one from an operonx ``llm:`` resource). Files are read with operonx-kb's
parsers (extra ``kb``: Markdown, HTML, DOCX, PPTX, XLSX, PDF); without it, only
text files. A document longer than ``chunk_chars`` is read in parts.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Optional, Tuple, Union

from operonx_ontology.errors import OntologyError, Problem
from operonx_ontology.model import Binding, ObjectType, Property

if TYPE_CHECKING:
    from operonx_ontology.ontology import Ontology

__all__ = ["Extraction", "json_schema", "load_document", "normalize_key"]

Doc = Union[str, Path, Tuple[str, str]]
_TEXT = {".md", ".markdown", ".txt", ".text", ".csv", ".json", ".yaml", ".yml"}


@dataclass
class Extraction:
    """What :meth:`Ontology.extract` did.

    Attributes:
        rows: Object type → instances it holds after the run.
        new: Object type → instances the run added.
        filled: Object type → instances the run added a value to.
        conflicts: A property two sources give different values for; the
            first stays.
        problems: What was left out and why (a value that does not fit its
            property, an answer that is not JSON, a document that would not read).
        calls: Model calls made.
    """

    rows: Dict[str, int] = field(default_factory=dict)
    new: Dict[str, int] = field(default_factory=dict)
    filled: Dict[str, int] = field(default_factory=dict)
    conflicts: List[Problem] = field(default_factory=list)
    problems: List[Problem] = field(default_factory=list)
    calls: int = 0

    def __repr__(self) -> str:
        return (
            f"<Extraction rows={self.rows} new={self.new} filled={self.filled} "
            f"conflicts={len(self.conflicts)} problems={len(self.problems)} calls={self.calls}>"
        )


# -- documents --------------------------------------------------------------------------------


def load_document(doc: Doc, index: int = 0) -> Tuple[str, str]:
    """``(name, text)`` of a document: a path (read with operonx-kb's parsers
    when installed), a ``(name, text)`` pair, or the text itself."""
    if isinstance(doc, tuple):
        return str(doc[0]), str(doc[1])
    if isinstance(doc, str) and ("\n" in doc or not Path(doc).is_file()):
        return f"doc{index}", doc
    path = Path(doc)
    data = path.read_bytes()
    try:
        from operonx_kb.parsing.router import ParserRouter
    except ImportError:
        if path.suffix.lower() in _TEXT:
            return path.name, data.decode("utf-8", errors="replace")
        raise OntologyError(
            [Problem(f"{path.name}: install operonx-ontology[kb] to read {path.suffix} files")]
        ) from None
    parsed = ParserRouter().for_file(data, name=path.name).parse(data, name=path.name)
    return path.name, _blocks_text(parsed.blocks)


def _blocks_text(blocks) -> str:
    out: List[str] = []
    for b in blocks:
        if b.kind == "table":
            out.extend(" | ".join(str(c) for c in row) for row in b.attrs.get("rows") or ())
        elif b.kind == "heading":
            out.append("#" * (b.level or 1) + " " + b.text)
        elif b.text:
            out.append(("  " * b.depth + "- " if b.kind == "list_item" else "") + b.text)
    return "\n\n".join(out)


def _parts(text: str, limit: int) -> List[str]:
    if len(text) <= limit:
        return [text]
    parts, cur = [], ""
    for para in text.split("\n\n"):
        while len(para) > limit:  # one paragraph longer than a part: cut it
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(para[:limit])
            para = para[limit:]
        if cur and len(cur) + 2 + len(para) > limit:
            parts.append(cur)
            cur = para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    return parts + ([cur] if cur else [])


# -- the prompt and the answer ----------------------------------------------------------------


def _prop_line(name: str, p: Property, key: bool) -> str:
    kind = f"one of: {', '.join(map(str, p.enum))}" if p.enum else p.type
    line = f"  {name}: {kind}" + (" (the key: always give it)" if key else "")
    return line + (f" — {p.description}" if p.description else "")


_SAMPLE = {"int": 1, "float": 1.5, "decimal": 1.5, "bool": True, "date": "2026-01-31"}


def _example(o: ObjectType) -> Dict[str, Any]:
    """One instance with the key and up to two more properties, to show the shape."""
    out: Dict[str, Any] = {o.key: "..."}
    for k, p in o.properties.items():
        if len(out) == 3:
            break
        if k != o.key:
            out[k] = p.enum[0] if p.enum else _SAMPLE.get(p.type, "...")
    return out


def prompt(
    onto: "Ontology",
    names: List[str],
    doc: str,
    text: str,
) -> str:
    """The extraction prompt for the object types *names*."""
    types = []
    for n in names:
        o = onto.spec.objects[n]
        head = f"{n}" + (f" — {o.description}" if o.description else "")
        lines = [_prop_line(k, p, k == o.key) for k, p in o.properties.items()]
        types.append("\n".join([head, *lines]))
    example = {names[0]: [_example(onto.spec.objects[names[0]])]}
    return (
        "Read the document and list every instance of these object types it states facts about.\n\n"
        + "\n\n".join(types)
        + "\n\nRules:\n"
        "- Only facts the document states. Leave out a property it does not state.\n"
        "- Write the key as the document writes it.\n"
        "- Numbers as plain numbers: 250000, not 250.000 or '250.000 đồng'.\n"
        "- Answer with one JSON object, each type's instances as a list, every property "
        "inside its instance's object, e.g. "
        f"{json.dumps(example, ensure_ascii=False)}; {{}} when it states none.\n\n"
        f"Document {doc}:\n\n{text}"
    )


_JSON_TYPE = {"int": "integer", "float": "number", "decimal": "number", "bool": "boolean"}


def json_schema(onto: "Ontology", names: List[str]) -> Dict[str, Any]:
    """The JSON schema of the answer for the object types *names*: each
    type's instances as a list, every property inside its instance (none
    other), an enum's values only. For a model server that enforces it
    (``response_format: json_schema``), so the answer cannot take another shape."""
    types = {}
    for n in names:
        o = onto.spec.objects[n]
        props = {}
        for k, p in o.properties.items():
            if p.enum:
                prop: Dict[str, Any] = {"enum": [*p.enum, None]}
            else:
                prop = {"type": [_JSON_TYPE.get(p.type, "string"), "null"]}
            if k == o.key:
                prop = {"type": "string"}
            props[k] = prop
        types[n] = {
            "type": "array",
            "items": {
                "type": "object",
                "properties": props,
                # every property required (null when not stated): with only the key
                # required, the O4 model wrote names alone (recall 7.5% against 96%)
                "required": list(props),
                "additionalProperties": False,
            },
        }
    return {
        "type": "object",
        "properties": types,
        "required": list(types),
        "additionalProperties": False,
    }


def _json(answer: str) -> Any:
    s = answer.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, re.S)
    if fence:
        s = fence.group(1).strip()
    start = s.find("{")
    if start < 0:
        raise ValueError("no JSON object")
    return json.JSONDecoder().raw_decode(s[start:])[0]


_GROUPED = re.compile(r"^-?\d{1,3}([.,  ]\d{3})+$")


def _value(p: Property, name: str, v: Any) -> Tuple[Any, Optional[str]]:
    from operonx_ontology.query import _one

    if isinstance(v, (list, dict)):
        return None, f"{name} is one {p.type}, not {type(v).__name__}"
    if isinstance(v, str):
        v = v.strip()
        if v == "" or v.lower() in ("null", "none", "n/a", "unknown"):
            return None, None
        if p.type in ("int", "float", "decimal") and not p.enum and re.search(r"\d", v):
            num = re.sub(r"[^\d.,\- ]", "", v).strip()
            if _GROUPED.match(num):  # 250.000 / 250,000 / 250 000
                num = re.sub(r"[.,  ]", "", num)
            v = num.replace(",", ".") if num.count(",") == 1 and "." not in num else num
    if p.type == "int" and isinstance(v, float) and v.is_integer():
        v = int(v)
    out, msg = _one(p, name, v)
    if not msg and p.type == "int" and isinstance(out, str):
        return None, f"{name} is an integer, not {out!r}"
    return out, msg


def normalize_key(v: Any) -> str:
    """The form two keys are compared in: case, spacing and diacritics set aside."""
    s = unicodedata.normalize("NFD", str(v)).replace("đ", "d").replace("Đ", "D")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return " ".join(s.casefold().split())


# -- the run ----------------------------------------------------------------------------------


def _targets(onto: "Ontology", objects: Optional[List[str]]) -> List[str]:
    names = list(objects or onto.spec.objects)
    bad = [n for n in names if n not in onto.spec.objects]
    if bad:
        raise OntologyError([Problem(f"no object type {n!r}") for n in bad])
    for n in names:
        b = onto.spec.objects[n].bind
        if b is not None and not b.table:
            raise OntologyError([Problem(
                f"{n} binds to {'sql' if b.sql else 'python'}: extraction writes only to a table",
                where=f"objects.{n}.bind",
            )])  # fmt: skip
    return names


def _table(obj_name: str, obj: ObjectType) -> str:
    return obj.bind.table if obj.bind and obj.bind.table else obj_name


class _Store:
    """The rows of one object type: those in its table, then the run's."""

    def __init__(self, conn: sqlite3.Connection, name: str, obj: ObjectType):
        self.conn, self.name, self.obj = conn, name, obj
        self.table = _table(name, obj)
        q = '"' + self.table.replace('"', '""') + '"'
        self.q = q
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({q})")]
        if not cols:
            defs = ", ".join(f'"{p}"' for p in obj.properties)
            conn.execute(f'CREATE TABLE {q} ({defs}, "_docs")')
            cols = [*obj.properties, "_docs"]
        for p in [*obj.properties, "_docs"]:
            if p not in cols:
                conn.execute(f'ALTER TABLE {q} ADD COLUMN "{p}"')
        self.rows: Dict[str, Dict[str, Any]] = {}
        self.docs: Dict[str, List[str]] = {}
        self.stored: set = set()
        props = list(obj.properties)
        sel = ", ".join(f'"{p}"' for p in props)
        for row in conn.execute(f'SELECT {sel}, "_docs" FROM {q}'):
            rec = dict(zip(props, row[:-1]))
            k = normalize_key(rec[obj.key])
            self.rows[k] = rec
            self.docs[k] = [d for d in str(row[-1] or "").split("; ") if d]
            self.stored.add(k)
        self.new: set = set()
        self.filled: set = set()
        self.touched: set = set()  # stored rows to write back (a value or a document added)

    def merge(self, rec: Dict[str, Any], doc: str, conflicts: List[Problem]) -> None:
        k = normalize_key(rec[self.obj.key])
        if k not in self.rows:
            self.rows[k], self.docs[k] = dict(rec), [doc]
            self.new.add(k)
            return
        have = self.rows[k]
        for p, v in rec.items():
            if v is None or p == self.obj.key:
                continue
            if have.get(p) is None:
                have[p] = v
                if k not in self.new:
                    self.filled.add(k)
                    if k in self.stored:
                        self.touched.add(k)
            elif normalize_key(have[p]) != normalize_key(v):
                conflicts.append(Problem(
                    f"{self.name} {have[self.obj.key]!r}: {p} is {have[p]!r} "
                    f"({', '.join(self.docs[k])}) and {v!r} ({doc}); kept {have[p]!r}",
                    where=f"{self.name}.{p}",
                ))  # fmt: skip
        if doc not in self.docs[k]:
            self.docs[k].append(doc)
            if k in self.stored:
                self.touched.add(k)

    def write(self) -> None:
        props = list(self.obj.properties)
        cols = ", ".join(f'"{p}"' for p in [*props, "_docs"])
        marks = ", ".join("?" for _ in range(len(props) + 1))
        for k in sorted(self.new | self.touched):
            rec = self.rows[k]
            values = [rec.get(p) for p in props] + ["; ".join(self.docs[k])]
            if k in self.stored:
                sets = ", ".join(f'"{p}" = ?' for p in [*props, "_docs"])
                self.conn.execute(
                    f'UPDATE {self.q} SET {sets} WHERE "{self.obj.key}" = ?',
                    values + [rec[self.obj.key]],
                )
            else:
                self.conn.execute(f"INSERT INTO {self.q} ({cols}) VALUES ({marks})", values)


def _records(
    onto: "Ontology", names: List[str], answer: Any, doc: str, problems: List[Problem]
) -> List[Tuple[str, Dict[str, Any]]]:
    if not isinstance(answer, dict):
        problems.append(Problem(f"{doc}: the answer is not a JSON object"))
        return []
    lookup = {n.lower(): n for n in names}
    out = []
    for raw_type, items in answer.items():
        name = lookup.get(str(raw_type).lower())
        if name is None:
            if items:
                problems.append(Problem(f"{doc}: no object type {raw_type!r} to extract"))
            continue
        obj = onto.spec.objects[name]
        for item in items if isinstance(items, list) else [items]:
            if not isinstance(item, dict):
                continue
            rec: Dict[str, Any] = {}
            for p, v in item.items():
                if p not in obj.properties:
                    problems.append(Problem(f"{doc}: {name} has no property {p!r}", where=name))
                    continue
                value, msg = _value(obj.properties[p], p, v)
                if msg:
                    problems.append(Problem(f"{doc}: {msg}; left out", where=f"{name}.{p}"))
                    continue
                rec[p] = value
            if rec.get(obj.key) is None:
                if any(v is not None for v in rec.values()):
                    problems.append(Problem(f"{doc}: a {name} without its {obj.key}; left out"))
                continue
            out.append((name, rec))
    return out


async def run(
    onto: "Ontology",
    docs: Iterable[Doc],
    llm: Callable[[str], Any],
    *,
    into: Union[str, Path, None] = None,
    objects: Optional[List[str]] = None,
    chunk_chars: int = 12000,
    concurrency: int = 4,
    schema: bool = False,
) -> Extraction:
    names = _targets(onto, objects)
    path = into if into is not None else onto.sources._given.get("default")
    if not isinstance(path, (str, Path)):
        raise OntologyError([Problem("extract needs into= (a SQLite path) or a default path")])
    report = Extraction()
    loaded: List[Tuple[str, str]] = []
    for i, d in enumerate(docs):
        try:
            loaded.append(load_document(d, i))
        except Exception as exc:  # noqa: BLE001 - reported per document
            if isinstance(exc, OntologyError):
                raise
            report.problems.append(Problem(f"{d}: does not read: {type(exc).__name__}: {exc}"))
    work = []  # (the document, which part, its text)
    for name, text in loaded:
        ps = _parts(text, chunk_chars)
        tag = (lambda j: "") if len(ps) == 1 else (lambda j: f" part {j + 1}/{len(ps)}")
        work += [(name, tag(j), p) for j, p in enumerate(ps)]
    sem = asyncio.Semaphore(max(1, concurrency))
    is_async = inspect.iscoroutinefunction(llm) or inspect.iscoroutinefunction(
        getattr(llm, "__call__", None)
    )

    kw = {"schema": json_schema(onto, names)} if schema else {}

    async def one(doc: str, part: str, text: str) -> Tuple[str, Optional[Any]]:
        async with sem:
            msg = prompt(onto, names, doc + part, text)
            try:
                out = await llm(msg, **kw) if is_async else await asyncio.to_thread(llm, msg, **kw)
                report.calls += 1
                return doc, _json(str(out))
            except Exception as exc:  # noqa: BLE001 - one document's failure is reported
                report.problems.append(Problem(f"{doc}{part}: {type(exc).__name__}: {exc}"))
                return doc, None

    answers = await asyncio.gather(*(one(*w) for w in work))
    conn = sqlite3.connect(str(path))
    try:
        stores = {n: _Store(conn, n, onto.spec.objects[n]) for n in names}
        for doc, answer in answers:
            if answer is None:
                continue
            for name, rec in _records(onto, names, answer, doc, report.problems):
                stores[name].merge(rec, doc, report.conflicts)
        _resolve_links(onto, stores)
        for st in stores.values():
            st.write()
            report.rows[st.name] = len(st.rows)
            report.new[st.name] = len(st.new)
            report.filled[st.name] = len(st.filled)
        conn.commit()
    finally:
        conn.close()
    for n in names:  # an object type without a binding now reads the table written for it
        obj = onto.spec.objects[n]
        if obj.bind is None:
            onto.spec.objects[n] = obj.model_copy(update={"bind": Binding(table=n)})
    if "default" not in onto.sources._given:
        onto.sources._given["default"] = path
    onto.refresh()
    return report


def _resolve_links(onto: "Ontology", stores: Dict[str, _Store]) -> None:
    """A link column holding the target's key in another spelling gets the
    target's own spelling, so the link joins."""
    for link in onto.spec.links.values():
        if not link.via or link.from_ not in stores or link.to not in stores:
            continue
        target = stores[link.to]
        spelled = {k: rec[target.obj.key] for k, rec in target.rows.items()}
        source = stores[link.from_]
        for k, rec in source.rows.items():
            v = rec.get(link.via)
            if v is not None and spelled.get(normalize_key(v), v) != v:
                rec[link.via] = spelled[normalize_key(v)]
                if k in source.stored:
                    source.touched.add(k)
