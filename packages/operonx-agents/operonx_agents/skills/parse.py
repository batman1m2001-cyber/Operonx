"""One skill's folder, read: ``SKILL.md`` into a :class:`Skill`, and what is wrong with it.

Everything here comes from the file alone (rules S1 and S2, and the syntax of
the step lines, reported as S3). What needs the agent is in
:mod:`operonx_agents.skills.bind`.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml
from pydantic import BaseModel

from operonx_agents.errors import AgentsError

__all__ = [
    "INPUT_TYPES",
    "Skill",
    "SkillError",
    "SkillProblem",
    "Step",
    "parse_skill",
    "skill_file",
]

SKILL_FILE = "SKILL.md"

#: ``inputs:`` types, by the name the file uses.
INPUT_TYPES: Dict[str, type] = {
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "list": list,
    "dict": dict,
}

#: A reference file longer than this is not kept for ``load_skill``.
MAX_FILE_BYTES = 1_000_000

_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_ITEM = re.compile(r"^(\s*)(?:\d+[.)]|[-*+])\s+(.*)$")
_STEP = re.compile(r"^(\d+)\.\s+`([^`]+)`(?:\s+as\s+(\S+?)(?=\s|—|–))?\s*(?:—|–|--?)\s*(\S.*)$")
# PyYAML ends a plain word at `?` inside {...}, so `{reason: str?}` needs quotes there.
_OPTIONAL = re.compile(rf"(:\s*)((?:{'|'.join(INPUT_TYPES)})\?)(?=\s*(?:[,}}#]|$))")
_STEP_FORM = "Write it as: 1. `target` — what it does (or: 1. `target` as name — what it does)."


@dataclass(frozen=True)
class SkillProblem:
    """One thing wrong with a skill: where, which rule (``S1`` to ``S6``;
    empty for a problem with the folder or ``only=``), what, and the fix."""

    file: str
    line: int
    rule: str
    message: str
    fix: str = ""
    skill: str = ""

    def __str__(self) -> str:
        where = f"{self.file}:{self.line}" if self.line else self.file
        rule = f"[{self.rule}] " if self.rule else ""
        return f"{where}: {rule}{self.message} {self.fix}".rstrip()

    def to_json(self) -> Dict[str, Any]:
        return {
            "file": self.file,
            "line": self.line,
            "rule": self.rule,
            "message": self.message,
            "fix": self.fix,
        }


class SkillError(AgentsError, ValueError):
    """A skill cannot be used as written. ``problems`` holds every
    :class:`SkillProblem` found, not only the first."""

    def __init__(self, problems: Sequence[SkillProblem]) -> None:
        self.problems = list(problems)
        super().__init__("\n".join(str(p) for p in self.problems))


@dataclass(frozen=True)
class Step:
    """One line of ``## Steps``: ``1. `target` as name — label``."""

    n: int
    target: str
    label: str
    line: int
    name: Optional[str] = None


@dataclass(frozen=True)
class Skill:
    """A skill as its file says it.

    Attributes:
        name: What the agent calls it; the folder's name.
        description: One line: when to use it.
        kind: ``"guide"`` (words the model reads) or ``"procedure"``
            (fixed steps, run as one tool).
        body: The text after the frontmatter, a procedure's without its
            ``## Steps``.
        file: The ``SKILL.md``, as the path given to ``Skills`` reaches it.
        hash: The first 12 hex digits of the sha256 of ``SKILL.md`` (line
            ends as LF, so a checkout on Windows has the same hash).
        tools: What the skill may call; ``None`` when the file does not say.
        inputs: A procedure's arguments, ``{name: type}``; a type ending in
            ``?`` is optional.
        steps: A procedure's steps, in order.
        files: The other text files of the folder, by relative path.
        skipped: The files that cannot be read as text, and why.
        lines: The line of each frontmatter key, for messages.
    """

    name: str
    description: str
    kind: str
    body: str
    file: str
    hash: str
    tools: Optional[Tuple[str, ...]] = None
    inputs: Dict[str, str] = field(default_factory=dict, hash=False)
    steps: Tuple[Step, ...] = ()
    files: Dict[str, str] = field(default_factory=dict, repr=False, compare=False)
    skipped: Dict[str, str] = field(default_factory=dict, repr=False, compare=False)
    lines: Dict[str, int] = field(default_factory=dict, repr=False, compare=False)


