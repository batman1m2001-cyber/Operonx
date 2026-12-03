"""The :class:`Ontology`: a checked spec plus the sources its bindings read."""

from __future__ import annotations

import copy
import datetime as _dt
import logging
import sqlite3
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from operonx_ontology.errors import Problem, QueryError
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
    """

    def __init__(
        self,
        spec: Spec,
        sources: Optional[Dict[str, Any]] = None,
        today: Optional[_dt.date] = None,
        on_act: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self.spec = spec
        self.today = today
        self.sources = Sources(sources)
        self.on_act = on_act
        #: Who is calling, for the action record (:meth:`scoped` sets it).
        self.actor: Optional[str] = None
        self._scope: Dict[str, List[Tuple[str, Any]]] = {}
        self._root = self  # a scoped view reads the same in-memory copies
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
        objects = self._seen_through(objects, links)
        binds = self._binds(objects, links)
        names = {b.source for b in binds.values()}
        src = next(iter(names)) if len(names) == 1 else None
        mark = (
            self.sources.mark(src) if src and all(binding_sql(b) for b in binds.values()) else None
        )
        if mark:
            if mark != "?":
                sql, params, _, _ = compile_sql(self.spec, p, mark=mark)

            def body(name: str) -> str:
                text = binding_sql(binds[name])
                return text.replace("%", "%%") if mark == "%s" else text

            ctes, head = self._ctes(objects, links, body, mark, every=True)
            full = with_clause(ctes) + sql
            _, rows = self.sources.run(src, full, head + list(params))
        else:
            mem = self._materialize(binds)
            ctes, head = self._ctes(
                objects,
                links,
                lambda name: f"SELECT * FROM main.{name.split('(')[0]}",
                "?",
                every=False,
            )
            full = with_clause(ctes) + sql
            rows = [tuple(r) for r in mem.execute(full, head + list(params)).fetchall()]
        return Result(columns(p), rows[: p.limit], len(rows) > p.limit, full)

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
            if not cols:
                cols = ["_empty"]
            quoted = ", ".join('"' + c.replace('"', '""') + '"' for c in cols)
            self._mem.execute(f"CREATE TABLE {table} ({quoted})")
            marks = ", ".join("?" for _ in cols)
            self._mem.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
            self._copied.add(name)
        return self._mem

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
    ) -> List[Problem]:
        """With a query: every issue it has against the ontology (empty when
        it can run). With ``action=``: every rule the call on instance ``key``
        breaks (empty when it may run). Without either: run every binding once
        and report the columns a property names that its binding does not give."""
        if action is not None:
            from operonx_ontology.actions import check_call

            return check_call(self, action, key, params)[0]
        if query is not None:
            try:
                plan(self.spec, query)
            except QueryError as exc:
                return list(exc.issues)
            return []
        bad: List[Problem] = []
        for name, obj in self.spec.objects.items():
            where = f"objects.{name}.bind"
            if obj.bind is None:
                continue
            cols = self._columns(obj.bind, where, bad)
            if cols is None:
                continue
            missing = [p for p in obj.properties if p not in cols]
            if missing:
                bad.append(Problem(f"{name}: the binding gives no column {', '.join(missing)} "
                                   f"(it gives: {', '.join(cols)})", where=where))  # fmt: skip
        for name, link in self.spec.links.items():
            if link.bind is None:
                continue
            where = f"links.{name}.bind"
            cols = self._columns(link.bind, where, bad)
            if cols is not None and len(cols) < 2:
                bad.append(Problem(f"link {name}: a bind returns key pairs (from key, to key); "
                                   f"it gives {len(cols)} column(s)", where=where))  # fmt: skip
        return bad

    def _columns(self, b: Binding, where: str, bad: List[Problem]) -> Optional[List[str]]:
        try:
            sql = binding_sql(b)
            if sql is None:
                return self.sources.rows(b)[0]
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
