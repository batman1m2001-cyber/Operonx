"""Errors: a file that does not describe an ontology, and a call it refuses."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

__all__ = ["MissingExtraError", "OntologyError", "Problem", "QueryError"]


@dataclass(frozen=True)
class Problem:
    """One thing wrong with an ontology file, where it is."""

    message: str
    line: Optional[int] = None  # 1-based
    column: Optional[int] = None  # 1-based
    where: str = ""  # the dotted path in the file, e.g. objects.Claim.key
    file: str = ""  # the file, in a directory ontology (one file: the error's source)

    def __str__(self) -> str:
        at = [self.file] if self.file else []
        if self.line:
            at.append(f"line {self.line}" + (f", column {self.column}" if self.column else ""))
        if not at:
            return f"{self.where}: {self.message}" if self.where else self.message
        loc = f" ({self.where})" if self.where else ""
        return f"{', '.join(at)}{loc}: {self.message}"


class OntologyError(ValueError):
    """The file is not a valid ontology. ``problems`` lists every one found,
    each with its line, so a fix needs one round, not one per problem."""

    def __init__(self, problems: List[Problem], source: str = "<ontology>"):
        self.problems = list(problems)
        self.source = source
        lines = "\n".join(f"  {p}" if p.file else f"  {source}: {p}" for p in self.problems)
        n = len(self.problems)
        super().__init__(f"{n} problem{'s' if n != 1 else ''} in {source}:\n{lines}")


class QueryError(ValueError):
    """A query or action call the ontology refuses; ``issues`` says why,
    each with a hint the model can act on."""

    def __init__(self, issues):
        self.issues = list(issues)
        super().__init__("; ".join(str(i) for i in self.issues))


class MissingExtraError(ImportError):
    """An optional dependency is not installed; the message names the extra."""

    def __init__(self, feature: str, extra: str, original: Optional[BaseException] = None):
        super().__init__(
            f"{feature} needs the '{extra}' extra: pip install 'operonx-ontology[{extra}]'"
            + (f" ({original})" if original else "")
        )