def skill_file(folder: Path) -> Optional[str]:
    """The name of ``folder``'s ``SKILL.md`` as the disk spells it (another
    case works on Windows and not on Linux), or ``None``."""
    try:
        names = [n for n in os.listdir(folder) if n.casefold() == SKILL_FILE.casefold()]
    except OSError:
        return None
    return SKILL_FILE if SKILL_FILE in names else (names[0] if names else None)


def parse_skill(folder: Path, shown: str) -> Tuple[Skill, List[SkillProblem]]:
    """The skill in ``folder`` and its problems. A broken file still gives a
    :class:`Skill` holding what could be read, so it can be listed.
    ``shown`` is how messages write the path of its ``SKILL.md``."""
    problems: List[SkillProblem] = []

    def bad(line: int, rule: str, message: str, fix: str) -> None:
        problems.append(SkillProblem(shown, line, rule, message, fix, folder.name))

    spelled = skill_file(folder) or SKILL_FILE
    if spelled != SKILL_FILE:
        bad(0, "S1", f"the file is named {spelled}.", f"Rename it {SKILL_FILE}.")
    raw = b""
    text = ""
    unreadable = True
    try:
        raw = (folder / spelled).read_bytes()
        text = raw.decode("utf-8-sig")
        unreadable = False
    except UnicodeDecodeError as exc:
        line = raw[: exc.start].count(b"\n") + 1
        bad(line, "S1", "the file is not UTF-8.", "Save it as UTF-8.")
    except OSError as exc:
        bad(0, "S1", f"the file cannot be read ({exc.strerror or exc}).", "Check its permissions.")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    digest = hashlib.sha256(raw if unreadable else text.encode("utf-8")).hexdigest()[:12]

    meta: Dict[str, Any] = {}
    lines: Dict[str, int] = {}
    body_from = 0
    rows = text.split("\n")
    if not unreadable:
        meta, lines, body_from = _frontmatter(rows, bad)

    name = _text(meta, lines, "name", bad) if meta else None
    if name is not None:
        if not _NAME.fullmatch(name):
            bad(
                lines["name"],
                "S1",
                f"name {name!r} cannot be a tool's name.",
                "Use letters, digits, _ and -, at most 64.",
            )
        elif name != folder.name:
            bad(
                lines["name"],
                "S1",
                f"name {name!r} is not the folder's name, {folder.name!r}.",
                "Rename one of them.",
            )
    description = _text(meta, lines, "description", bad) if meta else None
    if description is not None and "\n" in description:
        bad(
            lines["description"],
            "S2",
            "description is over one line: the model reads it on every turn.",
            "Keep one line and move the rest to the body.",
        )
        description = " ".join(description.split())
    tools = _tools(meta, lines, bad)
    inputs = _inputs(meta, lines, bad)

    kind, steps, body = _steps(rows, body_from, bad)
    if kind == "guide" and inputs:
        bad(
            lines["inputs"],
            "S1",
            "inputs: is for a skill with steps, and this one has none.",
            "Add a ## Steps section whose lines name a `target`, or remove inputs:.",
        )
    files, skipped = _folder_files(folder)
    skill = Skill(
        name=name if name and _NAME.fullmatch(name) else folder.name,
        description=description or "",
        kind=kind,
        body=body,
        file=shown,
        hash=digest,
        tools=tools,
        inputs=inputs,
        steps=tuple(steps),
        files=files,
        skipped=skipped,
        lines=lines,
    )
    return skill, problems


# ── the frontmatter ────────────────────────────────────────────────────


