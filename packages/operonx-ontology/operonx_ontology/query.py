"""Structured queries over the ontology, compiled to SQL.

A query names an object type and reads paths from it::

    {"object": "Claim",
     "select": ["policy.policy_number", "sum(total_loss)"],
     "where": ["status = 'open'", "policy.holder.name contains 'smith'"],
     "order_by": ["-sum(total_loss)"],
     "limit": 10}

``select`` items are paths (``a.b.c``) or aggregates (``count()``,
``count(claims)``, ``sum(x)``, ``avg``, ``min``, ``max``,
``count_distinct``); with an aggregate, the other items are the groups.
``where`` items are ``path op value`` strings (``=``, ``!=``, ``<``,
``<=``, ``>``, ``>=``, ``in``, ``not in``, ``contains``, ``startswith``,
``between``, ``is null``, ``is not null``) or ``{path, op, value}``.
``order_by`` items are a select item or a path, ``-`` first (or `` desc``
after) for descending.

Every object's binding becomes a CTE and every link step a ``LEFT JOIN``;
a select item that lists a to-many path's items keeps only the objects
that have one (an aggregate over it still sees the ones with none).
A ``where`` on a to-many path the select does not read is an existence
test (``key IN (subquery)``), so it never multiplies the rows the
aggregates add up. When every binding is SQL on one source the query runs
there; otherwise the bindings are copied into an in-memory SQLite first.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from operonx_ontology.errors import Problem, QueryError
from operonx_ontology.model import PathRef, Spec

__all__ = ["AGGREGATES", "OPS", "Plan", "Result", "plan", "compile_sql"]

AGGREGATES = ("count", "count_distinct", "sum", "avg", "min", "max")
_AGG_ALIAS = {"average": "avg", "mean": "avg", "total": "sum", "distinct": "count_distinct"}
#: Longest first, so ``not in`` is not read as ``in``.
OPS = (
    "is not null",
    "is null",
    "not in",
    "contains",
    "startswith",
    "between",
    "like",
    ">=",
    "<=",
    "!=",
    "<>",
    "==",
    "=",
    ">",
    "<",
    "in",
)
_NUMERIC = {"int", "float", "decimal"}
_CALL = re.compile(r"^\s*([A-Za-z_]+)\s*\(\s*([A-Za-z_][\w.]*|\*)?\s*\)\s*$")
_COND = re.compile(
    r"^\s*([A-Za-z_][\w.]*)\s*("
    + "|".join(re.escape(o) if not o[0].isalpha() else o.replace(" ", r"\s+") for o in OPS)
    + r")(?![\w])\s*(.*?)\s*$",
    re.IGNORECASE | re.DOTALL,
)
MAX_LIMIT = 500


@dataclass(frozen=True)
class Item:
    """One select item: a path, or an aggregate over a path (or rows)."""

    text: str
    fn: Optional[str]
    ref: Optional[PathRef]


@dataclass(frozen=True)
class Cond:
    text: str
    ref: PathRef
    op: str
    value: Any


@dataclass(frozen=True)
class Plan:
    """A checked query: everything in it resolved against the ontology."""

    object: str
    items: Tuple[Item, ...]
    conds: Tuple[Cond, ...]
    order: Tuple[Tuple[Union[int, PathRef], bool], ...]
    limit: int

    @property
    def grouped(self) -> bool:
        return any(i.fn for i in self.items)


@dataclass
class Result:
    columns: List[str]
    rows: List[tuple]
    truncated: bool = False
    sql: str = field(default="", repr=False)

    def records(self) -> List[Dict[str, Any]]:
        return [dict(zip(self.columns, r)) for r in self.rows]

    def as_dict(self, digits: int = 4) -> Dict[str, Any]:
        """For a model to read: rows as lists, floats rounded."""

        def v(x: Any) -> Any:
            if isinstance(x, float):
                return round(x, digits)
            return x if isinstance(x, (int, str, bool, type(None))) else str(x)

        out: Dict[str, Any] = {
            "columns": self.columns,
            "rows": [[v(x) for x in r] for r in self.rows],
        }
        if self.truncated:
            out["truncated"] = f"only the first {len(self.rows)} rows; narrow it or raise limit"
        return out


# -- checking --------------------------------------------------------------------------------


def plan(spec: Spec, query: Dict[str, Any]) -> Plan:
    """Resolve a query against the ontology.

    Raises:
        QueryError: every problem found, each with a hint.
    """
    bad: List[Problem] = []
    if not isinstance(query, dict):
        raise QueryError([Problem("a query is an object: {object, select, where, ...}")])
    extra = set(query) - {"object", "select", "where", "order_by", "limit"}
    for k in sorted(extra):
        bad.append(Problem(f"unknown field {k!r} (fields: object, select, where, order_by, limit)"))
    obj = query.get("object") or ""
    if obj not in spec.objects:
        obj = _object_named(spec, str(obj)) or obj
    if obj not in spec.objects:
        bad.append(Problem(_no(f"object type {obj!r}", obj, spec.objects), where="object"))
        raise QueryError(bad)

    # The steps the query's paths start with: a name reachable two ways takes the one the
    # rest of the query goes (claims.* beside policies_sold.policy_number).
    said = " ".join(str(x) for k in ("select", "where", "order_by") for x in _list(query.get(k)))
    prefer = [m for m in re.findall(r"([A-Za-z_]\w*)\.", said) if m in spec.hops_from(obj)]

    def resolve(path: str, where: str) -> Optional[PathRef]:
        try:
            return spec.resolve(obj, path, prefer)
        except KeyError as exc:
            bad.append(Problem(exc.args[0], where=where))
            return None

    items: List[Item] = []
    select = _list(query.get("select")) or list(spec.objects[obj].properties)
    for i, raw in enumerate(select):
        text = " ".join(str(raw).split())
        call = _CALL.match(text)
        if call:
            fn = call.group(1).lower()
            fn = _AGG_ALIAS.get(fn, fn)
            if fn not in AGGREGATES:
                bad.append(Problem(f"{fn}() is not an aggregate ({', '.join(AGGREGATES)})",
                                   where=f"select[{i}]"))  # fmt: skip
                continue
            arg = call.group(2)
            if arg in (None, "*", obj):
                if fn != "count":
                    bad.append(Problem(f"{fn}() needs a path", where=f"select[{i}]"))
                items.append(Item(text, fn, None))
                continue
            ref = resolve(arg, f"select[{i}]")
            if ref is not None:
                if fn in ("sum", "avg") and ref.prop and _type(spec, ref) not in _NUMERIC:
                    bad.append(Problem(f"{fn}({arg}): {arg} is {_type(spec, ref)}, not a number",
                                       where=f"select[{i}]"))  # fmt: skip
                if ref.prop is None and fn not in ("count", "count_distinct"):
                    bad.append(Problem(f"{fn}({arg}): {arg} is an object; name a property of it",
                                       where=f"select[{i}]"))  # fmt: skip
                items.append(Item(text, fn, ref))
            continue
        ref = resolve(text, f"select[{i}]")
        if ref is not None:
            if (msg := _whole(spec, ref, text)) is not None:
                bad.append(Problem(msg, where=f"select[{i}]"))
                continue
            items.append(Item(text, None, ref))

    conds: List[Cond] = []
    wheres = [part for raw in _list(query.get("where")) for part in _split_and(raw)]
    for i, raw in enumerate(wheres):
        parsed = _condition(raw)
        if isinstance(parsed, str):
            bad.append(Problem(parsed, where=f"where[{i}]"))
            continue
        path, op, value, text = parsed
        ref = resolve(path, f"where[{i}]")
        if ref is None:
            continue
        if ref.prop is None:
            target = spec.objects[ref.target]
            if target.composite and op not in ("is null", "is not null"):
                bad.append(Problem(_whole(spec, ref, path) or "", where=f"where[{i}]"))
                continue
            ref = PathRef(ref.root, ref.hops, target.key_parts[0])
        value, msg = _value(spec, ref, op, value)
        if msg:
            bad.append(Problem(msg, where=f"where[{i}]"))
            continue
        conds.append(Cond(text, ref, op, value))

    grouped = any(it.fn for it in items)
    order: List[Tuple[Union[int, PathRef], bool]] = []
    texts = [it.text.replace(" ", "") for it in items]
    for i, raw in enumerate(_list(query.get("order_by"))):
        if isinstance(raw, dict):
            text, desc = str(raw.get("path", "")), bool(raw.get("desc"))
        else:
            text, desc = str(raw).strip(), False
            if text.startswith("-"):
                text, desc = text[1:].strip(), True
            low = text.lower()
            for suffix, d in ((" desc", True), (" asc", False)):
                if low.endswith(suffix):
                    text, desc = text[: -len(suffix)].strip(), d
        key = text.replace(" ", "")
        if key in texts:
            order.append((texts.index(key) + 1, desc))
            continue
        if _CALL.match(text):
            bad.append(
                Problem(f"order by {text!r}: put it in select first", where=f"order_by[{i}]")
            )
            continue
        ref = resolve(text, f"order_by[{i}]")
        if ref is None:
            continue
        if (msg := _whole(spec, ref, text)) is not None:
            bad.append(Problem(msg, where=f"order_by[{i}]"))
            continue
        if grouped:
            bad.append(Problem(f"order by {text!r}: with aggregates, order by a select item",
                               where=f"order_by[{i}]"))  # fmt: skip
            continue
        order.append((ref, desc))

    limit = query.get("limit", 50)
    try:
        limit = max(1, min(int(limit if limit is not None else 50), MAX_LIMIT))
    except (TypeError, ValueError):
        bad.append(Problem(f"limit {limit!r} is not a number", where="limit"))
        limit = 50
    if bad:
        raise QueryError(bad)
    return Plan(obj, tuple(items), tuple(conds), tuple(order), limit)


def _whole(spec: Spec, ref: PathRef, text: str) -> Optional[str]:
    """Why a path ending on an object with a composite key cannot be read as one value."""
    target = spec.objects[ref.target]
    if ref.prop is not None or not target.composite:
        return None
    parts = ", ".join(target.key_parts)
    return f"{text}: {ref.target}'s key is ({parts}); name a property of it, or count() it"


def _list(value: Any) -> List[Any]:
    if value is None or value == "":
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _object_named(spec: Spec, word: str) -> Optional[str]:
    low = word.lower().rstrip("s")
    for name, o in spec.objects.items():
        if low == name.lower() or low in (a.lower().rstrip("s") for a in o.aliases):
            return name
    return None


def _no(what: str, name: str, known) -> str:
    import difflib

    known = list(known)
    near = difflib.get_close_matches(name, known, n=2, cutoff=0.5)
    hint = f"; did you mean {' or '.join(map(repr, near))}?" if near else ""
    from operonx_ontology.tools import ENUM_MAX

    if len(known) > ENUM_MAX:  # too many to list: describe finds them
        return f"no {what}{hint} ({len(known)} of them: describe finds them)"
    return f"no {what}{hint} (there are: {', '.join(known)})"


def _type(spec: Spec, ref: PathRef) -> str:
    return spec.objects[ref.target].properties[ref.prop].type


def _literal(text: str) -> Any:
    text = text.strip()
    low = text.lower()
    if low in ("null", "none"):
        return None
    if low in ("true", "false"):
        return low == "true"
    try:
        return ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return text.strip("'\"")


_AND = re.compile(r"\s+and\s+", re.IGNORECASE)


def _split_and(raw: Any) -> List[Any]:
    """``"a = 1 AND b > 2"`` → two conditions; an ``and`` inside quotes or a
    ``between`` stays where it is."""
    if not isinstance(raw, str):
        return [raw]
    pieces, start = [], 0
    for m in _AND.finditer(raw):
        before = raw[: m.start()]
        if before.count("'") % 2 or before.count('"') % 2:
            continue  # inside a quoted value
        pieces.append(raw[start : m.start()])
        start = m.end()
    pieces.append(raw[start:])
    out: List[str] = []
    for piece in pieces:
        if out and (not _COND.match(piece) or re.search(r"\bbetween\s+\S+\s*$", out[-1], re.I)):
            out[-1] = f"{out[-1]} and {piece}"
        else:
            out.append(piece)
    return out


def _condition(raw: Any):
    if isinstance(raw, dict):
        if "path" not in raw:
            return "a condition is 'path op value' or {path, op, value}"
        op = str(raw.get("op", "=")).lower().strip()
        if op not in OPS:
            return f"unknown op {op!r} (ops: {', '.join(OPS)})"
        return str(raw["path"]), op, raw.get("value"), f"{raw['path']} {op} {raw.get('value')!r}"
    if isinstance(raw, (list, tuple)) and len(raw) in (2, 3):
        return _condition(
            {"path": raw[0], "op": raw[1], "value": raw[2] if len(raw) == 3 else None}
        )
    text = str(raw)
    m = _COND.match(text)
    if not m:
        return (
            f"cannot read the condition {text!r}: write 'path op value', e.g. \"status = 'open'\" "
            f"(ops: {', '.join(OPS)})"
        )
    path, op, rest = m.group(1), " ".join(m.group(2).lower().split()), m.group(3)
    if re.search(r"\(\s*select\b", rest, re.IGNORECASE):
        return (
            f"{text!r}: a value is a literal, not a subquery. For the highest or lowest, "
            "order_by ['-path'] with limit 1; otherwise query the value first, then use it"
        )
    if op in ("is null", "is not null"):
        return path, op, None, text
    if op == "between":
        parts = re.split(r"\s+and\s+", rest, flags=re.IGNORECASE)
        value = [_literal(p) for p in parts] if len(parts) == 2 else _literal(rest)
        return path, op, value, text
    return path, op, _literal(rest), text


def _value(spec: Spec, ref: PathRef, op: str, value: Any) -> Tuple[Any, Optional[str]]:
    """Coerce a value to the property's type and enum; a message when it cannot be."""
    prop = spec.objects[ref.target].properties[ref.prop]
    name = f"{ref.target}.{ref.prop}"
    if op in ("is null", "is not null"):
        return None, None
    if op in ("in", "not in", "between"):
        if not isinstance(value, (list, tuple)):
            value = [value] if op != "between" else value
        if op == "between" and (not isinstance(value, (list, tuple)) or len(value) != 2):
            return value, f'between takes two values: "{ref.prop} between 1 and 9"'
        out = []
        for v in value:
            got, msg = _one(prop, name, v)
            if msg:
                return value, msg
            out.append(got)
        return out, None
    if op in ("contains", "startswith", "like"):
        return str(value), None
    return _one(prop, name, value)


