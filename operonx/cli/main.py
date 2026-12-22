"""`operonx` — the command line: one command, a subcommand each.

    operonx init [DIR] [--app] [--name NAME] [--uv | --pip]  # a starter gen.yaml, then operonx gen
    operonx guide [DIR]             # sync the installed guides into DIR/.operonx/guide/
    operonx guide --check [DIR]     # exit 1 when that copy is stale (CI)
    operonx guide --path            # where the installed core guide is
    operonx run ...                 # run a job              (operonx.cli.run)
    operonx serve ...               # serve the services     (operonx.cli.serve)
    operonx play ...                # drive a served door    (operonx.app.play)
    operonx eval ...                # experiments: run, compare, report (operonx.cli.eval)
    operonx lint [DIR] [--build]    # check the project's conventions  (operonx.cli.lint)
    operonx gen [DIR] [--check]     # the project from gen.yaml; --status, --packet  (operonx.cli.gen)
    operonx check [DIR] [--call]    # lint, tests, graphs, routes: one verdict (operonx.cli.check)
    operonx claude status|login|logout  # Claude Code sign-ins for a claude-code llm (operonx.cli.claude)
    operonx extract [DIR]           # the project's description (the IR) as JSON (operonx.cli.extract)
    operonx edit [DIR] [--apply]    # a typed source edit, JSON on stdin, as a diff (operonx.cli.edit)
    operonx doctor [DIR] [--json]   # what this machine lacks to run the project (operonx.cli.doctor)
    operonx blocks [--json]         # the kinds of block, their classes and ports (operonx.cli.blocks)
    operonx map [DIR] [--json]      # each file's definitions and their lines, read not run (operonx.cli.map)
    operonx skills list|show|lint   # the agents' skills: list them, show one, check them (operonx.cli.skills)
    operonx split [DIR] [--dry-run] # a one-file program laid out by flow into src/ (operonx.cli.split)

``run``, ``serve``, ``play``, ``eval``, ``lint``, ``gen``, ``check``, ``prompt``, ``claude``,
``extract``, ``edit``, ``doctor``, ``blocks``, ``map`` and ``skills`` are handed the rest of the
command line untouched: each is its module's own ``main(argv)``, so there
is one parser per command.

No command but ``init`` and ``guide`` writes ``.operonx/guide/``, and none but
they and ``gen`` the marked AGENTS.md blocks (the sheet, ``operonx know --sheet``);
``operonx check`` says in one line when that copy is stale.
"""

from __future__ import annotations

import argparse
import importlib
import sys
from pathlib import Path
from typing import Optional, Sequence

from operonx.cli.init import InitError, init_project, next_steps

__all__ = ["main", "DELEGATED"]

#: Subcommands that are another module's ``main(argv)``: name → (module, help).
DELEGATED = {
    "run": ("operonx.cli.run", "run a job the application declares"),
    "serve": ("operonx.cli.serve", "serve the application's services"),
    "play": ("operonx.app.play", "the playground bridge: drive a service's doors over JSON lines"),
    "eval": ("operonx.cli.eval", "run experiments, compare and report them, size them"),
    "lint": (
        "operonx.cli.lint",
        "check the project against the operonx conventions (its AGENTS.md rules)",
    ),
    "check": (
        "operonx.cli.check",
        "lint, the tests, every graph built and every route reached: one verdict",
    ),
    "prompt": (
        "operonx.cli.prompt",
        "the project's prompts: list them, publish a version, move a label, diff two",
    ),
    "claude": (
        "operonx.cli.claude",
        "the Claude Code sign-ins a claude-code llm resource answers with: status, login, logout",
    ),
    "extract": (
        "operonx.cli.extract",
        "build the graphs and print the project's description (the IR) as JSON",
    ),
    "edit": (
        "operonx.cli.edit",
        "a typed edit of the project's Python source (JSON on stdin), as a diff",
    ),
    "doctor": ("operonx.cli.doctor", "what this machine lacks to run the project"),
    "blocks": (
        "operonx.cli.blocks",
        "the kinds of block: verbs, resource categories, classes and their ports",
    ),
    "gen": (
        "operonx.cli.gen",
        "write the project gen.yaml maps, then serve its work node by node",
    ),
    "know": (
        "operonx.cli.know",
        "what a model needs here: the sheet (--sheet), the map, a kind's card (know llm), a recipe",
    ),
    "migrate": (
        "operonx.cli.migrate",
        "what a 1.57 project must change for operonx 2; --write makes the mechanical renames",
    ),
    "map": (
        "operonx.cli.map",
        "where everything is: each file's definitions and their lines, from the source",
    ),
    "skills": (
        "operonx.cli.skills",
        "the skills of the project's agents: list them, show one, check them (lint)",
    ),
    "split": (
        "operonx.cli.split",
        "lay a one-file command-line program out by flow: src/<graph>.py and src/_shared/",
    ),
}


