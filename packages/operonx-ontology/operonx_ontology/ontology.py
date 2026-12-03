"""The :class:`Ontology`: a checked spec plus the sources its bindings read."""

from __future__ import annotations

import datetime as _dt
import sqlite3
from typing import Any, Dict, List, Optional, Set

from operonx_ontology.errors import Problem, QueryError
from operonx_ontology.model import Binding, Spec
from operonx_ontology.query import (
    Result,
    columns,
    compile_sql,
    link_table,
    obj_table,
    plan,
    with_clause,
)
from operonx_ontology.source import Sources, binding_sql

__all__ = ["Ontology"]


class Ontology:
    """A checked ontology and the data sources its bindings name.

    Args:
        spec: The parsed ontology.
        sources: Source name → a DB-API connection, or a path to a SQLite
            file. Bindings name a source (``default`` when they do not).
        today: The date rules read as today (``today()``, ``days_since``);
            the real date when None.
    """

    def __init__(
        self,
        spec: Spec,
        sources: Optional[Dict[str, Any]] = None,
        today: Optional[_dt.date] = None,
    ):
        self.spec = spec
        self.today = today
        self.sources = Sources(sources)
        self._mem: Optional[sqlite3.Connection] = None
        self._copied: Set[str] = set()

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
        binds = self._binds(objects, links)
        names = {b.source for b in binds.values()}
        src = next(iter(names)) if len(names) == 1 else None
        mark = (
            self.sources.mark(src) if src and all(binding_sql(b) for b in binds.values()) else None
        )
        if mark:
            if mark != "?":
                sql, params, _, _ = compile_sql(self.spec, p, mark=mark)
            ctes = []
            for name, b in binds.items():
                body = binding_sql(b)
                ctes.append((name, body.replace("%", "%%") if mark == "%s" else body))
            full = with_clause(ctes) + sql
            _, rows = self.sources.run(src, full, params)
        else:
            mem = self._materialize(binds)
            full = sql
            rows = [tuple(r) for r in mem.execute(sql, params).fetchall()]
        return Result(columns(p), rows[: p.limit], len(rows) > p.limit, full)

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
        from operonx_ontology.actions import run_call

        return run_call(self, action, key, params, approved)

    # -- extracting ---------------------------------------------------------------------------

    def extract(self, docs, llm, **kw: Any):
        """Read ``docs`` with ``llm`` into the object types' tables
        (:mod:`operonx_ontology.extract`); returns an
        :class:`~operonx_ontology.extract.Extraction`.

        Experimental: on the O4 benchmark ``kb.ask`` answered more questions
        on every type (docs/ONTOLOGY_PLAN.md, O4); the API may change.

        Args:
            docs: Paths, ``(name, text)`` pairs or texts.
            llm: A callable from a prompt to the model's text, sync or async.
            into: The SQLite file to write (default: the ``default`` source).
            objects: Only these object types.
            chunk_chars: A longer document is read in parts of this size.
            concurrency: Model calls at once.
            schema: Ask the model server to enforce the answer's JSON schema
                (:func:`~operonx_ontology.extract.json_schema`); ``llm`` then
                takes ``schema=`` (``llm_fn`` does).
        """
        import asyncio

        return asyncio.run(self.aextract(docs, llm, **kw))

    async def aextract(self, docs, llm, **kw: Any):
        """:meth:`extract` from async code."""
        from operonx_ontology.extract import run

        return await run(self, docs, llm, **kw)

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