def _one(prop, name: str, v: Any) -> Tuple[Any, Optional[str]]:
    if v is None:
        return None, None
    if prop.enum:
        for e in prop.enum:
            if str(e).lower() == str(v).lower():
                return e, None
        return v, f"{name} is one of {', '.join(map(str, prop.enum))}, not {v!r}"
    if prop.type in _NUMERIC and isinstance(v, str):
        try:
            return (int(v) if prop.type == "int" else float(v)), None
        except ValueError:
            return v, f"{name} is a number ({prop.type}), not {v!r}"
    if prop.type in ("str", "date", "datetime") and not isinstance(v, str):
        return str(v), None
    return v, None


# -- SQL -------------------------------------------------------------------------------------


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def obj_table(name: str) -> str:
    return _q(f"o__{name}")


def link_table(name: str) -> str:
    return _q(f"l__{name}")


class _Joins:
    def __init__(self, spec: Spec, root: str, prefix: str = "t"):
        self.spec = spec
        self.prefix = prefix
        self.alias: Dict[Tuple[str, ...], str] = {(): f"{prefix}0"}
        self.sql: List[str] = []
        self.objects = {root}
        self.links: set = set()
        self.many = False

    def of(self, ref: PathRef) -> str:
        for i in range(1, len(ref.hops) + 1):
            key = tuple(h.name for h in ref.hops[:i])
            if key in self.alias:
                continue
            hop = ref.hops[i - 1]
            parent = self.alias[key[:-1]]
            n = len(self.alias)
            t = f"{self.prefix}{n}"
            link = self.spec.links[hop.link]
            # a link's ends that it joins on have one key column (the loader says so)
            here = self.spec.objects[hop.source].key_parts[0]
            there = self.spec.objects[hop.target].key_parts[0]
            self.objects.add(hop.target)
            if link.via:
                on = (
                    f"{t}.{_q(there)} = {parent}.{_q(link.via)}"
                    if hop.forward
                    else f"{t}.{_q(link.via)} = {parent}.{_q(here)}"
                )
                self.sql.append(f"LEFT JOIN {obj_table(hop.target)} AS {t} ON {on}")
            else:
                p = f"{self.prefix}p{n}"
                mine, other = ("src", "dst") if hop.forward else ("dst", "src")
                self.links.add(hop.link)
                self.sql.append(
                    f"LEFT JOIN {link_table(hop.link)} AS {p} ON {p}.{mine} = {parent}.{_q(here)}"
                )
                target = obj_table(hop.target)
                self.sql.append(f"LEFT JOIN {target} AS {t} ON {t}.{_q(there)} = {p}.{other}")
            self.many = self.many or hop.many
            self.alias[key] = t
        return self.alias[tuple(h.name for h in ref.hops)]

    def col(self, ref: PathRef) -> str:
        """The column of ``ref``'s property; of an object, its key (the first part of a
        composite one, which is enough to test for none)."""
        prop = ref.prop or self.spec.objects[ref.target].key_parts[0]
        return f"{self.of(ref)}.{_q(prop)}"

    def ident(self, ref: PathRef) -> str:
        """One value per instance ``ref`` ends on, to count distinct: its key, or a
        composite key's parts joined as text."""
        return identity(self.of(ref), self.spec.objects[ref.target].key_parts)


