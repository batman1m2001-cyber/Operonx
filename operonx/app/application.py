"""`Application` — what production does with the declaration.

An Operon is compute. An application is what puts work into one: the
services that listen, the jobs that read a source, and the resources
both reach. It is declared in Python, an ``@operon`` whose ``ServiceOp``
and ``JobOp`` are its entries, and found through ``operonx.toml``; this
object is that declaration, with one method per thing production does::

    app = Application.find()            # the nearest operonx.toml, and the
                                        # @operon it names with [project] app
    app.serve(only=["call"])            # what operonx serve does
    app.run_sync("nightly")             # what operonx run does
    app.describe()                      # what --list and the studio read

It is a composition root and nothing more: three lists and three
methods. Nothing inside a graph ever sees it, and it holds no lifecycle
of its own — the engine runs graphs, the transports mint runs, the jobs
keep records. Keep it small; if it grows past the code it replaced, it
has become a framework object, which is the thing it must not be.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from .declare import (
    describe_job,
    describe_service,
    graph_refs,
    load_declared,
    manifest_from,
    options_of,
    ref_name,
    settle_jobs,
)
from .manifest import Manifest, ManifestError, ServeSpec
from .origin import stamp_process
from .program import program_refs, resources_of
from .tracing import check_sinks, resettle

__all__ = ["Application", "GraphRef"]


@dataclass(frozen=True)
class GraphRef:
    """A graph the application knows: by name, by entry point, and by who
    uses it. Compiled on demand, never at load."""

    name: str
    entry: str
    used_by: Tuple[str, ...] = field(default_factory=tuple)
    #: A variant's bound parameters (see `ServiceOp(variants=...)`); empty otherwise.
    bind: Dict[str, Any] = field(default_factory=dict, compare=False)
    #: The graph object itself when the application was declared in Python.
    graph: Any = field(default=None, compare=False, repr=False)

    def compile(self, **kwargs: Any) -> Any:
        """An ``ExecOp`` for this graph, the way a served graph is compiled:
        every unbound parameter becomes a runtime input."""
        from .serve.app import compile_graph

        target = self.graph if self.graph is not None else self.entry
        return compile_graph(target, bind=self.bind or None, where=f"graph {self.name!r}", **kwargs)


class Application:
    """See the module docstring. It comes from an ``operonx.toml``
    (:meth:`find`, :meth:`load`) or from an ``@operon`` built
    (:meth:`_of_tree`); its options are ``declare._OPTIONS``."""

    def __init__(self, manifest: Manifest):
        if not isinstance(manifest, Manifest):
            raise TypeError(  # the 1.x form, Application(name, services=, jobs=)
                "an Application comes from operonx.toml (Application.find) or an @operon "
                "of ServiceOp(...) / JobOp(...) entries, not from " + type(manifest).__name__
            )
        self.manifest, self.tree, self._jobs = manifest, None, {}  # tree: the @operon's zones
        self._bootstrapped = False

    @classmethod
    def _of_tree(cls, name: str, tree: Any, *, services: Sequence[ServeSpec],
                 jobs: Sequence[Any], options: Dict[str, Any]) -> "Application":  # fmt: skip
        """What an ``@operon`` is built into (``operonx.app.tree._build``): its
        entries, the root's options and the tree itself. Not a public way in."""
        opts = options_of(options, f"@operon({name!r})")
        root = Path(opts.pop("root")).resolve()
        opts.pop("uses")  # the tree keeps it (`tree.uses`), resolved: only drawn
        app = cls(manifest_from(name, services=services, jobs=jobs, root=root, **opts))
        app._jobs = {j.name: j for j in jobs}
        app.tree = tree
        return app

    def _named(self, name: str) -> str:
        """An entry's address in the tree (``reports/weekly``, §2.4) as its name."""
        if "/" not in name or self.tree is None:
            return name
        return self.tree.find(name, "operonx", "the name").name

    # -- loading -----------------------------------------------------------

    @classmethod
    def load(cls, path: Union[str, Path]) -> "Application":
        return cls._from(Manifest.from_file(path))

    @classmethod
    def find(cls, start: Union[str, Path] = ".") -> "Application":
        """The nearest ``operonx.toml`` at or above *start* — or, when that
        file says ``[project] app = "module:APP"``, the object it points at."""
        return cls._from(Manifest.find(start))

    @classmethod
    def _from(cls, manifest: Manifest) -> "Application":
        app = cls(manifest)
        if manifest.app_entry:
            app.bootstrap()
            return load_declared(manifest)
        return app

    @classmethod
    def from_dict(cls, raw: Dict[str, Any], source: Optional[Path] = None) -> "Application":
        return cls(Manifest.from_dict(raw, source=source))

    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def root(self) -> Path:
        return self.manifest.root

    def bootstrap(self) -> None:
        """Make the project importable and its resources resolvable. Once."""
        if self._bootstrapped:
            return
        for src in reversed(self.manifest.src):
            path = str((self.root / src).resolve())
            if path not in sys.path:
                sys.path.insert(0, path)
        overlay = resources_of(self.manifest)
        if overlay and (self.root / overlay).exists():
            import operonx

            operonx.bootstrap(resources=self.root / overlay)
        stamp_process(self.root, self.name)  # every run: project + code version
        # `.env` is loaded now: an OPERONX_TRACE written there counts
        self.manifest, self._bootstrapped = resettle(self.manifest), True

    # -- the three lists ---------------------------------------------------

    @property
    def services(self) -> Tuple[ServeSpec, ...]:
        return self.manifest.serves

    def service(self, name: str) -> ServeSpec:
        return self.manifest.serve(name)

    @property
    def graphs(self) -> List[GraphRef]:
        """Every graph the application names, once each, with who uses it
        (:func:`graph_refs`: the manifest's, then what the jobs run). A command-line
        program's are what its code defines (:func:`operonx.app.program.program_refs`):
        its modules are imported, its entry files' ``__main__`` never run."""
        refs = graph_refs(self.manifest, self._jobs.values())
        return [GraphRef(*ref) for ref in program_refs(self, refs)]

    @property
    def jobs(self) -> List[Any]:
        """The declared jobs, tracing where the application says, each
        recording under the project's jobs folder unless told otherwise."""
        self.bootstrap()
        self._jobs = settle_jobs(self._jobs, self.manifest, self.root)
        return list(self._jobs.values())

    def job(self, name: str) -> Any:
        name = self._named(name)
        for j in self.jobs:
            if j.name == name:
                return j
        known = ", ".join(j.name for j in self.jobs) or "none"
        raise ManifestError(f"no job named {name!r} (have: {known})")

    # -- what production does ----------------------------------------------

    def serve(self, only: Optional[Sequence[str]] = None, **bind: Any) -> None:
        """Boot every listener the manifest declares, and block. ``host=`` /
        ``port=`` bind elsewhere than declared (``port``: one listener only)."""
        from .serve.app import serve_manifest

        self.bootstrap()
        self.jobs  # settled (tracing, record folder) before a clock runs one
        only = [self._named(n) for n in only] if only else None
        serve_manifest(self.manifest, only=only, **bind)

    def asgi(
        self,
        *,
        port: Optional[int] = None,
        only: Optional[Sequence[str]] = None,
        startup: bool = True,
    ) -> Any:
        """One listener's ASGI app — for a process that runs uvicorn itself, or
        a test client. By *port*, or the only one. ``startup=False`` leaves the
        ``on_startup`` hooks — the application's and the services' — to
        another process; ``middleware`` wraps it either way."""
        from .serve.app import build_app

        self.bootstrap()
        self.jobs  # settled (tracing, record folder) before a clock runs one
        only = [self._named(n) for n in only] if only else None
        specs = [s for s in self.services if s.kind != "asgi" or s.app]
        specs = [s for s in specs if (not only or s.name in only) and port in (None, s.port)]
        listeners = {s.listener for s in specs}
        if len(listeners) != 1:
            raise ManifestError(
                f"asgi() needs exactly one listener; {self.name} has "
                f"{sorted(listeners) or 'none'} — pass port= or only="
            )
        m = self.manifest
        return build_app(specs, on_startup=m.on_startup, startup=startup, middleware=m.middleware)

    async def run(self, name: str, *, resume: bool = False) -> Any:
        """Run a job once and return its record."""
        check_sinks(self.name, jobs=[self.job(name)])  # before the first item, not in it
        return await self.job(name).run(resume=resume)

    def run_sync(self, name: str, *, resume: bool = False) -> Any:
        return asyncio.run(self.run(name, resume=resume))

    # -- describing --------------------------------------------------------

    def describe(self) -> Dict[str, Any]:
        """The three lists as plain data: what ``--list`` and the studio read.
        Names of things only; a TOML application is described without
        importing the project."""
        jobs = [describe_job(j, self.manifest) for j in self._jobs.values()]
        return {
            "name": self.name,
            "root": str(self.root),
            "graphs": [
                {
                    "name": g.name,
                    "entry": g.entry,
                    "used_by": list(g.used_by),
                    "bind": {k: ref_name(v) for k, v in g.bind.items()},
                }
                for g in self.graphs
            ],
            "services": [describe_service(s) for s in self.services],
            "jobs": jobs,
        }

    def __repr__(self) -> str:
        return (
            f"Application({self.name!r}, graphs={len(self.graphs)}, "
            f"services={len(self.services)}, jobs={len(self._jobs)})"
        )
