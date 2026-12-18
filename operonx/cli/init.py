"""`operonx init` — a new project: a starter ``gen.yaml``, then ``operonx gen``.

``gen.yaml`` is the project's map (:mod:`operonx.gen`): init writes a tiny one (a
command-line program by default, a service with ``--app``), the files around it that
are not generated (``pyproject.toml``, ``.gitignore``, ``README.md``, ``AGENTS.md``
and ``CLAUDE.md`` pointing at it), then runs the generator, so ``operonx check``
passes on the new project at once. From there the project grows by its spec:
``AGENTS.md`` says how (read the requirement once, write ``gen.yaml``, then work
node by node from ``operonx gen --packet``).

A file that already exists is kept (``--force`` overwrites it), so a second ``init``
writes nothing; ``gen`` itself never rewrites the project's own code.

A project is set up and run with uv or with plain pip (``--uv`` / ``--pip``; by
default uv when it is on PATH). Only the commands the project's docs name differ:
``pyproject.toml`` works with both, its test tools being the ``test`` extra that
uv's ``dev`` group points at. The project also gets ``.operonx/guide/``, the
guides of every installed operonx package (what ``operonx guide`` writes), and
``.claude/settings.json``'s hooks: ``operonx check --hook`` after each edit and
``--read-hook`` before a read
(:func:`operonx.guide.refresh_claude_settings`; ``gen`` keeps it too).
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

__all__ = [
    "AGENTS_MD",
    "TOOLCHAINS",
    "InitError",
    "InitResult",
    "default_toolchain",
    "init_project",
    "next_steps",
    "plan",
]

_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")

#: The commands a project's docs name, per toolchain. With pip, the
#: project's ``.venv`` is made and activated by hand, so a command needs
#: no prefix once it is active.
TOOLCHAINS: Dict[str, Dict[str, str]] = {
    "uv": {
        "run": "uv run ",
        "setup": "uv sync",
        "upgrade": "uv lock --upgrade-package operonx && uv sync",
        "add": "uv add",
        "shell": "",
    },
    "pip": {
        "run": "",
        "setup": (
            "python -m venv .venv\n"
            "source .venv/bin/activate   # Windows: .venv\\Scripts\\activate\n"
            'pip install -e ".[test]"'
        ),
        "upgrade": "pip install -U operonx",
        "add": "pip install",
        "shell": (
            "Run every command in the project's `.venv`: `source .venv/bin/activate`\n"
            "first in each new shell (Windows: `.venv\\Scripts\\activate`).\n\n"
        ),
    },
}

GEN_YAML = """\
# The project's map: `operonx gen --explain` lists every field, `operonx gen` writes
# the project from it. Point each node at the requirement it answers with `req:`
# (`requirements: <file>` here, then `operonx gen --outline <file>` lists the items).
project: {{name}}
{{kind}}

graphs:
  greet:
    in: {who: str}
    out: {text: str}
    steps:
      - greeting: {transform: greeting, in: {who: who}, out: {text: str}}
{{entry}}"""

_PROGRAM = (
    "program: {{pkg}}.py",
    "\ncommands:\n  hello:\n    says: Say hello.\n    args: {--who: str=world}\n    graph: greet\n",
)
_APP = ("app: main", "\nservices:\n  hello:\n    http: POST /greet\n    graph: greet\n")

#: AGENTS.md: how to work in the project. Its commands block is :func:`commands`'s,
#: which ``operonx guide`` keeps current; the guide block is filled by it too.
AGENTS_MD = """\
# AGENTS.md — {{name}}

This is an **operonx** project (made with operonx {{version}}). `gen.yaml` is its map: the
requirement's items, the graphs and their steps, the {{entries}}. `operonx gen` writes
the project from it. A generated file says so in its first line: change `gen.yaml`,
not that file. The project's own code is `src/{{pkg}}/steps.py`, `hooks.py` and
`queries.py`: `gen` appends a typed stub for each new node there and never changes
what is written.

## Start from the requirement

1. Read the requirement once: `operonx gen --outline <file>` lists its items; `operonx gen --explain` is the spec's vocabulary.
2. Write `gen.yaml`, each node with `req:` pointing at the items it answers; run `operonx gen` until it prints no problem and no uncovered item.
3. Then work only from packets: `operonx gen --status` names the next node; `operonx gen --packet NAME` holds all you need to fill it.
4. After each node: `operonx gen --test NAME`, then `operonx check` and the command it serves.

The sheet under "## operonx" below is enough for ordinary work; look up only what it does
not show, with `{{run}}operonx know <name>`. Never write an operonx API from memory.

## Commands