#: Joins a composite key's parts into one text: a character no key holds.
_SEP = "\x1f"


def identity(alias: str, parts: Sequence[str]) -> str:
    """``t0."id"``, or a composite key as one text (``||``: SQLite, Postgres)."""
    if len(parts) == 1:
        return f"{alias}.{_q(parts[0])}"
    return f" || '{_SEP}' || ".join(f"CAST({alias}.{_q(p)} AS TEXT)" for p in parts)


def _text_if_date(spec: Spec, ref: PathRef, col: str) -> str:
    """A date compares as text: SQLite gives a DATE column numeric affinity, so
    ``birth_date < '1950'`` would compare the text dates with the number 1950."""
    if ref.prop and _type(spec, ref) in ("date", "datetime"):
        return f"CAST({col} AS TEXT)"
    return col


def _cond_sql(col: str, c: Cond, mark: str, params: List[Any]) -> str:
    op, v = c.op, c.value
    if op in ("=", "==") and v is None or op == "is null":
        return f"{col} IS NULL"
    if op in ("!=", "<>") and v is None or op == "is not null":
        return f"{col} IS NOT NULL"
    if op in ("=", "=="):
        params.append(v)
        return f"{col} = {mark}"
    if op in ("!=", "<>"):
        params.append(v)
        return f"({col} <> {mark} OR {col} IS NULL)"
    if op in ("<", "<=", ">", ">="):
        params.append(v)
        return f"{col} {op} {mark}"
    if op in ("in", "not in"):
        if not v:
            return "1=0" if op == "in" else "1=1"
        params.extend(v)
        marks = ", ".join(mark for _ in v)
        return f"{col} {'NOT IN' if op == 'not in' else 'IN'} ({marks})"
    if op == "between":
        params.extend(v)
        return f"{col} BETWEEN {mark} AND {mark}"
    pattern = {"contains": f"%{v}%", "startswith": f"{v}%", "like": v}[op]
    params.append(pattern.lower())
    return f"LOWER({col}) LIKE {mark}"


