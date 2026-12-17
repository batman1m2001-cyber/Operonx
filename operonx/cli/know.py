"""``operonx know``: the map, a kind's card or a recipe, as plain text (:mod:`operonx.know`).

    operonx know                  the map: every kind, the three rules, how to look up
    operonx know llm              the card of a kind
    operonx know add an llm step  a recipe (or the recipes whose title holds the words)
    operonx know Retry            any public name, read from the code (Store.writes too)
    operonx know resource embed:vllm   every field of a resources.yaml entry
    operonx know --list           every kind and recipe
    operonx know --sheet          one page for ordinary work: what AGENTS.md holds

A name that is not one prints the nearest and exits 1.
"""

from __future__ import annotations

import argparse
import sys
from typing import Optional, Sequence

__all__ = ["main"]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="operonx know",
        description="What a model needs to work here: the map, a kind's card, a recipe.",
    )
    parser.add_argument(
        "words", nargs="*", help="a kind, a recipe, a public name, `resource <category>`, words"
    )
    parser.add_argument("--list", action="store_true", help="every kind and recipe")
    parser.add_argument(
        "--sheet", action="store_true", help="one page for ordinary work (in AGENTS.md)"
    )
    args = parser.parse_args(argv)
    try:  # plain text on any console code page
        sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

    from operonx.know import GROUPS, lookup, recipes

    if args.sheet:
        from operonx.know.sheet import render

        sys.stdout.write(render())
        return 0
    if args.list:
        out = ["Kinds (operonx know KIND):"]
        out += [f"  {group}: {', '.join(kinds)}" for group, kinds in GROUPS]
        out += ["Recipes (operonx know RECIPE):"] + [f"  {r}" for r in recipes()]
        sys.stdout.write("\n".join(out) + "\n")
        return 0
    found, text = lookup(" ".join(args.words))
    sys.stdout.write(text)
    return 0 if found else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
