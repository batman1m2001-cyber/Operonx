"""`operonx` — the command line: one command, a subcommand each.

    operonx init [DIR] [--template hello|chat|agent] [--http] [--web] [--deploy] [--uv | --pip] ...
    operonx guide [DIR]             # sync the installed guides into DIR/.operonx/guide/
    operonx guide --check [DIR]     # exit 1 when that copy is stale (CI)
    operonx guide --path            # where the installed core guide is
    operonx run ...                 # run a job              (operonx.cli.run)
    operonx serve ...               # serve the services     (operonx.cli.serve)
    operonx play ...                # drive a served door    (operonx.app.play)
    operonx eval ...                # experiments: run, compare, report (operonx.cli.eval)
    operonx lint [DIR] [--build]    # check the project's conventions  (operonx.cli.lint)
    operonx add route|job|llm|page  # a feature's wired code, then what to fill in (operonx.cli.add)
    operonx gen [DIR] [--check]     # the project from gen.yaml; --status, --packet  (operonx.cli.gen)
    operonx check [DIR] [--call]    # lint, tests, graphs, routes: one verdict (operonx.cli.check)
    operonx claude status|login|logout  # Claude Code sign-ins for a claude-code llm (operonx.cli.claude)
    operonx extract [DIR]           # the project's description (the IR) as JSON (operonx.cli.extract)
    operonx edit [DIR] [--apply]    # a typed source edit, JSON on stdin, as a diff (operonx.cli.edit)
    operonx doctor [DIR] [--json]   # what this machine lacks to run the project (operonx.cli.doctor)
    operonx blocks [--json]         # the kinds of block, their classes and ports (operonx.cli.blocks)

``run``, ``serve``, ``play``, ``eval``, ``lint``, ``add``, ``check``, ``prompt``, ``claude``,
``extract``, ``edit``, ``doctor`` and ``blocks`` are handed the rest of the
command line untouched: each is its module's own ``main(argv)``, so there
is one parser per command.

No command but ``init`` and ``guide`` writes ``.operonx/guide/`` or the
marked AGENTS.md blocks; ``operonx check`` says in one line when that copy
is stale.
"""

from __future__ import annotations

import argparse
import importlib
import sys
from pathlib import Path
from typing import Optional, Sequence

from operonx.cli.init import TEMPLATES, InitError, init_project, next_steps

__all__ = ["main", "TEMPLATES", "DELEGATED"]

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
    "add": (
        "operonx.cli.add",
        "add a route, a job, a model call or a page: the wired code, then what to fill in",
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
        "what a model needs here: the map, a kind's card (know llm), a recipe",
    ),
    "migrate": (
        "operonx.cli.migrate",
        "what a 1.57 project must change for operonx 2; --write makes the mechanical renames",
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
        help="create a project: layout, app, a feature, tests, AGENTS.md and the guide",
        description="Create an operonx project in DIR: one template, any of the parts. In a "
        "project init made, add parts: `operonx init . --web`.",
    )
    init.add_argument("dir", nargs="?", default=".", help="where (default: here)")
    init.add_argument(
        "--template",
        "-t",
        default=None,
        choices=list(TEMPLATES),
        help="what the first feature is (default hello): "
        + "; ".join(f"{t.name}: {t.summary}" for t in TEMPLATES.values()),
    )
    for part, says in (
        ("http", "serve the feature: a ServiceOp in app/<feature>.py, `operonx serve`"),
        ("web", "pages in web/static/, served at / (turns on --http)"),
        ("deploy", "deploy/Dockerfile and compose.yml"),
    ):
        init.add_argument(f"--{part}", dest="parts", action="append_const", const=part, help=says)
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
            template=args.template,
            parts=args.parts or (),
            name=args.name,
            force=args.force,
            editable=Path(args.editable) if args.editable else None,
            toolchain=args.toolchain,
        )
    except InitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    where = args.dir if args.dir != "." else "here"
    shape = " + ".join([result.template, *result.parts])
    if result.created or result.overwritten or result.updated:
        print(f"{result.name}: {shape} project in {where}")
        for rel in result.created:
            print(f"  + {rel}")
        for rel in result.updated:
            print(f"  ~ {rel}")
        for rel in result.overwritten:
            print(f"  ~ {rel} (overwritten)")
        if result.kept and not result.updated:
            print(f"  kept {len(result.kept)} existing file(s) (--force overwrites)")
    else:
        print(f"nothing to create: every file of {shape} is already in {where}")
    for rel, lines in result.edited.items():
        print(f"  ! {rel} is yours, so it was not changed; add:")
        for line in lines:
            print(f"      {line}")
    print("\nNext:")
    if root.resolve() != Path.cwd().resolve():
        print(f"  cd {args.dir}")
    for step in next_steps(result.template, result.toolchain, result.parts):
        print(f"  {step}")
    print("\nSee it: open it in operonx studio, the desktop app (.operonx/guide/core/09-studio.md)")
    print("Coding assistants: start at AGENTS.md.")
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