def _frontmatter(rows: List[str], bad: Any) -> Tuple[Dict[str, Any], Dict[str, int], int]:
    """``(keys, the line of each, the index of the body's first row)``."""
    form = "Start the file with ---, then name: and description:, then ---."
    if rows[0].rstrip() != "---":
        bad(1, "S1", "the file has no frontmatter.", form)
        return {}, {}, 0
    end = next((i for i in range(1, len(rows)) if rows[i].rstrip() == "---"), None)
    if end is None:
        bad(1, "S1", "the frontmatter is not closed.", form)
        return {}, {}, len(rows)
    source = "\n".join(_quoted_types(rows[1:end]))
    try:
        meta = yaml.safe_load(source)
        node = yaml.compose(source, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, ValueError) as exc:
        mark = getattr(exc, "problem_mark", None)
        why = getattr(exc, "problem", None) or str(exc)
        bad(
            mark.line + 2 if mark else 1,
            "S1",
            f"the frontmatter is not YAML ({why}).",
            "Put quotes around a value that has a colon in it.",
        )
        return {}, {}, end + 1
    if not isinstance(meta, dict) or not meta:
        bad(1, "S1", "the frontmatter has no name: and description:.", form)
        return {}, {}, end + 1
    lines = {str(k.value): k.start_mark.line + 2 for k, _ in node.value}
    return {str(k): v for k, v in meta.items()}, lines, end + 1


def _quoted_types(rows: List[str]) -> List[str]:
    """The frontmatter with the optional types under ``inputs:`` in quotes."""
    out, inside = [], False
    for row in rows:
        if row[:1] not in ("", " ", "\t", "#", "}"):
            inside = row.startswith("inputs:")
        out.append(_OPTIONAL.sub(r'\1"\2"', row) if inside else row)
    return out


def _text(meta: Dict[str, Any], lines: Dict[str, int], key: str, bad: Any) -> Optional[str]:
    value = meta.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        bad(lines.get(key, 1), "S1", f"the frontmatter has no {key}.", f"Add {key}: to it.")
        return None
    if not isinstance(value, str):
        bad(lines[key], "S1", f"{key} is not text ({value!r}).", "Put quotes around it.")
        return None
    return value.strip()


def _tools(meta: Dict[str, Any], lines: Dict[str, int], bad: Any) -> Optional[Tuple[str, ...]]:
    value = meta.get("tools")
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
        bad(lines["tools"], "S1", "tools: is not a list of names.", "Write tools: [a, b].")
        return None
    return tuple(value)


def _inputs(meta: Dict[str, Any], lines: Dict[str, int], bad: Any) -> Dict[str, str]:
    value = meta.get("inputs")
    if value is None:
        return {}
    line = lines["inputs"]
    if not isinstance(value, dict):
        bad(line, "S1", "inputs: is not a map.", "Write inputs: {order_id: str, reason: str?}.")
        return {}
    out: Dict[str, str] = {}
    for key, kind in value.items():
        if not (isinstance(key, str) and key.isidentifier() and not key.startswith("_")) or (
            key.startswith("model_") and hasattr(BaseModel, key)
        ):
            bad(line, "S1", f"input {key!r} cannot be an argument's name.", "Rename it.")
        elif not isinstance(kind, str) or kind.removesuffix("?") not in INPUT_TYPES:
            bad(
                line,
                "S1",
                f"input {key!r} has an unknown type, {kind!r}.",
                f"Use one of {', '.join(INPUT_TYPES)}; add ? to make it optional.",
            )
        else:
            out[key] = kind
    return out


# ── the steps ──────────────────────────────────────────────────────────


