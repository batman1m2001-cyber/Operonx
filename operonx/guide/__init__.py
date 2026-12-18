"""The guides for coding assistants — Markdown shipped with each operonx package.

operonx ships this directory; every other operonx package (operonx-agents,
operonx-kb) ships its own and registers it under the ``operonx.guides``
entry point::

    [project.entry-points."operonx.guides"]
    agents = "operonx_agents.guide"

A project keeps a copy of every installed guide in ``.operonx/guide/``, one
folder per package, plus a generated ``README.md`` index::

    .operonx/guide/README.md     each installed package, its version, its pages
    .operonx/guide/core/…
    .operonx/guide/agents/…

:func:`sync` writes it — ``operonx init``, ``operonx guide``, and any
``operonx`` command run inside a project whose copy is stale. The copy is
generated: a package that is no longer installed loses its folder. It also
keeps two marked blocks in the project's ``AGENTS.md`` current — the
sheet (``operonx know --sheet``) with the installed guides, and the commands
under "## Commands" (``operonx init``'s, with the project's toolchain) — and
the rest of that file is the user's; ``operonx gen`` refreshes those two
blocks too (:func:`refresh_agents_md`). A project
made before the commands were marked gets the marked block when its
"## Commands" section holds nothing the block does not (an older copy of
it); a section someone edited is left alone. Last, it writes
``.operonx/catalog.md`` (:mod:`operonx.guide.catalog`) from the code.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

__all__ = [
    "AGENTS_BEGIN",
    "AGENTS_END",
    "CLAUDE_SETTINGS",
    "COMMANDS_BEGIN",
    "COMMANDS_END",
    "COPY_DIR",
    "Guide",
    "HOOK_COMMAND",
    "agents_block",
    "commands_block",
    "toolchain_of",
    "changes",
    "files",
    "find_project",
    "hook_entry",
    "read_hook_entry",
    "installed",
    "pages",
    "path",
    "refresh_agents_md",
    "refresh_claude_settings",
    "sync",
]

#: Where a project keeps its copy of the guides, relative to its root.
COPY_DIR = Path(".operonx") / "guide"
#: The entry-point group a package registers its guide under.
GROUP = "operonx.guides"
#: The marked block of AGENTS.md that :func:`sync` rewrites.
AGENTS_BEGIN = "<!-- operonx:guide -->"
AGENTS_END = "<!-- /operonx:guide -->"
#: The marked block under AGENTS.md's "## Commands" that :func:`sync` rewrites.
COMMANDS_BEGIN = "<!-- operonx:commands -->"
COMMANDS_END = "<!-- /operonx:commands -->"
#: Claude Code's project settings, where :func:`refresh_claude_settings` puts the hook.
CLAUDE_SETTINGS = Path(".claude") / "settings.json"
#: The hook's command, per toolchain: run from the project folder.
HOOK_COMMAND = {"uv": "uv run --no-sync operonx check --hook", "pip": "operonx check --hook"}
#: What marks a hook as operonx's own, whatever runs it.
HOOK_MARK = "operonx check --hook"
#: The same for the hook before a read.
READ_HOOK_MARK = "operonx check --read-hook"
_COMMANDS = re.compile(r"^## Commands\n(.*?)(?=^## |\Z)", re.M | re.S)
_HEADER = re.compile(r"<!--\s*operonx-guide\s*(.*?)\s*-->")


@dataclass(frozen=True)
class Guide:
    """One installed package's guide."""

    name: str  # the folder in the copy: "core", "agents", "kb"
    dist: str  # the distribution: "operonx", "operonx-agents"
    version: str
    dir: Path

    def pages(self) -> List[Path]:
        """Its pages in reading order: ``README.md`` first, then the numbered ones."""
        first = [self.dir / "README.md"] if (self.dir / "README.md").is_file() else []
        return first + sorted(self.dir.glob("[0-9]*.md"))


def path() -> Path:
    """The core guide's directory."""
    return Path(__file__).resolve().parent


def pages() -> List[Path]:
    """The core guide's pages, in reading order (``README.md`` first)."""
    return _core().pages()


def _core() -> Guide:
    from operonx import __version__

    return Guide("core", "operonx", __version__, path())


