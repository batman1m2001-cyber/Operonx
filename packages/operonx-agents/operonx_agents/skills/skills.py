"""``Skills`` — the skills an agent has, read from a folder.

::

    skills/
      refund_order/
        SKILL.md
      late_delivery/
        SKILL.md
        policy.md          # load_skill("late_delivery", "policy.md")

    support = Agent(..., tools=[lookup_order, refund],
                    skills=Skills("skills", ops=[check_refund_rules]))

A ``SKILL.md`` is Claude Code's own format (a frontmatter with ``name`` and
``description``, then text) plus three things a **procedure** uses::

    ---
    name: refund_order
    description: Refund an order when the customer asks and the order qualifies.
    tools: [lookup_order, refund]
    inputs: {order_id: str, reason: str?}
    ---

    Refund only paid orders younger than 30 days.

    ## Steps
    1. `lookup_order` as order — fetch the order
    2. `check_refund_rules` — the order qualifies, or the reason it does not
    3. `refund` — pay the money back

A skill whose steps name targets is a procedure: one tool of the agent, whose
arguments are ``inputs``. Any other skill is a guide: a line at the end of the
system prompt, read in full with ``load_skill``.

A step's target is a tool the agent owns or an ``@op`` / ``@graph`` in
``ops=``. Its parameters are filled **by name** from the inputs and from what
the earlier steps returned, the latest winning: the keys of a dict, a pydantic
model or a dataclass, the outputs of an op or a graph, and the whole result
under the step's ``as`` name (or its target's name). Steps hand each other
plain JSON data, so a procedure that waited for a human goes on with exactly
what it had.

:func:`collecting` records what is wrong with the skills built inside it
instead of raising: what ``operonx skills lint`` does.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Iterator, List, Optional, Sequence, Tuple, Union

from operonx_agents.skills.parse import (
    SKILL_FILE,
    Skill,
    SkillError,
    SkillProblem,
    parse_skill,
    skill_file,
)
from operonx_agents.tools.tool import Tool, operonx_kind, tool
from operonx_agents.tools.toolset import Toolset

if TYPE_CHECKING:
    from operonx_agents.skills.bind import Bound

__all__ = ["Collected", "Skills", "collecting"]


@dataclass
class Collected:
    """What :func:`collecting` saw: every problem once, and the skills of
    each agent built meanwhile, as ``(agent name, its skills)``."""

    problems: List[SkillProblem] = field(default_factory=list)
    agents: List[Tuple[str, "Bound"]] = field(default_factory=list)

    def add(self, problems: Iterable[SkillProblem]) -> None:
        self.problems.extend(p for p in problems if p not in self.problems)


_COLLECTED: ContextVar[Optional[Collected]] = ContextVar("operonx_skills_collected", default=None)


@contextmanager
def collecting() -> Iterator[Collected]:
    """Record the problems of the skills built in this block instead of
    raising :class:`SkillError`. An agent built here has only its sound
    skills::

        with collecting() as found:
            import my_project.agents
        for problem in found.problems: ...
    """
    collected = Collected()
    token = _COLLECTED.set(collected)
    try:
        yield collected
    finally:
        _COLLECTED.reset(token)


def collected() -> Optional[Collected]:
    """The enclosing :func:`collecting` block's record, if there is one."""
    return _COLLECTED.get()


def report(problems: Sequence[SkillProblem]) -> None:
    """Record ``problems``, or raise them when nobody collects."""
    if not problems:
        return
    into = collected()
    if into is None:
        raise SkillError(problems)
    into.add(problems)


class Skills:
    """The skills in a folder, read once, here.

    Args:
        path: The folder holding one folder per skill. A relative path is
            from the current directory.
        only: The names to take, in this order. Default: all, by name.
        ops: ``@op`` / ``@graph`` functions the steps may run besides the
            agent's tools. Wrap one in ``tool(...)`` for the flags:
            ``ops=[tool(pay_back, idempotent=False)]``.

    What is wrong inside a ``SKILL.md`` is raised where an agent takes the
    skills; a folder that is not there, or a name in ``only`` that is not in
    it, here.
    """

    __slots__ = ("path", "only", "ops", "names", "skills", "problems")

    def __init__(
        self,
        path: Union[str, "os.PathLike[str]"],
        only: Optional[Sequence[str]] = None,
        ops: Sequence[Any] = (),
    ) -> None:
        if isinstance(only, str):
            raise TypeError(f"Skills(only={only!r}): only= is a list of names, [{only!r}].")
        self.path = Path(path)
        self.only = tuple(dict.fromkeys(only)) if only is not None else None
        self.ops = Toolset([_step_tool(o) for o in ops])
        folders, problems = skill_folders(self.path)
        #: Every skill of the folder, those ``only`` leaves out included.
        self.names: Tuple[str, ...] = tuple(folders)
        wanted = self.names if self.only is None else self.only
        missing = [n for n in wanted if n not in folders]
        if missing and not problems:
            problems.append(
                self._problem(
                    f"only= names {', '.join(map(repr, missing))}, not in {_absolute(self.path)}.",
                    f"The skills there are {', '.join(self.names)}.",
                )
            )
        report(problems)
        read = [parse_skill(folders[n], _shown(folders[n])) for n in wanted if n in folders]
        self.skills: Tuple[Skill, ...] = tuple(skill for skill, _ in read)
        self.problems: Tuple[Tuple[SkillProblem, ...], ...] = tuple(tuple(p) for _, p in read)

    def _problem(self, message: str, fix: str) -> SkillProblem:
        return SkillProblem(self.path.as_posix(), 0, "", message, fix)

    def __iter__(self) -> Iterator[Skill]:
        return iter(self.skills)

    def __len__(self) -> int:
        return len(self.skills)

    def __repr__(self) -> str:
        return f"Skills({self.path.as_posix()!r}, {[s.name for s in self.skills]})"


def skill_folders(path: Path) -> Tuple[dict, List[SkillProblem]]:
    """``{name: folder}`` of the skills right under ``path``, by name."""
    shown = path.as_posix()

    def bad(message: str, fix: str) -> Tuple[dict, List[SkillProblem]]:
        return {}, [SkillProblem(shown, 0, "", message, fix)]

    if not path.is_dir():
        return bad(
            f"there is no skills folder at {_absolute(path)}.",
            "A relative path is from the current directory: "
            'use Path(__file__).parent / "skills" for one beside the code.',
        )
    if skill_file(path) is not None:
        return bad(
            f"{_absolute(path)} is one skill, not a folder of skills.",
            "Pass the folder it is in, and only=[...] to take that one.",
        )
    found = {f.name: f for f in sorted(path.iterdir()) if f.is_dir() and skill_file(f) is not None}
    if not found:
        return bad(
            f"no folder under {_absolute(path)} has a {SKILL_FILE}.",
            f"A skill is a folder with a {SKILL_FILE} in it.",
        )
    return found, []


def _shown(folder: Path) -> str:
    return (folder / SKILL_FILE).as_posix()


def _absolute(path: Path) -> str:
    return str(Path(os.path.abspath(path)))


def _step_tool(target: Any) -> Tool:
    """An ``ops=`` entry as the tool its step calls."""
    if isinstance(target, Tool):
        if target.kind in ("op", "graph"):
            return target
    elif operonx_kind(target) is not None:
        fn = target.__wrapped__
        # The model is never shown a step's target, so it needs no docstring.
        return tool(target) if fn.__doc__ else tool(target, description=f"Run {fn.__name__}.")
    raise TypeError(
        f"Skills(ops=...) takes @op and @graph functions, got {target!r}. A plain tool goes in "
        "the agent's tools=[...]."
    )
