"""``operonx skills list|show|lint``: the skills of a project.

Two passes. The files: every ``SKILL.md`` under the project is read, with no
import of the project (S1, S2, the syntax of the steps). The agents: the
project is loaded as ``operonx extract`` loads it, inside
:func:`~operonx_agents.skills.collecting`, so each agent built meanwhile says
what is wrong between it and its skills (S3 to S6). A project that cannot be
loaded still gets the first pass.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, TextIO, Tuple

from operonx_agents.skills.parse import Skill, SkillProblem, parse_skill, skill_file
from operonx_agents.skills.skills import Collected, collecting

__all__ = ["main"]

#: Folders that hold no skill of the project (hidden ones are left out too:
#: ``.claude/skills`` is Claude Code's).
SKIP = {"__pycache__", "build", "dist", "node_modules", "site", "site-packages", "venv"}


@dataclass
class Found:
    """One skill of the project and the agents that have it."""

    skill: Skill
    agents: List[str] = field(default_factory=list)
    kinds: Tuple[Optional[str], ...] = ()

    def to_json(self) -> Dict[str, Any]:
        skill = self.skill
        kinds = self.kinds or (None,) * len(skill.steps)
        return {
            "name": skill.name,
            "kind": skill.kind,
            "description": skill.description,
            "file": skill.file,
            "hash": skill.hash,
            "agents": self.agents,
            "tools": list(skill.tools) if skill.tools is not None else None,
            "inputs": dict(skill.inputs),
            "steps": [
                {"label": step.label, "target": step.target, "kind": kind}
                for step, kind in zip(skill.steps, kinds)
            ],
        }


@dataclass
class Project:
    """What both passes found. ``loaded``: the agents were built. ``failed``:
    they should have been, and ``why`` says what stopped it."""

    skills: Dict[str, Found] = field(default_factory=dict)
    problems: List[SkillProblem] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    loaded: bool = False
    failed: bool = False
    why: str = ""


def read_project(root: Path) -> Project:
    root = root.resolve()
    out = Project()
    for folder in _skill_folders(root):
        shown = _relative(folder / "SKILL.md", root)
        skill, problems = parse_skill(folder, shown)
        out.skills[shown] = Found(skill)
        out.problems.extend(problems)
    if not (root / "operonx.toml").is_file():
        out.why = "there is no operonx.toml here, so no agent to check them with"
        return out
    with collecting() as seen:
        try:
            _load(root)
            out.loaded = True
        except (Exception, SystemExit) as exc:  # the project's own code
            out.failed = True
            out.why = f"the project does not load ({type(exc).__name__}: {exc})"
    _add_agents(out, seen, root)
    return out


def _add_agents(out: Project, seen: Collected, root: Path) -> None:
    for problem in seen.problems:
        problem = replace(problem, file=_relative(root / problem.file, root))
        if problem not in out.problems:
            out.problems.append(problem)
    for agent, bound in seen.agents:
        for one in bound.skills:
            shown = _relative(root / one.skill.file, root)
            found = out.skills.setdefault(shown, Found(replace(one.skill, file=shown)))
            if agent not in found.agents:
                found.agents.append(agent)
            found.kinds = one.kinds
            out.notes.extend(n for n in one.notes if n not in out.notes)


def _load(root: Path) -> None:
    """Import what the project declares: its application and every graph,
    from its own folder, where its relative paths start."""
    from operonx.ir.extract import graph_specs
    from operonx.ir.manifest import Manifest

    manifest = Manifest.load(root)
    here = Path.cwd()
    os.chdir(root)
    try:
        for spec in graph_specs(manifest):
            spec.resolve(root)
            if spec.obj is None:
                spec.resolve_bind(root)
    finally:
        os.chdir(here)


def _skill_folders(root: Path) -> Iterator[Path]:
    for base, dirs, _ in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP)
        if skill_file(Path(base)) is not None:
            yield Path(base)


def _relative(path: Path, root: Path) -> str:
    path = Path(os.path.abspath(path))
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


# ── the commands ───────────────────────────────────────────────────────


def _list(project: Project, args: argparse.Namespace, out: TextIO) -> int:
    found = list(project.skills.values())
    if args.json:
        _json(out, [f.to_json() for f in found])
    elif not found:
        out.write("no skills: a skill is a folder with a SKILL.md in it\n")
    for f in [] if args.json else found:
        skill = f.skill
        used = ", ".join(f.agents) if f.agents else ("no agent" if project.loaded else "?")
        out.write(f"{skill.name}  {skill.kind}  agents: {used}  {skill.file}\n")
        out.write(f"    {skill.description}\n")
        if skill.steps:
            out.write(f"    {' > '.join(s.target for s in skill.steps)}\n")
    _say_not_loaded(project, "their agents are not shown")
    return 0


def _show(project: Project, args: argparse.Namespace, out: TextIO) -> int:
    found = [f for f in project.skills.values() if f.skill.name == args.name]
    if not found:
        have = ", ".join(sorted({f.skill.name for f in project.skills.values()})) or "none"
        print(f"operonx skills: no skill {args.name!r}. The skills: {have}", file=sys.stderr)
        return 1
    if args.json:
        _json(out, [{**f.to_json(), "body": f.skill.body} for f in found])
    for f in [] if args.json else found:
        skill = f.skill
        out.write(f"{skill.name}  ({skill.kind}, {skill.hash})  {skill.file}\n")
        out.write(f"{skill.description}\n")
        if f.agents:
            out.write(f"agents: {', '.join(f.agents)}\n")
        if skill.tools is not None:
            out.write(f"tools: {', '.join(skill.tools)}\n")
        if skill.inputs:
            out.write(f"inputs: {', '.join(f'{k}: {v}' for k, v in skill.inputs.items())}\n")
        if skill.files:
            out.write(f"files: {', '.join(skill.files)}\n")
        if skill.body:
            out.write(f"\n{skill.body}\n")
        if skill.steps:
            out.write("\nsteps:\n")
        kinds = f.kinds or (None,) * len(skill.steps)
        for step, kind in zip(skill.steps, kinds):
            named = f" as {step.name}" if step.name else ""
            runs = f" ({kind})" if kind else ""
            out.write(f"  {step.n}. {step.target}{named}{runs}: {step.label}\n")
        out.write("\n")
    _say_not_loaded(project, "its agents are not shown")
    return 0


def _lint(project: Project, args: argparse.Namespace, out: TextIO) -> int:
    problems = sorted(project.problems, key=lambda p: (p.file, p.line, p.rule))
    unused = [f.skill.file for f in project.skills.values() if project.loaded and not f.agents]
    notes = [
        *project.notes,
        *(f"{file}: no agent of the project has it: S3 to S6 not checked" for file in unused),
    ]
    if args.json:
        _json(
            out,
            {
                "skills": len(project.skills),
                "problems": [p.to_json() for p in problems],
                "notes": notes,
                "agents": {"checked": project.loaded, "why": project.why or None},
            },
        )
    else:
        for problem in problems:
            out.write(f"{problem}\n")
        for note in notes:
            out.write(f"note: {note}\n")
        count = f"{len(problems)} problem(s)" if problems else "clean"
        out.write(f"operonx skills lint: {len(project.skills)} skill(s), {count}\n")
    _say_not_loaded(project, "S3 to S6 are not all checked")
    # Not loading is a problem of its own: a check that did not run is no pass.
    return 1 if problems or project.failed else 0


def _say_not_loaded(project: Project, result: str) -> None:
    if not project.loaded:
        print(f"operonx skills: {project.why}: {result}", file=sys.stderr)


def _json(out: TextIO, value: Any) -> None:
    out.write(json.dumps(value, indent=1, ensure_ascii=False) + "\n")


@contextmanager
def _stdout() -> Iterator[TextIO]:
    """The real stdout, while what the project prints goes to stderr."""
    from operonx.ir._stdout import reserved_stdout

    with reserved_stdout() as out:
        yield out


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="operonx skills",
        description="The skills of a project's agents: list them, show one, check them.",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    commands = {
        "list": (_list, "every skill: its kind, its agents, its steps"),
        "show": (_show, "one skill in full"),
        "lint": (_lint, "check every skill (S1 to S6); exits 1 on a problem"),
    }
    for name, (run, summary) in commands.items():
        p = sub.add_parser(name, help=summary, description=summary)
        if name == "show":
            p.add_argument("name", help="the skill's name")
        p.add_argument("dir", nargs="?", default=".", help="the project (default: here)")
        p.add_argument("--json", action="store_true", help="as JSON")
        p.set_defaults(run=run)
    args = parser.parse_args(argv)
    root = Path(args.dir)
    if not root.is_dir():
        print(f"operonx skills: {root} is not a folder", file=sys.stderr)
        return 2
    with _stdout() as out:
        return args.run(read_project(root), args, out)