def installed() -> List[Guide]:
    """Every installed package's guide: core first, then by name."""
    from importlib.metadata import entry_points

    found: Dict[str, Guide] = {}
    for ep in entry_points(group=GROUP):
        if ep.name == "core" or ep.name in found:
            continue
        try:
            module = ep.load()
        except Exception:  # a broken install must not break every command
            continue
        where = Path(getattr(module, "__file__", "") or "").resolve().parent
        if not where.is_dir():
            continue
        dist = ep.dist.name if ep.dist else ep.name
        version = ep.dist.version if ep.dist else "?"
        found[ep.name] = Guide(ep.name, dist, version, where)
    return [_core()] + [found[k] for k in sorted(found)]


def _title(page: Path) -> str:
    for line in page.read_text(encoding="utf-8").splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return page.stem


def _index(guides: List[Guide]) -> str:
    stamp = " ".join(f"{g.name}={g.version}" for g in guides)
    lines = [
        f"<!-- operonx-guide {stamp} -->",
        "# operonx guides",
        "",
        "Generated by `operonx guide` from the installed packages; do not edit.",
        "Every example in these pages is tested against the version named here.",
        "",
        "Start at [core/README.md](core/README.md), then read the page for what you use.",
    ]
    for g in guides:
        lines += ["", f"## {g.name} — {g.dist} {g.version}", ""]
        for page in g.pages():
            rel = f"{g.name}/{page.name}"
            lines.append(f"- [{rel}]({rel}) — {_title(page)}")
    lines += [
        "",
        "Another operonx package (`uv add operonx-agents` or `pip install operonx-agents`;",
        "`operonx-kb` the same) adds its guide here at the next `operonx` command, or",
        "`operonx guide`.",
        "",
    ]
    return "\n".join(lines)


def files(guides: Optional[List[Guide]] = None) -> Dict[str, bytes]:
    """The whole copy, by path relative to ``.operonx/guide/``."""
    guides = installed() if guides is None else guides
    out = {"README.md": _index(guides).encode("utf-8")}
    for g in guides:
        for page in g.pages():
            out[f"{g.name}/{page.name}"] = page.read_bytes()
    return out


def _stamp(text: str) -> Dict[str, str]:
    m = _HEADER.search(text)
    if not m:
        return {}
    return dict(kv.split("=", 1) for kv in m.group(1).split() if "=" in kv)


def _copied(project: Path) -> Dict[str, str]:
    index = project / COPY_DIR / "README.md"
    try:
        return _stamp(index.read_text(encoding="utf-8"))
    except OSError:
        return {}


def changes(project: Union[str, Path], guides: Optional[List[Guide]] = None) -> List[str]:
    """What a sync would change, one entry per package (``+agents 0.1.1``,
    ``core 1.16.0 → 1.17.0``, ``-kb``); empty when the copy is current."""
    guides = installed() if guides is None else guides
    project = Path(project)
    old = _copied(project)
    out = []
    for g in guides:
        if g.name not in old:
            out.append(f"+{g.name} {g.version}")
        elif old[g.name] != g.version:
            out.append(f"{g.name} {old[g.name]} → {g.version}")
    out += [f"-{name}" for name in old if name not in {g.name for g in guides}]
    if not out and not _matches(project / COPY_DIR, files(guides)):
        out.append("pages changed")
    return out


def _matches(dest: Path, want: Dict[str, bytes]) -> bool:
    if not dest.is_dir():
        return False
    have = {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()}
    if have != set(want):
        return False
    return all((dest / rel).read_bytes() == data for rel, data in want.items())


def toolchain_of(project: Union[str, Path]) -> str:
    """How *project* is set up: ``"uv"`` once it has a ``uv.lock`` (``uv run``
    and ``uv sync`` write one), else ``"pip"``."""
    return "uv" if (Path(project) / "uv.lock").is_file() else "pip"


