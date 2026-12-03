"""Running bindings: a source name → a DB-API connection, a binding → rows.

A source is a DB-API connection, or a path to a SQLite file (opened
read-only on first use). A ``python`` binding is ``module:function``,
called with no arguments, returning an iterable of dicts (an object's
rows) or of pairs (a link's key pairs).
"""

from __future__ import annotations

import importlib
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from operonx_ontology.model import Binding

__all__ = ["Sources", "binding_sql"]

#: DB-API paramstyles a pushed-down query can be written in.
_MARKS = {"qmark": "?", "format": "%s", "pyformat": "%s"}


def binding_sql(b: Binding) -> Optional[str]:
    """The binding as one SQL query, or ``None`` for a python binding."""
    if b.table:
        return f'SELECT * FROM "{b.table}"'
    return b.sql.strip().rstrip(";") if b.sql else None


class Sources:
    """The named sources of one ontology, opened lazily."""

    def __init__(self, given: Optional[Dict[str, Any]] = None):
        self._given = dict(given or {})
        self._open: Dict[str, Any] = {}

    def names(self) -> List[str]:
        return list(self._given)

    def connection(self, name: str) -> Any:
        if name in self._open:
            return self._open[name]
        if name not in self._given:
            known = ", ".join(self._given) or "none"
            raise LookupError(f"no source {name!r} (sources: {known}); pass sources={{...}}")
        value = self._given[name]
        if isinstance(value, (str, Path)):
            path = Path(value)
            if not path.exists():
                raise FileNotFoundError(f"source {name!r}: no file {path}")
            value = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        self._open[name] = value
        return value

    def mark(self, name: str) -> Optional[str]:
        """The parameter mark of the source's driver, or ``None`` when the
        query must run on a materialized copy instead."""
        conn = self.connection(name)
        if isinstance(conn, sqlite3.Connection):
            return "?"
        module = sys.modules.get(type(conn).__module__.split(".")[0])
        return _MARKS.get(getattr(module, "paramstyle", ""))

    def run(
        self, name: str, sql: str, params: Optional[Sequence[Any]] = None
    ) -> Tuple[List[str], List[tuple]]:
        """Run ``sql``. With no ``params`` the text is sent as written: a ``%``
        in a binding is not a parameter mark to a ``%s`` driver."""
        cur = self.connection(name).cursor()
        try:
            if params is None:
                cur.execute(sql)
            else:
                cur.execute(sql, tuple(params))
            cols = [d[0] for d in cur.description or ()]
            return cols, [tuple(r) for r in cur.fetchall()]
        finally:
            cur.close()

    def rows(self, b: Binding) -> Tuple[List[str], List[tuple]]:
        """Every row a binding gives, with its column names."""
        sql = binding_sql(b)
        if sql is not None:
            return self.run(b.source, sql)
        return _python_rows(b.python)

    def close(self) -> None:
        for name, conn in self._open.items():
            if not isinstance(self._given.get(name), (str, Path)):
                continue  # the caller's connection is the caller's to close
            conn.close()
        self._open.clear()


def python_target(target: str) -> Any:
    """The function a ``module:function`` string names."""
    module, _, attr = target.partition(":")
    return getattr(importlib.import_module(module), attr)


def _python_rows(target: str) -> Tuple[List[str], List[tuple]]:
    got: Iterable[Any] = python_target(target)()
    rows = list(got)
    if not rows:
        return [], []
    if isinstance(rows[0], dict):
        cols = list(rows[0])
        return cols, [tuple(r.get(c) for c in cols) for r in rows]
    width = len(rows[0])
    return [f"c{i}" for i in range(width)], [tuple(r) for r in rows]
