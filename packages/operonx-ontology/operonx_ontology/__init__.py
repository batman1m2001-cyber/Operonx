"""operonx-ontology: a business ontology agents can read, query and act through.

    import operonx_ontology as onto

    o = onto.load("insurance.yaml", sources={"default": "insurance.db"})
    o.spec.objects["Claim"].properties

The core imports nothing from operonx (docs/ONTOLOGY_PLAN.md D2); the
ontology as operonx-agents tools is :mod:`operonx_ontology.operonx`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, Union

from operonx_ontology.errors import OntologyError, Problem, QueryError
from operonx_ontology.loader import parse
from operonx_ontology.model import (
    Action,
    Binding,
    Hop,
    Link,
    ObjectType,
    PathRef,
    Property,
    Rule,
    Spec,
)

__version__ = "0.0.0"

__all__ = [
    "Action",
    "Binding",
    "Hop",
    "Link",
    "ObjectType",
    "Ontology",
    "OntologyError",
    "PathRef",
    "Problem",
    "Property",
    "QueryError",
    "Rule",
    "Spec",
    "load",
    "__version__",
]


class Ontology:
    """A checked ontology and the data sources its bindings name.

    Args:
        spec: The parsed ontology.
        sources: Source name → a DB-API connection, or a path to a SQLite
            file. Bindings name a source (``default`` when they do not).
    """

    def __init__(self, spec: Spec, sources: Optional[Dict[str, Any]] = None):
        self.spec = spec
        self.sources: Dict[str, Any] = dict(sources or {})

    @property
    def name(self) -> str:
        return self.spec.name

    def __repr__(self) -> str:
        s = self.spec
        return (
            f"<Ontology {s.name}: {len(s.objects)} objects, {len(s.links)} links, "
            f"{len(s.actions)} actions>"
        )


def load(
    source: Union[str, Path],
    sources: Optional[Dict[str, Any]] = None,
) -> Ontology:
    """Load an ontology from a file path or from YAML text.

    Raises:
        OntologyError: every problem in the file, each with its line.
    """
    if isinstance(source, Path) or ("\n" not in str(source) and Path(str(source)).is_file()):
        path = Path(source)
        spec = parse(path.read_text(encoding="utf-8"), str(path))
    else:
        spec = parse(str(source))
    return Ontology(spec, sources)