def agents_block(guides: Optional[List[Guide]] = None, toolchain: str = "uv") -> str:
    """The marked block :func:`sync` (and ``operonx gen``) keeps in AGENTS.md: the sheet of
    :mod:`operonx.know.sheet`, the installed packages, and *toolchain*'s upgrade commands."""
    from operonx.cli.init import TOOLCHAINS

    guides = installed() if guides is None else guides
    names = ", ".join(f"{g.dist} {g.version}" for g in guides)
    t = TOOLCHAINS[toolchain]
    refresh = f"`{t['run']}operonx guide`"
    from operonx.know.sheet import render

    # the sheet (operonx know --sheet), its headings one level down, under "## operonx"
    body = render().split("\n", 1)[1].strip("\n")
    body = re.sub(r"^## ", "### ", body, flags=re.M)
    return (
        f"{AGENTS_BEGIN}\n"
        f"{body}\n\n"
        f"Installed: {names}. The long guide, for people: `.operonx/guide/README.md`.\n"
        f"Upgrade: `{t['upgrade']}`, then {refresh}\n"
        f"(after `{t['add']} operonx-agents` or `operonx-kb`, just {refresh}).\n"
        f"{AGENTS_END}"
    )


def commands_block(toolchain: str = "uv") -> str:
    """The marked block :func:`sync` keeps under AGENTS.md's "## Commands":
    ``operonx init``'s, naming *toolchain*'s commands."""
    from operonx.cli.init import commands

    return commands(toolchain)


def _words(text: str) -> set:
    return {" ".join(line.split()) for line in text.splitlines() if line.strip()}


def _sync_commands(text: str, block: str) -> str:
    begin, end = text.find(COMMANDS_BEGIN), text.find(COMMANDS_END)
    if begin != -1 and end > begin:
        return text[:begin] + block + text[end + len(COMMANDS_END) :]
    # unmarked: an older init's section is replaced, never one someone added to
    found = _COMMANDS.search(text)
    if found is None or not _words(found.group(1)) or not _words(found.group(1)) <= _words(block):
        return text
    return text[: found.start(1)] + "\n" + block + "\n\n" + text[found.end(1) :]


def _sync_agents_md(project: Path, block: str, commands: Optional[str] = None) -> bool:
    agents = project / "AGENTS.md"
    if not agents.is_file():
        return False
    text = agents.read_text(encoding="utf-8")
    begin, end = text.find(AGENTS_BEGIN), text.find(AGENTS_END)
    if begin != -1 and end > begin:
        new = text[:begin] + block + text[end + len(AGENTS_END) :]
    else:
        new = text.rstrip("\n") + "\n\n## operonx\n\n" + block + "\n"
    if commands is not None:
        new = _sync_commands(new, commands)
    if new == text:
        return False
    agents.write_text(new, encoding="utf-8")
    return True


def refresh_agents_md(project: Union[str, Path], toolchain: Optional[str] = None) -> bool:
    """Only AGENTS.md's two marked blocks made current (``operonx gen`` calls it, so the
    sheet follows the installed operonx); the guide copy is :func:`sync`'s. False when
    nothing changed or the project has no AGENTS.md. Without *toolchain*, the one its
    commands block already names (a new uv project has no ``uv.lock`` yet)."""
    project = Path(project)
    if not (project / "AGENTS.md").is_file():
        return False
    toolchain = toolchain or _named_toolchain(project)
    return _sync_agents_md(project, agents_block(toolchain=toolchain), commands_block(toolchain))


def _named_toolchain(project: Path) -> str:
    """The toolchain AGENTS.md's commands block names, else :func:`toolchain_of`."""
    try:
        text = (project / "AGENTS.md").read_text(encoding="utf-8")
    except OSError:
        text = ""
    begin, end = text.find(COMMANDS_BEGIN), text.find(COMMANDS_END)
    if begin != -1 and "uv run " in text[begin:end]:
        return "uv"
    return toolchain_of(project)


def hook_entry(toolchain: str = "uv") -> Dict[str, Any]:
    """The ``PostToolUse`` entry of ``.claude/settings.json``: after Claude Code edits a
    file, ``operonx check --hook`` (:mod:`operonx.cli.check`). uv's ``--no-sync`` runs the
    project's environment as it is, with no sync on each edit."""
    return {
        "matcher": "Edit|Write|MultiEdit|NotebookEdit",
        "hooks": [{"type": "command", "command": HOOK_COMMAND[toolchain], "timeout": 30}],
    }


