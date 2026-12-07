"""``operonx extract``: build a project's graphs and print its description (the IR).

    operonx extract [DIR]                 the IR of the project at DIR (default: here), as JSON
    operonx extract [DIR] -o ir.json      written to a file instead of stdout
    operonx extract [DIR] --compact       no indentation

Run it with the project's own interpreter (``.venv``): building the graphs imports
the project. Nothing else is written to stdout, even when the project prints while
its graphs are built, so a tool can parse stdout as one JSON document. The output
is deterministic (keys sorted, no timestamps, no object ids): two runs over
unchanged source print the same bytes, which makes the IR safe to cache and diff.

On failure it exits 1 and says why on stderr. The shape is
``docs/contracts/ir.md``; its version is the document's ``ir_version``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

__all__ = ["main"]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="operonx extract",
        description="Build a project's graphs and print its description (the IR) as JSON.",
    )
    parser.add_argument("path", nargs="?", default=".", help="the project (default: here)")
    parser.add_argument("-o", "--output", help="write the IR here instead of stdout")
    parser.add_argument("--compact", action="store_true", help="no indentation")
    args = parser.parse_args(argv)

    from operonx.ir._stdout import reserved_stdout
    from operonx.ir.extract import ExtractError, extract_project
    from operonx.ir.manifest import Manifest, ManifestError

    with reserved_stdout() as out:
        try:
            ir = extract_project(Manifest.load(Path(args.path)))
        except (ManifestError, ExtractError) as exc:
            print(f"operonx extract: {exc}", file=sys.stderr)
            return 1
        text = json.dumps(ir, sort_keys=True, indent=None if args.compact else 2) + "\n"
        if args.output:
            Path(args.output).write_text(text, encoding="utf-8")
            nodes = sum(len(g["nodes"]) for g in ir["graphs"])
            print(
                f"operonx extract: {len(ir['graphs'])} graph(s), {nodes} node(s) -> {args.output}",
                file=sys.stderr,
            )
        else:
            out.write(text)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
