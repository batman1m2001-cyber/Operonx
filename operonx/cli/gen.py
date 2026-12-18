"""``operonx gen``: write the project gen.yaml describes, and serve its work node by node.

    operonx gen [DIR]               check gen.yaml, write the generated files, append stubs,
                                    refresh AGENTS.md's sheet (`operonx know --sheet`)
    operonx gen --check [DIR]       write nothing; exit 1 when the spec and the files disagree
    operonx gen --explain           the spec's whole vocabulary (under 600 tokens)
    operonx gen --outline FILE      the requirements cut into items, for `req:` to point at
    operonx gen --status [--json]   each node: stub, filled, failing or checked; the next one
    operonx gen --status --stage M2 the nodes of one stage (`stage:` in gen.yaml)
    operonx gen --packet NAME[,NAME] the work packet of a node: all a session needs to fill it
    operonx gen --packet --stage M2 --budget 6000
                                    the next nodes not checked, their packets up to the budget
    operonx gen --test NAME[,NAME]  the node's test and every graph built; recorded
    operonx gen --test --stage M2   every node not checked (of the stage): tested and recorded

Every problem of the spec is one line, ``gen.yaml:<line>: what is wrong; the fix``. A
generated file edited by hand is refused and named: move the change into gen.yaml, or into
a file the project owns (steps.py, hooks.py, queries.py).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional, Sequence

__all__ = ["check_lines", "main"]


def _root(arg: Optional[str]) -> Path:
    return Path(arg or ".").resolve()


def _load(root: Path):
    from operonx.gen import SPEC, SpecError, load

    try:
        return load(root / SPEC), None
    except SpecError as e:
        return None, str(e)


def check_lines(root: Path) -> List[str]:
    """What ``--check`` finds: the spec's problems, then files that disagree. Empty: agreed."""
    from operonx.gen.write import plan

    loaded, error = _load(root)
    if error:
        return [error]
    if loaded.problems:
        return loaded.problems
    p = plan(loaded.spec, root)
    out = [
        f"{rel}: edited by hand; move the change into gen.yaml or an owned file, then `operonx gen`"
        for rel in p.edited
    ]
    out += [
        f"{rel}: exists and is not generated; move it aside, then `operonx gen`"
        for rel in p.foreign
    ]
    out += [f"{rel}: not as gen.yaml says; run `operonx gen`" for rel in p.write]
    out += [f"{rel}: gen.yaml no longer makes it; run `operonx gen`" for rel in p.delete]
    out += [
        f"{rel}: lacks the stub of {', '.join(n for n, _ in items)}; run `operonx gen`"
        for rel, (_, items) in p.append.items()
    ]
    return out