{{commands}}
"""

COMMANDS = """\
<!-- operonx:commands -->
{{shell}}```bash
{{run}}operonx gen            # write what gen.yaml says; --status, --packet NAME, --test NAME
{{run}}operonx check          # gen, lint, tests, graphs, routes: one verdict
{{run}}operonx know           # the map of blocks and recipes; `operonx know llm`
{{run}}pytest                 # the tests: keep them green
{{run}}operonx lint           # the conventions, checked (operonx lint --rules)
{{run}}operonx serve --list   # a service's routes, and where it listens
```
<!-- /operonx:commands -->"""

README_MD = """\
# {{name}}

An [operonx](https://pypi.org/project/operonx/) project. `gen.yaml` is its map and
`AGENTS.md` says how to work here.

## Run

```bash
{{setup}}
{{run}}operonx check   # gen, lint, the tests, every graph built: one verdict
{{try}}
```
"""

PYPROJECT = """\
[project]
name = "{{dist}}"
version = "0.1.0"
description = ""
requires-python = ">=3.10"
dependencies = [
    "{{operonx}}>={{version}}",
    "python-dotenv>=1.0",  # operonx.bootstrap() reads .env with it
]

[project.optional-dependencies]
test = [  # pip: pip install -e ".[test]"
    "pytest>=8",
]

[dependency-groups]
dev = ["{{dist}}[test]"]  # uv: `uv sync` installs the test extra too

[tool.pytest.ini_options]
pythonpath = ["."]  # the generated code imports src.<project>
testpaths = ["tests"]

[tool.ruff]
src = ["."]
extend-exclude = [".operonx"]  # generated: the guides `operonx guide` copies in

[tool.ruff.lint]
select = ["E", "F", "I", "W"]
ignore = ["E501"]  # ruff format keeps lines short; a long string stays whole
{{sources}}"""

GITIGNORE = """\
# secrets
.env

# recorded runs, job output, an agent's saved runs
.operonx/runs/
.operonx/agent_runs.db*
# generated from the code by `operonx guide`
.operonx/catalog.md
out/

# Python
.venv/
__pycache__/
*.py[cod]
.pytest_cache/
.ruff_cache/
"""


def default_toolchain() -> str:
    """uv when it is installed, else pip."""
    return "uv" if shutil.which("uv") else "pip"


def _pkg(name: str) -> str:
    """The project's Python package, as :mod:`operonx.gen` names it."""
    return re.sub(r"[^a-z0-9_]", "_", name.lower())


def next_steps(toolchain: str, *, app: bool = False, name: str = "app") -> List[str]:
    """What to run after ``cd``: set up, check, then try it."""
    run = TOOLCHAINS[toolchain]["run"]
    try_it = f"{run}operonx serve" if app else f"{run}python {_pkg(name)}.py hello --who ada"
    return [*TOOLCHAINS[toolchain]["setup"].split("\n"), f"{run}operonx check", try_it]


class InitError(Exception):
    """The project cannot be written as asked."""


@dataclass
class InitResult:
    root: Path
    name: str
    app: bool = False
    toolchain: str = "uv"
    created: List[str] = field(default_factory=list)
    overwritten: List[str] = field(default_factory=list)
    kept: List[str] = field(default_factory=list)
    #: ``operonx gen``'s exit status (0: the project agrees with its gen.yaml).
    gen: int = 0


def _render(text: str, values: Dict[str, str]) -> str:
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


_COMMENT = re.compile(r"^(\S.*?\S|\S)\s{2,}(# .*)$")


def _align(markdown: str) -> str:
    """Line up the ``# comments`` of each shell block: a toolchain's commands
    differ in length, so no column can be written into the template."""
    out: List[str] = []
    block: Optional[List[str]] = None
    for line in markdown.split("\n"):
        if block is None:
            out.append(line)
            if line.startswith("```bash"):
                block = []
        elif line.startswith("```"):
            found = [_COMMENT.match(b) for b in block]
            # a long one-off line (a curl) keeps its comment beside it
            width = max((len(m.group(1)) for m in found if m and len(m.group(1)) <= 40), default=0)
            out += [
                f"{m.group(1):<{max(width, len(m.group(1))) + 3}}{m.group(2)}" if m else b
                for b, m in zip(block, found)
            ]
            out.append(line)
            block = None
        else:
            block.append(line)
    return "\n".join(out + (block or []))


def commands(toolchain: str = "uv") -> str:
    """The marked commands block of AGENTS.md, naming *toolchain*'s commands."""
    return _align(_render(COMMANDS, TOOLCHAINS[toolchain]))


def operonx_checkout(start: Path) -> Optional[Path]:
    """The operonx source checkout *start* is inside, if any: the nearest
    ``pyproject.toml`` above it that names the ``operonx`` project."""
    try:
        import tomllib
    except ImportError:  # pragma: no cover - 3.10
        import tomli as tomllib

    for folder in [start, *start.parents]:
        manifest = folder / "pyproject.toml"
        if not manifest.is_file():
            continue
        try:
            name = (
                tomllib.loads(manifest.read_text(encoding="utf-8")).get("project", {}).get("name")
            )
        except (OSError, ValueError):
            continue
        if name == "operonx":
            return folder
    return None


def _sources(root: Path, editable: Optional[Path]) -> str:
    """The pyproject's ``[tool.uv.sources]`` pinning an operonx checkout."""
    if editable is None:
        return ""
    target = Path(editable).resolve()
    if not (target / "operonx" / "__init__.py").is_file():
        raise InitError(f"--editable {editable}: no operonx package there (no operonx/__init__.py)")
    try:
        where = Path(os.path.relpath(target, root.resolve())).as_posix()
    except ValueError:  # another drive
        where = target.as_posix()
    return (
        "\n# operonx from a checkout, not PyPI (`operonx init --editable`)\n"
        f'[tool.uv.sources]\noperonx = {{ path = "{where}", editable = true }}\n'
    )


def plan(
    name: str,
    *,
    app: bool = False,
    root: Optional[Path] = None,
    editable: Optional[Path] = None,
    toolchain: str = "uv",
) -> Dict[str, bytes]:
    """Every file init writes for a project called *name* (``operonx gen`` writes the
    rest), by path, its docs naming *toolchain*'s commands. With *editable*, the
    project's operonx is that checkout."""
    from operonx import __version__

    if not _NAME.match(name):
        raise InitError(
            f"project name {name!r} must start with a letter and hold only letters, "
            "digits, '-' and '_' — pass --name"
        )
    if toolchain not in TOOLCHAINS:
        raise InitError(f"no toolchain {toolchain!r} (have: {', '.join(TOOLCHAINS)})")
    pkg = _pkg(name)
    kind, entry = _APP if app else _PROGRAM
    run = TOOLCHAINS[toolchain]["run"]
    values = {
        **TOOLCHAINS[toolchain],
        "name": name,
        "pkg": pkg,
        "dist": name.replace("_", "-").lower(),
        "version": __version__,
        "operonx": "operonx[serve]" if app else "operonx",
        "entries": "services" if app else "commands",
        "try": (
            f"{run}operonx serve   # POST /greet on :8000"
            if app
            else f"{run}python {pkg}.py hello --who ada"
        ),
        "sources": _sources(Path(root or "."), editable),
    }
    values["kind"] = _render(kind, values)
    values["entry"] = entry
    values["commands"] = commands(toolchain)
    texts = {
        "gen.yaml": GEN_YAML,
        "pyproject.toml": PYPROJECT,
        ".gitignore": GITIGNORE,
        "README.md": README_MD,
        "AGENTS.md": AGENTS_MD,
        "CLAUDE.md": "@AGENTS.md\n",
    }
    out = {}
    for rel, text in texts.items():
        text = _render(text, values)
        out[rel] = (_align(text) if rel.endswith(".md") else text).encode("utf-8")
    return out


def init_project(
    root: Path,
    *,
    name: Optional[str] = None,
    app: bool = False,
    force: bool = False,
    editable: Optional[Path] = None,
    toolchain: Optional[str] = None,
    generate: bool = True,
) -> InitResult:
    """Write the starter files into *root* (a file there is kept unless *force*), then
    run ``operonx gen`` on it (unless not *generate*). Its docs name *toolchain*'s commands (``"uv"`` or
    ``"pip"``; by default uv when it is installed).

    *editable* pins operonx to that checkout (``[tool.uv.sources]``); a
    project made inside an operonx checkout pins it without being asked —
    there, PyPI's operonx is never the one being worked on."""
    root = Path(root)
    if root.exists() and not root.is_dir():
        raise InitError(f"{root} exists and is not a directory")
    name = name or root.resolve().name
    if editable is None:
        editable = operonx_checkout(root.resolve())
    toolchain = toolchain or default_toolchain()
    files = plan(name, app=app, root=root, editable=editable, toolchain=toolchain)
    result = InitResult(root=root, name=name, app=app, toolchain=toolchain)
    for rel, content in files.items():
        path = root / rel
        if path.exists():
            if not force:
                result.kept.append(rel)
                continue
            result.overwritten.append(rel)
        else:
            result.created.append(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    if generate:
        from operonx.cli.gen import main as gen_main

        result.gen = gen_main([str(root)])
    from operonx import guide

    guide.sync(root, toolchain=toolchain)  # generated, so always current — never "kept"
    settings = guide.CLAUDE_SETTINGS.as_posix()
    new = not (root / settings).exists()
    if guide.refresh_claude_settings(root, toolchain) and new:  # operonx check after each edit
        result.created.append(settings)
    return result
