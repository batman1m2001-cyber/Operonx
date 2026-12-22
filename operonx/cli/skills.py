"""``operonx skills``: the skills of the project's agents (operonx-agents).

    operonx skills list [DIR]          every skill: its kind, its agents, its steps
    operonx skills show NAME [DIR]     one skill in full
    operonx skills lint [DIR]          the rules S1 to S6; exits 1 on a problem

Each takes ``--json``. The work is in ``operonx_agents.skills.cli``: skills
belong to the operonx-agents package, and without it this exits 2.
"""

from __future__ import annotations

import sys
from typing import Optional, Sequence

__all__ = ["main"]


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        from operonx_agents.skills.cli import main as skills
    except ModuleNotFoundError as exc:
        missing = exc.name or ""
        if missing == "operonx_agents":
            why = "it needs operonx-agents, which is not installed: pip install operonx-agents"
        elif missing.startswith("operonx_agents."):
            why = "the installed operonx-agents has no skills: pip install -U operonx-agents"
        else:  # something operonx-agents itself needs
            raise
        print(f"operonx skills: {why}", file=sys.stderr)
        return 2
    return skills(argv)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