def _parser() -> argparse.ArgumentParser:
    from operonx import __version__

    parser = argparse.ArgumentParser(
        prog="operonx",
        description="operonx: start a project, keep its guide current, run and serve it.",
    )
    parser.add_argument("--version", action="version", version=f"operonx {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    init = sub.add_parser(
        "init",
        help="create a project: a starter gen.yaml, then operonx gen writes the rest",
        description="Create an operonx project in DIR: a starter gen.yaml (a command-line "
        "program, or a service with --app), AGENTS.md, pyproject.toml and the guide, then "
        "`operonx gen`. A file already there is kept (--force overwrites).",
    )
    init.add_argument("dir", nargs="?", default=".", help="where (default: here)")
    init.add_argument(
        "--app", action="store_true", help="a service (app: main) instead of a program"
    )
    init.add_argument("--name", default=None, help="project name (default: DIR's name)")
    init.add_argument("--force", action="store_true", help="overwrite files that already exist")
    init.add_argument(
        "--editable",
        default=None,
        metavar="PATH",
        help="use the operonx checkout at PATH instead of PyPI (default inside a checkout)",
    )
    tool = init.add_mutually_exclusive_group()
    tool.add_argument(
        "--uv",
        dest="toolchain",
        action="store_const",
        const="uv",
        help="the project's docs use uv (the default when uv is installed)",
    )
    tool.add_argument(
        "--pip",
        dest="toolchain",
        action="store_const",
        const="pip",
        help="the project's docs use a .venv and pip, for machines without uv",
    )

    guide = sub.add_parser(
        "guide",
        help="sync the guides of the installed operonx packages into the project",
        description="Copy every installed operonx package's guide into DIR/.operonx/guide/ "
        "(one folder per package, plus an index) and update AGENTS.md's operonx block.",
    )
    guide.add_argument(
        "dir", nargs="?", default=None, help="the project (default: the one at or above here)"
    )
    what = guide.add_mutually_exclusive_group()
    what.add_argument(
        "--check", action="store_true", help="change nothing; exit 1 when the copy is stale"
    )
    what.add_argument(
        "--path", action="store_true", help="print the installed core guide's directory"
    )
    what.add_argument("--sync", action="store_true", help=argparse.SUPPRESS)  # the old spelling
    for name, (_, summary) in DELEGATED.items():
        # listed for --help only: main() hands these their argv before parsing
        sub.add_parser(name, help=f"{summary} (`operonx {name} --help`)", add_help=False)
    return parser


def _init(args: argparse.Namespace) -> int:
    root = Path(args.dir)
    try:
        result = init_project(
            root,
            name=args.name,
            app=args.app,
            force=args.force,
            editable=Path(args.editable) if args.editable else None,
            toolchain=args.toolchain,
            generate=False,
        )
    except InitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    where = args.dir if args.dir != "." else "here"
    shape = "service" if result.app else "command-line program"
    if result.created or result.overwritten:
        print(f"{result.name}: a {shape} in {where}")
        for rel in result.created:
            print(f"  + {rel}")
        for rel in result.overwritten:
            print(f"  ~ {rel} (overwritten)")
        if result.kept:
            print(f"  kept {len(result.kept)} existing file(s) (--force overwrites)")
    else:
        print(f"nothing to create: every starter file is already in {where}")
    from operonx.cli.gen import main as gen

    print("operonx gen:")
    code = gen([str(root)])
    if code:
        return code
    from operonx import guide

    guide.sync(root, toolchain=result.toolchain)  # the catalog names the graphs gen wrote
    print("\nNext:")
    if root.resolve() != Path.cwd().resolve():
        print(f"  cd {args.dir}")
    for step in next_steps(result.toolchain, app=result.app, name=result.name):
        print(f"  {step}")
    print("\nThen write the project's gen.yaml from its requirement: AGENTS.md says how.")
    print("See it: open it in operonx studio, the desktop app (.operonx/guide/core/09-studio.md)")
    return 0


def _guide(args: argparse.Namespace) -> int:
    from operonx import guide

    if args.path:
        print(guide.path())
        return 0
    root = Path(args.dir) if args.dir else guide.find_project()
    if root is None:
        print(
            "error: no operonx.toml here or above; name the project: operonx guide DIR",
            file=sys.stderr,
        )
        return 2
    if args.check:
        stale = guide.changes(root)
        if stale:
            print(f"guide is stale: {', '.join(stale)} (run `operonx guide`)", file=sys.stderr)
            return 1
        return 0
    done = guide.sync(root)
    print(f"guide: {', '.join(done)}" if done else "guide: up to date")
    print(root / guide.COPY_DIR / "README.md")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in DELEGATED:
        return importlib.import_module(DELEGATED[argv[0]][0]).main(argv[1:])
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "init":
        return _init(args)
    if args.command == "guide":
        return _guide(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
