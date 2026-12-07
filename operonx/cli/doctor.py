"""``operonx doctor``: what this machine lacks to run the project.

    operonx doctor [DIR]              one line per check, and what to do about each failure
    operonx doctor [DIR] --json       the same as JSON, for a tool
    operonx doctor [DIR] --offline    do not try to reach the resources

Run it with the project's interpreter (``.venv``). The checks: the interpreter,
``operonx.toml``, the declared packages, the variables ``resources.yaml`` needs, and
whether each resource with an address answers. Only names are printed, never a
value. It exits 1 when a check fails.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Optional, Sequence

__all__ = ["main"]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="operonx doctor", description="What this machine lacks to run the project."
    )
    parser.add_argument("path", nargs="?", default=".", help="the project (default: here)")
    parser.add_argument("--json", action="store_true", help="print the answer as JSON")
    parser.add_argument("--offline", action="store_true", help="do not try to reach the resources")
    parser.add_argument(
        "--timeout", type=float, default=2.0, help="seconds per connection attempt (default 2)"
    )
    args = parser.parse_args(argv)

    from operonx.ir._stdout import reserved_stdout
    from operonx.ir.doctor import diagnose

    with reserved_stdout() as out:
        answer = diagnose(args.path, offline=args.offline, timeout=args.timeout)
        if args.json:
            out.write(json.dumps(answer, sort_keys=True) + "\n")
        else:
            for c in answer["checks"]:
                mark = "-" if c["ok"] is None else ("ok" if c["ok"] else "NO")
                out.write(f"{mark:>3}  {c['check']:<10} {c['summary']}\n")
                if c.get("fix"):
                    out.write(f"{'':>3}  {'':<10} -> {c['fix']}\n")
    return 0 if answer["ok"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