def _generate(root: Path) -> int:
    from operonx.gen.packets import oversized, status, write_packets
    from operonx.gen.write import apply, plan

    loaded, error = _load(root)
    if error:
        print(error, file=sys.stderr)
        return 2
    for line in loaded.problems:
        print(line, file=sys.stderr)
    if loaded.problems:
        print(f"{len(loaded.problems)} problem(s) in gen.yaml; nothing written", file=sys.stderr)
        return 2
    spec = loaded.spec
    p = plan(spec, root)
    if p.refused:
        for rel in p.edited:
            print(
                f"{rel}: edited by hand (its hash no longer matches); move the change into gen.yaml or into steps.py/hooks.py/queries.py, then delete the file and run `operonx gen`",
                file=sys.stderr,
            )
        for rel in p.foreign:
            print(
                f"{rel}: exists and was not written by operonx gen; move it aside", file=sys.stderr
            )
        print("nothing written", file=sys.stderr)
        return 1
    apply(p, root)
    for rel in sorted(p.write):
        print(f"  wrote   {rel}")
    for rel in p.delete:
        print(f"  removed {rel}")
    for rel, (_, items) in p.append.items():
        print(f"  stubs   {rel}: {', '.join(n for n, _ in items)}")
    for rel in p.tests:
        print(f"  test    {rel}")
    from operonx import guide

    agents = guide.refresh_agents_md(root)  # the sheet follows the installed operonx
    if agents:
        print("  wrote   AGENTS.md (its operonx blocks)")
    hook = guide.refresh_claude_settings(root)
    if hook:
        print(f"  wrote   {guide.CLAUDE_SETTINGS.as_posix()} (operonx check after each edit)")
    if not (agents or hook or p.changes):
        print("  nothing to change")
    for s in p.stale:
        print(f"  note: {s} is no longer in gen.yaml; delete it when done")
    sizes = write_packets(spec, root)
    for line in oversized(spec, sizes):
        print(f"  warning: {line}")
    for line in loaded.uncovered:
        print(f"  uncovered: {line}")
    if loaded.uncovered:
        print("  (point a node's req: at each, or list it in requirements: {ignore: [...]})")
    for line in loaded.unexplained:
        print(f"  unexplained: {line}")
    st = status(spec, root)
    left = sum(r["state"] in ("stub", "missing") for r in st["nodes"])
    print(f"{spec.project}: {len(sizes)} packet(s) in .operonx/work/, {left} stub(s) to fill")
    if st["next"]:
        print(f"next: `operonx check`, then `operonx gen --packet {st['next']}`")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="operonx gen", description=__doc__.split("\n\n")[0])
    ap.add_argument("dir", nargs="?", default=None, help="the project (default: here)")
    what = ap.add_mutually_exclusive_group()
    what.add_argument(
        "--check", action="store_true", help="write nothing; exit 1 when they disagree"
    )
    what.add_argument("--explain", action="store_true", help="the spec's vocabulary")
    what.add_argument("--outline", metavar="FILE", help="the requirements cut into items")
    what.add_argument("--status", action="store_true", help="each node's state and the next")
    what.add_argument(
        "--packet",
        metavar="NAME",
        nargs="?",
        const="",
        help="work packets: the nodes named (a,b), else the next ones not checked",
    )
    what.add_argument(
        "--test",
        metavar="NAME",
        nargs="?",
        const="",
        help="node tests and the build, recorded: the nodes named (a,b), else every one not checked",
    )
    ap.add_argument("--json", action="store_true", help="with --status: JSON for a harness")
    ap.add_argument(
        "--stage", metavar="LABEL", help="with --status, --packet, --test: that stage's nodes"
    )
    ap.add_argument(
        "--budget",
        type=int,
        metavar="TOKENS",
        help="with --packet and no name: packets up to this many tokens (the first always)",
    )
    args = ap.parse_args(argv)
    try:  # a requirement's text in any script, piped too
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError, OSError):
        pass

    if args.explain:
        from operonx.gen.schema import explain

        print(explain())
        return 0
    if args.outline:
        from operonx.gen.outline import outline

        path = Path(args.outline)
        if not path.is_file():
            print(f"operonx gen --outline: no file {path}", file=sys.stderr)
            return 2
        print(outline(path).render())
        return 0
    root = _root(args.dir)
    if args.check:
        lines = check_lines(root)
        for line in lines:
            print(line)
        if not lines:
            print("gen: the spec and the files agree")
        return 1 if lines else 0
    if args.status or args.packet is not None or args.test is not None:
        from operonx.gen import packets

        loaded, error = _load(root)
        if error or loaded.problems:
            print(error or loaded.problems[0], file=sys.stderr)
            return 2
        spec = loaded.spec
        name = ""
        try:
            if args.packet is not None:
                names, rest = (
                    (args.packet.split(","), [])
                    if args.packet
                    else packets.batch(spec, root, args.stage, args.budget)
                )
                if not names:
                    print(
                        "every node is checked" + (f" (stage {args.stage})" if args.stage else "")
                    )
                    return 0
                texts = []
                for name in names:
                    texts.append(packets.packet(spec, name, root))
                print("\n---\n\n".join(texts), end="")
                if len(names) > 1:
                    print(f"\n---\nThese {len(names)} packets: fill and test each node in turn.")
                if rest:
                    opts = (("stage", args.stage), ("budget", args.budget))
                    again = "".join(f" --{k} {v}" for k, v in opts if v)
                    print(
                        f"\n---\n{len(rest)} more node(s) not checked: {', '.join(rest)}; "
                        f"once these are checked, `operonx gen --packet{again}` gives the next"
                    )
                return 0
            if args.test is not None:
                names = (args.test.split(",") if args.test else []) or [
                    r["node"]
                    for r in packets.status(spec, root, stage=args.stage)["nodes"]
                    if r["state"] != "checked"
                ]
                bad = 0
                for name in names:
                    ok, line = packets.record_test(spec, name, root)
                    print(f"{name}: {'ok' if ok else line}")
                    bad += not ok
                if not names:
                    print(
                        "every node is checked" + (f" (stage {args.stage})" if args.stage else "")
                    )
                return 1 if bad else 0
        except KeyError:
            from operonx.gen.emit import owned_nodes

            names = ", ".join(n for n, _, _ in owned_nodes(spec))
            print(f"no node {name}; the nodes: {names}", file=sys.stderr)
            return 2
        st = packets.status(spec, root, stage=args.stage)
        if args.stage is not None and not st["nodes"]:
            stages = sorted({r["stage"] for r in packets.status(spec, root)["nodes"]} - {""})
            print(
                f"no node of stage {args.stage!r}; the stages: {', '.join(stages) or 'none'}",
                file=sys.stderr,
            )
            return 2
        print(json.dumps(st, indent=1) if args.json else packets.render_status(st))
        return 0
    return _generate(root)


if __name__ == "__main__":
    raise SystemExit(main())
