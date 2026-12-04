"""``python -m operonx_ontology draft <db or csv>`` and ``... check <file or dir> [db]``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from operonx_ontology import OntologyError, QueryError, draft, load
from operonx_ontology.source import python_target


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m operonx_ontology")
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("draft", help="a starting ontology file from a SQLite file or CSV files")
    d.add_argument("source", help="a SQLite file, a .csv file or a folder of .csv files")
    d.add_argument("-o", "--out", help="write the file here instead of printing it")
    d.add_argument("--name", help="the ontology's name (default: the source's name)")
    d.add_argument(
        "--link",
        action="append",
        default=[],
        metavar="COLUMN=TABLE",
        help="link a column the names do not tell (counter_id=accounts, proofs.tx_id=transactions)",
    )
    c = sub.add_parser("check", help="an ontology against its data")
    c.add_argument("file", help="the ontology YAML, or a directory of zones")
    c.add_argument("--zone", help="check only this zone (e.g. retail.lending)")
    c.add_argument("db", nargs="?", help="the SQLite file of the source named default")
    c.add_argument("--source", action="append", default=[], metavar="NAME=PATH")
    c.add_argument(
        "--functions",
        metavar="MODULE:NAME",
        help="the project's rule functions: a dict, as for load(functions=...)",
    )
    args = parser.parse_args(argv)
    if args.command == "draft":
        bad = [pair for pair in args.link if "=" not in pair]
        if bad:
            parser.error(f"--link {bad[0]}: write COLUMN=TABLE")
        try:
            text = draft(args.source, args.name, dict(p.split("=", 1) for p in args.link))
        except ValueError as exc:
            sys.stdout.write(f"{exc}\n")
            return 1
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        else:
            sys.stdout.write(text)
        return 0
    sources = dict(pair.split("=", 1) for pair in args.source)
    if args.db:
        sources["default"] = args.db
    try:
        functions = python_target(args.functions) if args.functions else None
    except (ImportError, AttributeError) as exc:
        sys.stdout.write(f"--functions {args.functions}: {type(exc).__name__}: {exc}\n")
        return 1
    try:
        onto = load(Path(args.file), sources=sources, functions=functions)
        problems = onto.check(zone=args.zone)
    except (OntologyError, QueryError) as exc:
        sys.stdout.write(f"{exc}\n")
        return 1
    onto.sources.close()
    for p in problems:
        sys.stdout.write(f"{p}\n")
    where = f"zone {args.zone} of {args.file}" if args.zone else args.file
    sys.stdout.write(f"{len(problems)} problem(s) in {where}\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
