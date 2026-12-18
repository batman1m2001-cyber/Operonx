"""The application layer: what puts work into an Operon.

An Operon is compute. Everything that mints its runs lives here —

* :mod:`operonx.app.serve` — services: a listener, a session, the two
  door ops ``ingress`` and ``egress``;
* :mod:`operonx.app.jobs` — jobs: items, one run per item, every result
  kept in a record, an optional ``reduce``; and jobs of ``steps``, many
  jobs as one command;
* :mod:`operonx.app.evals` — evals: a dataset, a graph, evaluators — a
  job whose runs are ``origin=eval`` and whose record holds verdicts;
* :mod:`operonx.app.manifest` — ``operonx.toml``: the project, its
  services, ``[tracing]``, and ``[project] app`` pointing at the Python
  declaration;
* :func:`operon` (:mod:`operonx.app.tree`) — the project as one tree of
  entries, ``ServiceOp`` and ``JobOp`` (and ``Eval``) made in an
  ``@operon`` function and zones as ``@operon`` functions called inside it;
* :class:`Application` — what an ``@operon`` is built into when the
  project is loaded (``Application.find()``, through ``operonx.toml``), with
  ``serve()``, ``run()`` and ``describe()``: what production and the studio
  call.

The dependency runs one way. Graphs never import this package.
"""

from .application import Application, GraphRef
from .declare import Listener, asgi, env, http, schedule, webhook, websocket
from .evals import Dataset, Eval
from .manifest import Manifest, ManifestError, ServeSpec
from .tree import JobOp, ServiceOp, operon

__all__ = [
    "Application",
    "Dataset",
    "Eval",
    "GraphRef",
    "JobOp",
    "Listener",
    "Manifest",
    "ManifestError",
    "ServeSpec",
    "ServiceOp",
    "asgi",
    "env",
    "http",
    "operon",
    "schedule",
    "webhook",
    "websocket",
]
