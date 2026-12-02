"""operonx-ontology: a business ontology agents can read, query and act through.

    import operonx_ontology as onto

    o = onto.load("insurance.yaml", sources={"default": "insurance.db"})
    o.spec.objects["Claim"].properties

The core imports nothing from operonx (docs/ONTOLOGY_PLAN.md D2); the
ontology as operonx-agents tools is :mod:`operonx_ontology.operonx`.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Union

from operonx_ontology.actions import ActionRefused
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
from operonx_ontology.ontology import Ontology
from operonx_ontology.query import Result

__version__ = "0.1.0"

__all__ = [
    "Action",
    "ActionRefused",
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
    "Result",
    "Rule",
    "Spec",
    "load",
    "__version__",
]


def load(
    source: Union[str, Path],
    sources: Optional[Dict[str, Any]] = None,
    today: Optional[datetime.date] = None,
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
    return Ontology(spec, sources, today)