def compile_sql(spec: Spec, p: Plan, mark: str = "?") -> Tuple[str, List[Any], set, set]:
    """``(sql, params, objects, links)``: the query's body (no WITH) and the
    bindings it reads."""
    j = _Joins(spec, p.object)
    params: List[Any] = []
    cols = []
    for it in p.items:
        if it.fn is None:
            cols.append(j.col(it.ref))
        elif it.ref is None:
            cols.append(f"COUNT(DISTINCT {identity('t0', spec.objects[p.object].key_parts)})")
        elif it.ref.prop is None:
            cols.append(f"COUNT(DISTINCT {j.ident(it.ref)})")
        elif it.fn == "count_distinct":
            cols.append(f"COUNT(DISTINCT {j.col(it.ref)})")
        else:
            cols.append(f"{it.fn.upper()}({j.col(it.ref)})")
    used = {tuple(h.name for h in it.ref.hops) for it in p.items if it.ref is not None}
    used |= {tuple(h.name for h in r.hops) for r, _ in p.order if isinstance(r, PathRef)}

    wheres: List[str] = []
    # Listing a to-many path's items gives a row per item: an object with none has no row
    # (agents and the policies they sold lists agents who sold one). Aggregates keep them.
    for it in p.items:
        if it.fn is None and it.ref is not None and it.ref.many:
            last = max(i for i, h in enumerate(it.ref.hops) if h.many)
            sub = PathRef(it.ref.root, it.ref.hops[: last + 1], None)
            if (cond := f"{j.col(sub)} IS NOT NULL") not in wheres:
                wheres.append(cond)
    objects, links = set(j.objects), set(j.links)
    for c in p.conds:
        hops = tuple(h.name for h in c.ref.hops)
        many_at = max((i + 1 for i, h in enumerate(c.ref.hops) if h.many), default=0)
        shared = any(u[:many_at] == hops[:many_at] for u in used) if many_at else True
        if shared:
            wheres.append(_cond_sql(_text_if_date(spec, c.ref, j.col(c.ref)), c, mark, params))
            continue
        # existence: roots that have a related row matching, without multiplying rows
        s = _Joins(spec, p.object, prefix="s")
        col = _text_if_date(spec, c.ref, s.col(c.ref))
        inner: List[Any] = []
        test = _cond_sql(col, c, mark, inner)
        parts = spec.objects[p.object].key_parts
        mine = ", ".join(f"s0.{_q(k)}" for k in parts)
        sub = f"SELECT {mine} FROM {obj_table(p.object)} AS s0 {' '.join(s.sql)} WHERE {test}"
        params.extend(inner)
        root = ", ".join(f"t0.{_q(k)}" for k in parts)
        wheres.append(f"({root}) IN ({sub})" if len(parts) > 1 else f"{root} IN ({sub})")
        objects |= s.objects
        links |= s.links

    orders = []
    for r, desc in p.order:
        expr = str(r) if isinstance(r, int) else j.col(r)
        orders.append(f"{expr} {'DESC' if desc else 'ASC'}")
    objects |= j.objects
    links |= j.links

    distinct = "DISTINCT " if j.many and not p.grouped else ""
    sql = f"SELECT {distinct}{', '.join(cols)} FROM {obj_table(p.object)} AS t0"
    if j.sql:
        sql += " " + " ".join(j.sql)
    if wheres:
        sql += " WHERE " + " AND ".join(wheres)
    if p.grouped:
        groups = [str(i + 1) for i, it in enumerate(p.items) if it.fn is None]
        if groups:
            sql += " GROUP BY " + ", ".join(groups)
    if orders:
        sql += " ORDER BY " + ", ".join(orders)
    sql += f" LIMIT {p.limit + 1}"
    return sql, params, objects, links


def columns(p: Plan) -> List[str]:
    return [it.text for it in p.items]


def with_clause(ctes: Sequence[Tuple[str, str]]) -> str:
    return "WITH " + ", ".join(f"{name} AS ({sql})" for name, sql in ctes) + " " if ctes else ""