def read_hook_entry(toolchain: str = "uv") -> Dict[str, Any]:
    """The ``PreToolUse`` entry: before Claude Code reads a file, ``operonx check
    --read-hook``, which refuses a large file asked for whole and names ``operonx map``."""
    command = HOOK_COMMAND[toolchain].replace(HOOK_MARK, READ_HOOK_MARK)
    return {"matcher": "Read", "hooks": [{"type": "command", "command": command, "timeout": 15}]}


def _placed(entries: List[Any], want: Dict[str, Any], mark: str) -> List[Any]:
    """*entries* with *want* in the place of the entry whose command holds *mark* (at the
    end when there is none); other entries, and other hooks of that entry, are kept."""

    def ours(hook: Any) -> bool:
        return isinstance(hook, dict) and mark in str(hook.get("command", ""))

    out: List[Any] = []
    placed = False
    for entry in entries:
        inner = entry.get("hooks") if isinstance(entry, dict) else None
        if not isinstance(inner, list) or not any(ours(h) for h in inner):
            out.append(entry)
            continue
        others = [h for h in inner if not ours(h)]
        if others:
            out.append({**entry, "hooks": others})
        if not placed:
            out.append(want)
            placed = True
    if not placed:
        out.append(want)
    return out


def refresh_claude_settings(project: Union[str, Path], toolchain: Optional[str] = None) -> bool:
    """Put :func:`hook_entry` and :func:`read_hook_entry` in *project*'s
    ``.claude/settings.json`` (``operonx init`` and ``operonx gen`` call it): the file's
    other keys and hooks are kept, and only an entry whose command runs ``operonx check
    --hook`` or ``--read-hook`` is replaced. A file that is not a JSON object is left
    alone. True when the file changed."""
    import json

    project = Path(project)
    path = project / CLAUDE_SETTINGS
    toolchain = toolchain or _named_toolchain(project)
    try:
        settings = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        return False
    hooks = settings.get("hooks", {}) if isinstance(settings, dict) else None
    if not isinstance(hooks, dict):
        return False
    wanted = (
        ("PostToolUse", hook_entry(toolchain), HOOK_MARK),
        ("PreToolUse", read_hook_entry(toolchain), READ_HOOK_MARK),
    )
    if not all(isinstance(hooks.get(event, []), list) for event, _, _ in wanted):
        return False
    new_hooks = dict(hooks)
    for event, want, mark in wanted:
        new_hooks[event] = _placed(hooks.get(event, []), want, mark)
    new = {**settings, "hooks": new_hooks}
    if path.is_file() and new == settings:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(new, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return True


def sync(project: Union[str, Path], toolchain: Optional[str] = None) -> List[str]:
    """Make ``<project>/.operonx/guide/`` the installed guides, and AGENTS.md's
    blocks name them and the commands, with *toolchain*'s (default: the project's,
    :func:`toolchain_of`). Returns what changed (:func:`changes`); running
    it twice changes nothing."""
    project = Path(project)
    toolchain = toolchain or toolchain_of(project)
    guides = installed()
    done = changes(project, guides)
    want = files(guides)
    dest = project / COPY_DIR
    if done:
        dest.mkdir(parents=True, exist_ok=True)
        for old in list(dest.iterdir()):  # the copy is generated: anything else goes
            keep = old.name in {g.name for g in guides} if old.is_dir() else old.name in want
            if not keep:
                shutil.rmtree(old) if old.is_dir() else old.unlink()
        for g in guides:
            folder = dest / g.name
            for old in folder.glob("*") if folder.is_dir() else ():
                if f"{g.name}/{old.name}" not in want:
                    shutil.rmtree(old) if old.is_dir() else old.unlink()
        for rel, data in want.items():
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.is_file() or target.read_bytes() != data:
                target.write_bytes(data)
    _sync_agents_md(project, agents_block(guides, toolchain), commands_block(toolchain))
    from operonx.guide import catalog

    catalog.write(project)
    return done


def find_project(start: Optional[Path] = None) -> Optional[Path]:
    """The nearest directory at or above *start* holding ``operonx.toml``."""
    start = (start or Path.cwd()).resolve()
    for candidate in (start, *start.parents):
        if (candidate / "operonx.toml").is_file():
            return candidate
    return None