def _steps(rows: List[str], start: int, bad: Any) -> Tuple[str, List[Step], str]:
    """``(kind, steps, body)``. A ``## Steps`` whose items name no target is
    prose for the model: the skill is a guide and keeps it."""
    whole = "\n".join(rows[start:]).strip()
    sections = _sections(rows, start)
    found = [(a, b, _items(rows, a + 1, b)) for a, b in sections]
    found = [f for f in found if any(target for _, _, target in f[2][0])]
    if not found:
        return "guide", [], whole
    if len(found) > 1:
        bad(
            found[1][0] + 1,
            "S3",
            "the file has two ## Steps sections with targets.",
            "Keep one: a skill's steps run as one list.",
        )
    first, last, (items, stray) = found[0]
    for index in stray:
        bad(
            index + 1,
            "S3",
            f"this line of ## Steps is not a step: {rows[index].strip()!r}.",
            f"{_STEP_FORM} Move other text above ## Steps.",
        )
    steps: List[Step] = []
    for n, (index, text, _) in enumerate(items, 1):
        match = _STEP.match(text)
        alias = match.group(3) if match else None
        if match is None or (alias is not None and not alias.isidentifier()):
            bad(index + 1, "S3", f"this step cannot be read: {text!r}.", _STEP_FORM)
            continue
        if int(match.group(1)) != n:
            bad(
                index + 1,
                "S3",
                f"this is step {n}, and it is numbered {match.group(1)}.",
                "Number the steps 1, 2, 3 in the order they run.",
            )
        steps.append(Step(n, match.group(2).strip(), match.group(4).strip(), index + 1, alias))
    body = "\n".join(rows[start:first] + rows[last:]).strip()
    return "procedure", steps, body


def _sections(rows: List[str], start: int) -> List[Tuple[int, int]]:
    """Each ``## Steps`` section as ``(heading row, end row)``, headings in
    code blocks left out."""
    heads: List[Tuple[int, int, str]] = []
    fence = ""
    for i in range(start, len(rows)):
        mark = _FENCE.match(rows[i])
        if fence:
            if mark and mark.group(1).startswith(fence):
                fence = ""
            continue
        if mark:
            fence = mark.group(1)
            continue
        head = _HEADING.match(rows[i])
        if head and len(head.group(1)) <= 2:
            heads.append((i, len(head.group(1)), head.group(2)))
    ends = [h[0] for h in heads[1:]] + [len(rows)]
    return [
        (i, end)
        for (i, level, title), end in zip(heads, ends)
        if level == 2 and title.casefold() == "steps"
    ]


def _items(rows: List[str], start: int, end: int) -> Tuple[List[Tuple[int, str, bool]], List[int]]:
    """A section's list items as ``(row, text, names a target)``, an
    indented line after one joined to it, and the rows that are neither."""
    items: List[Tuple[int, str, bool]] = []
    stray: List[int] = []
    base: Optional[int] = None
    for i in range(start, end):
        row = rows[i]
        if not row.strip():
            continue
        match = _ITEM.match(row)
        if match:
            indent, target = len(match.group(1)), match.group(2).startswith("`")
            base = indent if base is None else base
            if indent <= base or target:
                items.append((i, row.strip(), target))
                continue
        if items and row[0].isspace():
            at, text, target = items[-1]
            items[-1] = (at, f"{text} {row.strip()}", target)
        else:
            stray.append(i)
    return items, stray


# ── the other files ────────────────────────────────────────────────────


def _folder_files(folder: Path) -> Tuple[Dict[str, str], Dict[str, str]]:
    """The folder's text files and the ones left out, by relative path. Read
    here, once: a run reads no disk, and nothing outside the folder is ever
    held, wherever a link points."""
    files: Dict[str, str] = {}
    skipped: Dict[str, str] = {}
    root = folder.resolve()
    for base, dirs, names in os.walk(folder):
        here = Path(base)
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".") and d != "__pycache__" and _inside(here / d, root)
        )
        for name in sorted(names):
            path = here / name
            rel = path.relative_to(folder).as_posix()
            if name.startswith(".") or rel.casefold() == SKILL_FILE.casefold():
                continue
            if not _inside(path, root):
                skipped[rel] = "it is a link that leaves the skill's folder"
                continue
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    skipped[rel] = f"it is over {MAX_FILE_BYTES:,} bytes"
                    continue
                text = path.read_bytes().decode("utf-8-sig")
            except UnicodeDecodeError:
                skipped[rel] = "it is not a text file"
            except OSError as exc:
                skipped[rel] = f"it cannot be read ({exc.strerror or exc})"
            else:
                files[rel] = text.replace("\r\n", "\n")
    return files, skipped


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root)
    except (OSError, RuntimeError):  # a loop of links
        return False
