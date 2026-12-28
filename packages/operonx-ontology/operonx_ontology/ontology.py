"""The :class:`Ontology`: a checked spec plus the sources its bindings read."""

from __future__ import annotations

import copy
import datetime as _dt
import difflib
import logging
import sqlite3
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from operonx_ontology.errors import Problem, QueryError
from operonx_ontology.loader import check_function_names
from operonx_ontology.model import Binding, Spec
from operonx_ontology.query import (
    Result,
    _one,
    _q,
    columns,
    compile_sql,
    link_table,
    obj_table,
    plan,
    with_clause,
)
from operonx_ontology.source import Sources, binding_sql

__all__ = ["Ontology"]

_LOG = logging.getLogger(__name__)


class Ontology:
    """A checked ontology and the data sources its bindings name.

    Args:
        spec: The parsed ontology.
        sources: Source name → a DB-API connection, or a path to a SQLite
            file. Bindings name a source (``default`` when they do not).
        today: The date rules read as today (``today()``, ``days_since``);
            the real date when None.
        on_act: Called with one record (a dict) for every :meth:`act` call,
            run or refused: ``at``, ``actor``, ``action``, ``key``,
            ``params``, ``outcome`` (``done`` / ``refused`` / ``failed``),
            then ``result``, ``reasons`` or ``error``.
        functions: The project's own rule functions, by the name a rule
            calls; the same ones the spec was parsed with.

    Raises:
        OntologyError: a function that is not a name, shadows a built-in or
            is not callable.
    """

    def __init__(
        self,
        spec: Spec,
        sources: Optional[Dict[str, Any]] = None,
        today: Optional[_dt.date] = None,
        on_act: Optional[Callable[[Dict[str, Any]], None]] = None,
        functions: Optional[Mapping[str, Callable[..., Any]]] = None,
    ):
        check_function_names(functions, spec.name)
        self.functions: Dict[str, Callable[..., Any]] = dict(functions or {})
        self.spec = spec
        self.today = today
        self.sources = Sources(sources)
        self.on_act = on_act
        #: Who is calling, for the action record (:meth:`scoped` sets it).
        self.actor: Optional[str] = None
        self._scope: Dict[str, List[Tuple[str, Any]]] = {}
        self._root = self  # a scoped view reads the same in-memory copies
        self._zone: Optional[str] = None  # set on a zone(path) view
        self._mem: Optional[sqlite3.Connection] = None
        self._copied: Set[str] = set()

    def scoped(self, scope: Dict[str, Dict[str, Any]], actor: Optional[str] = None) -> "Ontology":
        """The same ontology for one caller, who sees only some rows::

            mine = o.scoped({"Order": {"customer_id": 7}, "Item": {"order": ...}}, actor="ann")

        ``{"customer_id": 7}`` keeps the rows where that property is 7;
        ``{"order": ...}`` keeps the rows whose ``order`` (a ``via`` link)
        leads to a row the caller sees. Every query, link step and action of
        the returned ontology passes through these conditions. An object
        type not named stays open, so name every type that holds a caller's
        rows. Scoping again only narrows.

        Raises:
            QueryError: a name that is not an object type, a property or a
                ``via`` link of it.
        """
        bad: List[Problem] = []
        added: Dict[str, List[Tuple[str, Any]]] = {}
        for name, conds in scope.items():
            obj = self.spec.objects.get(name)
            if obj is None:
                bad.append(
                    Problem(f"no object type {name!r} (objects: {', '.join(self.spec.objects)})")
                )
                continue
            for field, value in conds.items():
                link = self.spec.links.get(field)
                if value is ...:
                    if link is None or link.from_ != name or not link.via:
                        bad.append(Problem(f"{name}.{field}: ... needs a via link from {name}"))
                elif field not in obj.properties:
                    bad.append(Problem(f"{name} has no property {field!r}"))
                else:
                    value, msg = _one(obj.properties[field], field, value)
                    if msg:
                        bad.append(Problem(msg, where=f"{name}.{field}"))
                added.setdefault(name, []).append((field, value))
        if bad:
            raise QueryError(bad)
        view = copy.copy(self)
        view._scope = {n: self._scope.get(n, []) + added.get(n, []) for n in {*self._scope, *added}}
        view.actor = actor if actor is not None else self.actor
        return view

    def zone(self, path: str) -> "Ontology":
        """The ontology as zone ``path`` sees it::

            ins = o.zone("insurance")          # or "retail.lending"

        It is named ``path``. Its object types are the zone's and those of the
        zones below it, the types one link away, the links that touch the
        zone's types and the actions on them. Its context and tools show only
        the zone's own types (``spec.outside`` are the others, which a query
        may still step into); data, sources and scoping are shared with this one.

        Raises:
            QueryError: no zone ``path`` (with the closest names).
        """
        s = self.spec
        if path not in s.zones:
            near = difflib.get_close_matches(path, list(s.zones), n=3)
            hint = f"; did you mean {', '.join(near)}?" if near else ""
            known = (
                "no zones: the ontology is one file" if not s.zones else f"zones: {len(s.zones)}"
            )
            raise QueryError([Problem(f"no zone {path!r} ({known}){hint}")])
        mine = set(s.in_zone(path))
        links = {n: k for n, k in s.links.items() if k.from_ in mine or k.to in mine}
        keep = mine | {e for k in links.values() for e in (k.from_, k.to)}
        below = path + "."
        sub = Spec.model_validate(
            {
                "ontology": path,
                "description": s.zones[path].description or s.description,
                "objects": {n: o for n, o in s.objects.items() if n in keep},
                "links": links,
                "actions": {n: a for n, a in s.actions.items() if a.on in mine},
                "zones": {p: z for p, z in s.zones.items() if p == path or p.startswith(below)},
                "zone_of": {n: z for n, z in s.zone_of.items() if n in keep},
            }
        )
        view = copy.copy(self)
        view.spec, view._zone = sub, path
        return view

    @property
    def name(self) -> str:
        return self.spec.name

    def __repr__(self) -> str:
        s = self.spec
        return (
            f"<Ontology {s.name}: {len(s.objects)} objects, {len(s.links)} links, "
            f"{len(s.actions)} actions>"
        )

    # -- reading -------------------------------------------------------------------------------

    def query(self, query: Dict[str, Any]) -> Result:
        """Run a structured query (:mod:`operonx_ontology.query`).

        Raises:
            QueryError: the query does not fit the ontology; every issue,
                each with a hint.
        """
        p = plan(self.spec, query)
        sql, params, objects, links = compile_sql(self.spec, p)
        full, rows = self._execute(
            objects, links, sql, params, lambda mark: compile_sql(self.spec, p, mark=mark)[:2]
        )
        return Result(columns(p), rows[: p.limit], len(rows) > p.limit, full)

    def _execute(
        self,
        objects: Set[str],
        links: Set[str],
        sql: str,
        params: Any = (),
        again: Optional[Callable[[str], Tuple[str, Any]]] = None,
    ) -> Tuple[str, List[tuple]]:
        """Run SQL written over the object and link tables: on the source when
        one source gives every binding as SQL, else on the in-memory copy.
        ``again(mark)`` rewrites it for a driver whose parameter mark is not ``?``."""
        objects = self._seen_through(objects, links)
        binds = self._binds(objects, links)
        names = {b.source for b in binds.values()}
        src = next(iter(names)) if len(names) == 1 else None
        mark = (
            self.sources.mark(src) if src and all(binding_sql(b) for b in binds.values()) else None
        )
        if mark:
            if mark != "?" and again:
                sql, params = again(mark)

            def body(name: str) -> str:
                text = binding_sql(binds[name])
                return text.replace("%", "%%") if mark == "%s" else text

            ctes, head = self._ctes(objects, links, body, mark, every=True)
            full = with_clause(ctes) + sql
            return full, self.sources.run(src, full, head + list(params))[1]
        mem = self._materialize(binds)
        ctes, head = self._ctes(
            objects, links, lambda name: f"SELECT * FROM main.{name.split('(')[0]}", "?", False
        )
        full = with_clause(ctes) + sql
        return full, [tuple(r) for r in mem.execute(full, head + list(params)).fetchall()]

    def _seen_through(self, objects: Set[str], links: Set[str]) -> Set[str]:
        """``objects`` plus the scoped types their conditions read: the ends
        of a link table, and the type a ``...`` condition leads to."""
        out = set(objects)
        todo = list(out) + [
            end
            for name in links
            for end in (self.spec.links[name].from_, self.spec.links[name].to)
            if end in self._scope
        ]
        while todo:
            name = todo.pop()
            out.add(name)
            for field, value in self._scope.get(name, []):
                if value is ... and self.spec.links[field].to not in out:
                    todo.append(self.spec.links[field].to)
        return out

    def _ctes(
        self,
        objects: Set[str],
        links: Set[str],
        body: Callable[[str], str],
        mark: str,
        every: bool,
    ) -> Tuple[List[Tuple[str, str]], List[Any]]:
        """The tables a query reads, as CTEs: each binding (``every``, when
        the query runs on the source), and for a scoped type the rows this
        caller sees. A type comes after the types its conditions read."""
        ctes: List[Tuple[str, str]] = []
        head: List[Any] = []
        done: Set[str] = set()

        def keys(name: str) -> str:
            return f"(SELECT {_q(self.spec.objects[name].key)} FROM {obj_table(name)})"

        def emit(name: str) -> None:
            if name in done:
                return
            done.add(name)
            conds = []
            for field, value in self._scope.get(name, []):
                if value is ...:
                    link = self.spec.links[field]
                    emit(link.to)
                    conds.append(f"s.{_q(link.via)} IN {keys(link.to)}")
                else:
                    conds.append(f"s.{_q(field)} = {mark}")
                    head.append(value)
            table = obj_table(name)
            if conds:
                ctes.append(
                    (table, f"SELECT * FROM ({body(table)}) AS s WHERE {' AND '.join(conds)}")
                )
            elif every:
                ctes.append((table, body(table)))

        for name in sorted(objects):
            emit(name)
        for name in sorted(links):
            link, table = self.spec.links[name], f"{link_table(name)}(src, dst)"
            conds = [
                f"{col} IN {keys(end)}"
                for col, end in (("src", link.from_), ("dst", link.to))
                if end in self._scope
            ]
            if conds:
                raw = _q(f"lr__{name}")
                ctes.append((f"{raw}(src, dst)", body(table)))
                ctes.append((table, f"SELECT src, dst FROM {raw} WHERE {' AND '.join(conds)}"))
            elif every:
                ctes.append((table, body(table)))
        return ctes, head

    def _binds(self, objects, links) -> Dict[str, Binding]:
        out: Dict[str, Binding] = {}
        bad = []
        for o in sorted(objects):
            b = self.spec.objects[o].bind
            if b is None:
                bad.append(Problem(f"{o} has no bind: there is no data for it"))
            else:
                out[obj_table(o)] = b
        for name in sorted(links):
            out[f"{link_table(name)}(src, dst)"] = self.spec.links[name].bind
        if bad:
            raise QueryError(bad)
        return out

    def _materialize(self, binds: Dict[str, Binding]) -> sqlite3.Connection:
        if self is not self._root:
            return self._root._materialize(binds)
        if self._mem is None:
            self._mem = sqlite3.connect(":memory:", check_same_thread=False)
        for name, b in binds.items():
            if name in self._copied:
                continue
            cols, rows = self.sources.rows(b)
            table = name.split("(")[0]
            if name.endswith("(src, dst)"):
                cols, rows = ["src", "dst"], [r[:2] for r in rows]
            if not cols:  # a python binding with no rows: an empty table of the type's own columns
                cols = self._declared(table) or ["_empty"]
            quoted = ", ".join('"' + c.replace('"', '""') + '"' for c in cols)
            self._mem.execute(f"CREATE TABLE {table} ({quoted})")
            marks = ", ".join("?" for _ in cols)
            self._mem.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
            self._copied.add(name)
        return self._mem

    def _declared(self, table: str) -> List[str]:
        """The properties of the type whose in-memory table is ``table`` (none for a link's)."""
        return next(
            (list(o.properties) for n, o in self.spec.objects.items() if obj_table(n) == table), []
        )

    def refresh(self) -> None:
        """Forget the in-memory copies of bindings (read them again next query)."""
        if self is not self._root:
            return self._root.refresh()
        if self._mem is not None:
            self._mem.close()
        self._mem, self._copied = None, set()

    # -- checking ------------------------------------------------------------------------------

    def check(
        self,
        query: Optional[Dict[str, Any]] = None,
        *,
        action: Optional[str] = None,
        key: Any = None,
        params: Optional[Dict[str, Any]] = None,
        zone: Optional[str] = None,
    ) -> List[Problem]:
        """With a query: every issue it has against the ontology (empty when
        it can run). With ``action=``: every rule the call on instance ``key``
        breaks (empty when it may run). Without either, the file against its
        data: a binding that fails or lacks a property's column, a key that is
        empty or repeated, a link value that points at no instance, a value
        outside a property's enum (a blank string counts as no value). With
        ``zone=``, only that zone's types and the links written in it (a
        :meth:`zone` view checks its own zone)."""
        if action is not None:
            from operonx_ontology.actions import check_call

            return check_call(self, action, key, params)[0]
        if query is not None:
            try:
                plan(self.spec, query)
            except QueryError as exc:
                return list(exc.issues)
            return []
        if self is not self._root:  # the data's faults are the same for every caller
            return self._root.check(zone=zone or self._zone)
        if zone is not None:
            self.zone(zone)  # raises on a zone that is not there
            mine: Set[str] = set(self.spec.in_zone(zone))
            links = {n for n, k in self.spec.links.items() if k.from_ in mine}
            ends = {e for n in links for e in (self.spec.links[n].from_, self.spec.links[n].to)}
        else:
            mine, links, ends = set(self.spec.objects), set(self.spec.links), set()
        bad: List[Problem] = []
        whole: Set[str] = set()  # the object types whose binding gives every property
        for name, obj in self.spec.objects.items():
            where = f"objects.{name}.bind"
            if obj.bind is None or name not in mine | ends:
                continue
            # A neighbour is read for the zone's links; its own faults are its zone's.
            given = bad if name in mine else []
            cols = self._columns(obj.bind, where, given, declared=list(obj.properties))
            if cols is None:
                continue
            missing = [p for p in obj.properties if p not in cols]
            if not missing:
                whole.add(name)
            elif name in mine:
                bad.append(Problem(f"{name}: the binding gives no column {', '.join(missing)} "
                                   f"(it gives: {', '.join(cols)})", where=where))  # fmt: skip
        for name, link in self.spec.links.items():
            if link.bind is None or name not in links:
                continue
            where = f"links.{name}.bind"
            cols = self._columns(link.bind, where, bad)
            if cols is not None and len(cols) < 2:
                bad.append(Problem(f"link {name}: a bind returns key pairs (from key, to key); "
                                   f"it gives {len(cols)} column(s)", where=where))  # fmt: skip
            elif cols is not None:
                whole.add(f"link:{name}")
        return bad + self._data_faults(whole, mine, links)

    def _data_faults(self, whole: Set[str], mine: Set[str], links: Set[str]) -> List[Problem]:
        """What the rows of the types ``mine`` and the links ``links`` hold
        that the file says they cannot."""
        bad: List[Problem] = []

        def ask(objects: Set[str], links: Set[str], sql: str, where: str) -> List[tuple]:
            try:
                return self._execute(objects, links, sql)[1]
            except Exception as exc:  # noqa: BLE001 - reported, with the place checked
                msg = f"could not be checked: {type(exc).__name__}: {exc}"
                bad.append(Problem(msg, where=where))
                return []

        def keys(name: str) -> str:
            key = _q(self.spec.objects[name].key)
            return f"(SELECT {key} FROM {obj_table(name)} WHERE {key} IS NOT NULL)"

        for name, obj in self.spec.objects.items():
            if name not in whole or name not in mine:
                continue
            t, k = obj_table(name), ", ".join(_q(p) for p in obj.key_parts)
            said = obj.key if not obj.composite else f"({', '.join(obj.key_parts)})"
            where = f"objects.{name}.key"
            full = " AND ".join(f"{_q(p)} IS NOT NULL" for p in obj.key_parts)
            sql = (
                f"SELECT COUNT(*), SUM(CASE WHEN {full} THEN 1 ELSE 0 END), "
                f"(SELECT COUNT(*) FROM (SELECT DISTINCT {k} FROM {t} WHERE {full}) AS d) FROM {t}"
            )
            for total, filled, distinct in ask({name}, set(), sql, where):
                filled = filled or 0
                if total > filled:
                    msg = f"{name}: {total - filled} row(s) have no {said} (the key)"
                    bad.append(Problem(msg, where=where))
                if filled > distinct:
                    sql = (
                        f"SELECT {k} FROM {t} WHERE {full} GROUP BY {k} HAVING COUNT(*) > 1 "
                        f"ORDER BY {k} LIMIT 3"
                    )
                    got = ask({name}, set(), sql, where)
                    eg = ", ".join(repr(r[0] if len(r) == 1 else tuple(r)) for r in got)
                    msg = f"{name}: {filled - distinct} row(s) repeat a {said} (the key)"
                    msg += f", e.g. {eg}"
                    bad.append(Problem(msg, where=where))
            for prop, spec in obj.properties.items():
                if not spec.enum:
                    continue
                c, where = _q(prop), f"objects.{name}.properties.{prop}"
                sql = (
                    f"SELECT {c}, COUNT(*) FROM {t} WHERE {c} IS NOT NULL "
                    f"GROUP BY {c} ORDER BY COUNT(*) DESC LIMIT 200"
                )
                allowed = {str(e).lower() for e in spec.enum} | {""}  # blank: no value
                got = ask({name}, set(), sql, where)
                out = [(v, n) for v, n in got if str(v).strip().lower() not in allowed]
                if out:
                    eg = ", ".join(f"{v!r} ({n})" for v, n in out[:5])
                    msg = (
                        f"{name}.{prop}: {sum(n for _, n in out)} row(s) hold a value outside "
                        f"the enum: {eg}"
                    )
                    bad.append(Problem(msg, where=where))
        for name, link in self.spec.links.items():
            if name not in links:
                continue
            ends = {link.from_, link.to}
            where = f"links.{name}"
            if link.via:
                if not ends <= whole:
                    continue
                v = _q(link.via)
                sql = (
                    f"SELECT COUNT(*), MIN({v}) FROM {obj_table(link.from_)} "
                    f"WHERE {v} IS NOT NULL AND {v} NOT IN {keys(link.to)}"
                )
                for n, eg in ask(ends, set(), sql, where):
                    if n:
                        msg = (
                            f"link {name}: {n} {link.from_} row(s) have a {link.via} that is "
                            f"no {link.to}, e.g. {eg!r}"
                        )
                        bad.append(Problem(msg, where=where))
            elif f"link:{name}" in whole and ends <= whole:
                for col, end in (("src", link.from_), ("dst", link.to)):
                    sql = (
                        f"SELECT COUNT(*), MIN({col}) FROM {link_table(name)} "
                        f"WHERE {col} IS NOT NULL AND {col} NOT IN {keys(end)}"
                    )
                    for n, eg in ask(ends, {name}, sql, where):
                        if n:
                            msg = f"link {name}: {n} pair(s) name a {end} that is not there"
                            msg += f", e.g. {eg!r}"
                            bad.append(Problem(msg, where=where))
        return bad

    def _columns(
        self, b: Binding, where: str, bad: List[Problem], declared: Sequence[str] = ()
    ) -> Optional[List[str]]:
        try:
            sql = binding_sql(b)
            if sql is None:
                cols, rows = self.sources.rows(b)
                # a python binding that gives no rows names no columns: nothing there to be wrong
                return cols if rows else list(declared)
            cols, _ = self.sources.run(b.source, f"WITH b AS ({sql}) SELECT * FROM b LIMIT 0")
            return cols
        except Exception as exc:  # noqa: BLE001 - reported, with the binding's place
            bad.append(Problem(f"the binding fails: {type(exc).__name__}: {exc}", where=where))
            return None

    # -- acting --------------------------------------------------------------------------------

    def act(
        self,
        action: str,
        key: Any,
        params: Optional[Dict[str, Any]] = None,
        *,
        approved: bool = False,
    ) -> Any:
        """Run ``action`` on the instance ``key``, after its rules pass.

        Args:
            approved: A person approved this call; required by an action
                declared ``approval: always``.

        Raises:
            ActionRefused: the rules refuse it (each broken rule's message),
                or it needs an approval it does not have.
        """
        from operonx_ontology.actions import ActionRefused, run_call

        try:
            result = run_call(self, action, key, params, approved)
        except ActionRefused as exc:
            self._record(action, key, params, "refused", reasons=[i.message for i in exc.issues])
            raise
        except Exception as exc:
            self._record(action, key, params, "failed", error=f"{type(exc).__name__}: {exc}")
            raise
        self._record(action, key, params, "done", result=result)
        return result

    def _record(self, action: str, key: Any, params: Any, outcome: str, **more: Any) -> None:
        if self.on_act is None:
            return
        at = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
        record = {"at": at, "actor": self.actor, "action": action, "key": key,
                  "params": dict(params or {}), "outcome": outcome, **more}  # fmt: skip
        try:
            self.on_act(record)
        except Exception:  # noqa: BLE001 - the action's own outcome stands
            _LOG.exception("on_act failed for %s", action)

    # -- for an agent --------------------------------------------------------------------------

    def context(self, question: str = "", budget: int = 1500) -> str:
        """The part of the ontology a question needs, as text within
        ``budget`` tokens (estimated)."""
        from operonx_ontology.context import render

        return render(self.spec, question, budget)

    def tools(self, actions: bool = True) -> list:
        """The read tools ``describe`` and ``query``, then one tool per action
        (:mod:`operonx_ontology.tools`)."""
        from operonx_ontology.tools import action_tools, read_tools

        return read_tools(self) + (action_tools(self) if actions else [])
