"""The project description (IR) and typed source edits: what a tool that shows or
edits an operonx project reads, without importing the project itself.

A tool such as operonx-studio never imports a project. It runs the project's own
interpreter with one of these commands and reads the JSON it prints:

    operonx extract [DIR]        # the project's graphs, services, jobs, resources: the IR
    operonx edit [DIR]           # a typed edit (JSON on stdin) -> its diff; --apply writes it
    operonx doctor [DIR]         # what this machine lacks to run the project

Modules:

* :mod:`operonx.ir.manifest`: the shapes extraction and edits read from
  ``operonx.toml`` (parsed by :mod:`operonx.app.manifest`, the same parser
  ``operonx serve`` boots from).
* :mod:`operonx.ir.extract`: build the graphs and serialise them to the IR.
  ``IR_VERSION`` is the shape's version; a change a reader could notice bumps it
  (``docs/contracts/ir.md``).
* :mod:`operonx.ir.pyedit`: edits of a graph's Python source, located with the AST
  and spliced into the text, so every byte outside the edit survives.
* :mod:`operonx.ir.apply`: an edit addressed the way a UI sees the project (a graph's
  manifest label, an op's name), planned as a diff before anything is written.
"""

from operonx.ir.manifest import (
    MANIFEST_NAME,
    GraphSpec,
    Manifest,
    ManifestError,
    ResourceSpec,
    ServeSpec,
)

__all__ = [
    "MANIFEST_NAME",
    "GraphSpec",
    "Manifest",
    "ManifestError",
    "ResourceSpec",
    "ServeSpec",
]
