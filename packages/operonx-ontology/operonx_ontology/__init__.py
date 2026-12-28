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
from typing import Any, Callable, Dict, Mapping, Optional, Union

from operonx_ontology.actions import ActionRefused
from operonx_ontology.draft import draft
from operonx_ontology.errors import OntologyError, Problem, QueryError
from operonx_ontology.loader import parse, parse_path
from operonx_ontology.model import Spec
from operonx_ontology.ontology import Ontology
from operonx_ontology.query import Result

__version__ = "0.3.0"

__all__ = [
    "ActionRefused",
    "Ontology",
    "OntologyError",
    "Problem",
    "QueryError",
    "Result",
    "Spec",
    "draft",
    "load",
    "__version__",
]


def load(
    source: Union[str, Path],
    sources: Optional[Dict[str, Any]] = None,
    today: Optional[datetime.date] = None,
    on_act: Optional[Callable[[Dict[str, Any]], None]] = None,
    functions: Optional[Mapping[str, Callable[..., Any]]] = None,
) -> Ontology:
    """Load an ontology from a file, a directory of zones (one folder per
    zone, ``ontology.yaml`` at the top) or YAML text.

    Args:
        functions: The project's own rule functions, by the name a rule
            calls (``{"has_money": fn}``): pure, a value in and a value out.
            A rule naming any other function is a load error.

    Raises:
        OntologyError: every problem found, each with its file and line.
    """
    if isinstance(source, Path) or ("\n" not in str(source) and Path(str(source)).exists()):
        spec = parse_path(Path(source), functions)
    else:
        spec = parse(str(source), functions=functions)
    return Ontology(spec, sources, today, on_act, functions)
