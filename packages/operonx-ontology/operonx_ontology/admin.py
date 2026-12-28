"""The admin app a studio's Ontology tab talks to: ``operonx-ontology/1``.

A studio never imports this package or a project. It asks a served ``asgi``
service for ``GET <path>/.well-known/operonx-ontology`` and speaks the HTTP
contract below, which is versioned (:data:`API`) so the two release apart.

    from operonx.app import ServiceOp, asgi, operon
    from operonx_ontology.admin import ontology_admin_app, record_to

    @operon
    def shop():  # the project's @operon, beside its other entries
        ServiceOp("ontology", asgi("/ontology", port=8022),
                  app=ontology_admin_app("shop.yaml", {"default": "shop.db"}, record="acts.jsonl"))

    o = onto.load("shop.yaml", sources=..., on_act=record_to("acts.jsonl"))  # the agent's own

The app only reads. It loads the file (or a directory of zones) again when
any of its files changes, so the studio shows an edit (a person's or an
assistant's) on its next request; a file that does not load is answered with
its problems, not an error.

======================================  ===========================================
``GET  /.well-known/operonx-ontology``  ``{"api", "name", "file", "ok"}``
``GET  /spec``                          objects, links, actions, ``zones``, ``zone_of``,
                                        load ``problems`` (each with its ``file``)
``POST /query``                         ``{"columns", "rows", "sql"}``; 400 ``issues``
``GET  /check``                         the file against its data: ``{"problems"}``
``GET  /record``                        ``?limit``: the newest action records
======================================  ===========================================

It is a plain ASGI app: the core's dependencies are enough.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import threading
from collections import deque
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from operonx_ontology.errors import OntologyError, Problem, QueryError
from operonx_ontology.loader import parse_path
from operonx_ontology.ontology import Ontology

__all__ = ["API", "ontology_admin_app", "record_to"]

API = "operonx-ontology/1"
_Record = Union[str, Path, Callable[[], List[Dict[str, Any]]], None]


def record_to(path: Union[str, Path]) -> Callable[[Dict[str, Any]], None]:
    """An ``on_act`` that appends each record to ``path`` as one JSON line."""
    lock = threading.Lock()

    def write(record: Dict[str, Any]) -> None:
        with lock, Path(path).open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    return write


def _problem(p: Problem) -> Dict[str, Any]:
    return {"where": p.where, "message": p.message, "line": p.line, "file": p.file}


def _stamp(path: Path) -> Any:
    """What changes when the file, or any YAML file of a zones directory, changes."""
    if path.is_dir():
        files = sorted(path.rglob("*.yaml"))
        stats = [f.stat() for f in files]
        return (
            len(files),
            max((s.st_mtime_ns for s in stats), default=0),
            sum(s.st_size for s in stats),
        )
    stat = path.stat()
    return (stat.st_mtime_ns, stat.st_size)


class _Admin:
    def __init__(
        self,
        file: Path,
        sources: Optional[Dict[str, Any]],
        today: Any,
        record: _Record,
        functions: Optional[Dict[str, Callable[..., Any]]] = None,
    ):
        self.file, self.sources, self.today, self.record = file, sources, today, record
        self.functions = functions
        self.lock = threading.Lock()  # one reader at a time: the sources are shared connections
        self.stamp: Any = None
        self.onto: Optional[Ontology] = None
        self.problems: List[Problem] = []

    def load(self) -> Optional[Ontology]:
        """The ontology as the file is now, or ``None`` with ``problems`` set."""
        try:
            stamp: Any = _stamp(self.file)
        except OSError:
            stamp = "missing"
        if stamp == self.stamp:
            return self.onto
        if self.onto is not None:
            self.onto.sources.close()
        self.stamp, self.onto, self.problems = stamp, None, []
        if stamp == "missing":
            self.problems = [Problem(f"no file {self.file}")]
            return None
        try:
            spec = parse_path(self.file, self.functions)
            self.onto = Ontology(spec, self.sources, self.today, functions=self.functions)
        except OntologyError as exc:
            self.problems = exc.problems
        return self.onto

    def well_known(self) -> Tuple[int, Dict[str, Any]]:
        o = self.load()
        name = o.name if o else self.file.stem
        return 200, {"api": API, "name": name, "file": self.file.name, "ok": o is not None}

    def spec(self) -> Tuple[int, Dict[str, Any]]:
        o = self.load()
        out: Dict[str, Any] = {"name": self.file.stem, "file": self.file.name, "ok": o is not None}
        out.update(objects={}, links={}, actions={}, problems=[_problem(p) for p in self.problems])
        if o is not None:
            out.update(o.spec.model_dump(by_alias=True, exclude_none=True, mode="json"))
            out["name"] = out.pop("ontology")
            for name, link in o.spec.links.items():
                out["links"][name]["many"] = link.to_many
            out["sources"] = o.sources.names()
        return 200, out

    def _loaded(self) -> Ontology:
        o = self.load()
        if o is None:
            raise OntologyError(self.problems, self.file.name)
        return o

    def query(self, body: Any) -> Tuple[int, Dict[str, Any]]:
        if not isinstance(body, dict):
            return 400, {"error": "a query is a JSON object", "issues": []}
        try:
            got = self._loaded().query(body)
        except QueryError as exc:
            return 400, {"error": str(exc), "issues": [str(i) for i in exc.issues]}
        return 200, {**got.as_dict(), "sql": got.sql}

    def check(self) -> Tuple[int, Dict[str, Any]]:
        return 200, {"problems": [_problem(p) for p in self._loaded().check()]}

    def records(self, limit: int) -> Tuple[int, Dict[str, Any]]:
        if self.record is None:
            return 200, {"kept": False, "records": []}
        if callable(self.record):
            rows = list(self.record())[-limit:]
        else:
            rows = []
            path = Path(self.record)
            if path.exists():
                with path.open(encoding="utf-8") as f:
                    for line in deque(f, maxlen=limit):
                        try:
                            rows.append(json.loads(line))
                        except ValueError:
                            continue
        return 200, {"kept": True, "records": rows[::-1]}

    def answer(self, method: str, path: str, query: str, body: bytes) -> Tuple[int, Dict[str, Any]]:
        route = (method, path.rstrip("/"))
        with self.lock:
            try:
                if route == ("GET", "/.well-known/operonx-ontology"):
                    return self.well_known()
                if route == ("GET", "/spec"):
                    return self.spec()
                if route == ("GET", "/check"):
                    return self.check()
                if route == ("POST", "/query"):
                    return self.query(json.loads(body or b"{}"))
                if route == ("GET", "/record"):
                    asked = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
                    return self.records(max(1, min(int(asked.get("limit", 200)), 1000)))
            except OntologyError as exc:
                problems = [_problem(p) for p in exc.problems]
                return 409, {"error": f"{self.file.name} does not load", "problems": problems}
            except Exception as exc:  # noqa: BLE001 - a source that fails is the answer
                return 400, {"error": f"{type(exc).__name__}: {exc}", "issues": []}
        return 404, {"error": f"no route {method} {path}"}


def ontology_admin_app(
    file: Union[str, Path],
    sources: Optional[Dict[str, Any]] = None,
    *,
    record: _Record = None,
    today: Optional[datetime.date] = None,
    functions: Optional[Dict[str, Callable[..., Any]]] = None,
) -> Any:
    """The admin app for a studio's Ontology tab, to mount as an ``asgi`` service.

    Args:
        file: The ontology YAML. It is read again whenever it changes.
        sources: As for :func:`operonx_ontology.load`. Give paths or
            connections that may be used from another thread.
        record: Where the action record is read from: a JSON-lines file
            (:func:`record_to` writes one) or a function returning the records,
            oldest first. Without it the app says no record is kept.
        today: The date rules read as today.
        functions: The project's rule functions, as for :func:`operonx_ontology.load`.
    """
    admin = _Admin(Path(file), sources, today, record, functions)

    async def app(scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                await send({"type": message["type"] + ".complete"})
                if message["type"] == "lifespan.shutdown":
                    return
        if scope["type"] != "http":
            return
        path, root = scope.get("path") or "/", scope.get("root_path") or ""
        if root and path.startswith(root):
            path = path[len(root) :]
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        query = (scope.get("query_string") or b"").decode("latin-1")
        status, said = await asyncio.to_thread(admin.answer, scope["method"], path, query, body)
        data = json.dumps(said, ensure_ascii=False, default=str).encode("utf-8")
        headers = [(b"content-type", b"application/json"), (b"cache-control", b"no-store")]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": data})

    return app
