"""An agent's skills, checked against the agent and made into its tools.

The rules that need the agent (``operonx skills lint``, and every
``Agent(skills=...)``):

====  =====================================================================
S3    a step's target names nothing the agent has, or names another skill
S4    a target, or a name in ``tools:``, is a tool the agent does not own;
      a target is not in ``tools:``; a name is both a tool and an op
S5    a step needs a value no input and no earlier step gives
S6    a skill's name is taken: by another skill, a tool, or ``load_skill``
====  =====================================================================

S5 is decided from what the code says each target returns. When one does not
say, the values after it cannot be known before a run: that is a note, not a
problem, and the run itself checks.
"""

from __future__ import annotations

import dataclasses
import inspect
import re
import typing
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from operonx.core.ops.base import SCALAR_OUTPUT
from operonx.core.ops.transform.func_op import static_output_keys
from pydantic import BaseModel, ConfigDict, create_model

from operonx_agents.errors import ModelRetry
from operonx_agents.skills.parse import INPUT_TYPES, Skill, SkillProblem, Step
from operonx_agents.skills.procedure import BoundStep, Procedure, trace_attrs
from operonx_agents.skills.skills import Skills, collected, report
from operonx_agents.tools.tool import Tool, ToolSpec, model_schema, tool
from operonx_agents.tools.toolset import Toolset

__all__ = ["Bound", "BoundSkill", "bind"]

LOAD_SKILL = "load_skill"

INDEX = (
    "# Skills\n"
    "Each line is a skill: a name, and when to use it. Before a task one of them covers, call "
    "load_skill with its name and follow what it says.\n"
)


@dataclass(frozen=True)
class BoundSkill:
    """A skill of one agent. ``kinds``: what each step runs (a tool's kind,
    ``None`` when nothing has that name)."""

    skill: Skill
    kinds: Tuple[Optional[str], ...]
    problems: Tuple[SkillProblem, ...]
    notes: Tuple[str, ...]


@dataclass(frozen=True)
class Bound:
    """An agent's skills: the tools they add, the system prompt's last
    lines, and each skill, broken ones included."""

    tools: Tuple[Tool, ...]
    index: str
    skills: Tuple[BoundSkill, ...]
    collected: bool

    def describe(self) -> List[Dict[str, Any]]:
        out = []
        for bound in self.skills:
            skill = bound.skill
            entry: Dict[str, Any] = {
                "name": skill.name,
                "kind": skill.kind,
                "description": skill.description,
                "file": skill.file,
                "hash": skill.hash,
                "inputs": dict(skill.inputs),
                "steps": [
                    {"label": step.label, "target": step.target, "kind": kind}
                    for step, kind in zip(skill.steps, bound.kinds)
                ],
            }
            if self.collected:
                entry["problems"] = [p.to_json() for p in bound.problems]
            out.append(entry)
        return out


def bind(agent: str, skills: Skills, owned: Toolset) -> Bound:
    """``skills`` as ``agent``'s, whose own tools are ``owned``. Raises
    :class:`~operonx_agents.SkillError` with every problem found, or records
    them inside :func:`~operonx_agents.skills.collecting`."""
    into = collected()
    bound: List[BoundSkill] = []
    tools: List[Tool] = []
    guides: List[Skill] = []
    taken: Dict[str, str] = {}
    for skill, found in zip(skills.skills, skills.problems):
        check = _Check(agent, skill, skills, owned, deep=into is not None)
        check.problems.extend(found)
        check.unread = bool(found)
        check.name(taken)
        taken.setdefault(skill.name, skill.file)
        steps = check.steps()
        kinds = tuple(s.tool.kind if s is not None else None for s in steps)
        bound.append(BoundSkill(skill, kinds, tuple(check.problems), tuple(check.notes)))
        if check.problems:
            continue
        if skill.kind == "guide":
            guides.append(skill)
        else:
            tools.append(_procedure_tool(skill, tuple(s for s in steps if s is not None)))
    report([p for b in bound for p in b.problems])
    index = ""
    if guides:
        tools.insert(0, _load_tool(guides))
        index = INDEX + "\n".join(f"- {s.name}: {s.description}" for s in guides)
    out = Bound(tuple(tools), index, tuple(bound), into is not None)
    if into is not None:
        into.agents.append((agent, out))
    return out


# ── the rules ──────────────────────────────────────────────────────────


class _Check:
    """One skill against one agent."""

    def __init__(
        self, agent: str, skill: Skill, skills: Skills, owned: Toolset, deep: bool
    ) -> None:
        self.agent, self.skill, self.owned, self.ops = agent, skill, owned, skills.ops
        self.names = {*skills.names, *(s.name for s in skills.skills)}
        self.deep = deep
        self.unread = False
        self.problems: List[SkillProblem] = []
        self.notes: List[str] = []

    def bad(self, line: int, rule: str, message: str, fix: str) -> None:
        skill = self.skill
        self.problems.append(SkillProblem(skill.file, line, rule, message, fix, skill.name))

    def name(self, taken: Dict[str, str]) -> None:
        name, line = self.skill.name, self.skill.lines.get("name", 1)
        fix = "Rename the skill (its folder and its name:)."
        if name in taken:
            self.bad(line, "S6", f"{taken[name]} is also named {name!r}.", fix)
        if name == LOAD_SKILL:
            self.bad(line, "S6", f"{name!r} is the tool that reads the guides.", fix)
        elif self.skill.kind == "guide" and LOAD_SKILL in self.owned:
            self.bad(
                line,
                "S6",
                f"agent {self.agent!r} has a tool named {LOAD_SKILL!r}, the one that reads guides.",
                "Rename that tool.",
            )
        elif name in self.owned or name in self.ops:
            where = f"a tool of agent {self.agent!r}" if name in self.owned else "in ops="
            self.bad(line, "S6", f"{name!r} is also {where}: the name must say which.", fix)

    def steps(self) -> List[Optional[BoundStep]]:
        """The steps with what they run; ``None`` for one that names
        nothing. S3, S4 and, when all are there, S5."""
        skill = self.skill
        said = set()
        out: List[Optional[BoundStep]] = []
        for step in skill.steps:
            found = self.target(step)
            said.add(step.target)
            out.append(BoundStep(step, found, _params(found)) if found is not None else None)
        for name in skill.tools or ():
            if name not in said and name not in self.owned and name not in self.ops:
                self.bad(
                    skill.lines.get("tools", 1),
                    "S4",
                    f"tools: names {name!r}, which agent {self.agent!r} does not own.",
                    "Add it to the agent's tools=[...], or take it off the list.",
                )
        # Read on a sound file only: a line that could not be read may be
        # the one that gives the value.
        if skill.kind == "procedure" and None not in out and not self.unread:
            self.wiring([s for s in out if s is not None])
        return out

    def target(self, step: Step) -> Optional[Tool]:
        name, listed = step.target, self.skill.tools
        own, op = self.owned.get(name), self.ops.get(name)
        if own is not None and op is not None:
            self.bad(
                step.line,
                "S4",
                f"step {step.n}: {name!r} is both a tool of agent {self.agent!r} and in ops=.",
                "Rename one: tool(..., name=...).",
            )
            return None
        if own is not None:
            if listed is not None and name not in listed:
                self.bad(
                    step.line,
                    "S4",
                    f"step {step.n}: {name!r} is not in tools:, what the skill may call.",
                    f"Add {name} to tools:.",
                )
            return own
        if op is not None:
            return op
        if name in self.names or name == LOAD_SKILL:
            self.bad(
                step.line,
                "S3",
                f"step {step.n}: {name!r} is a skill, and a step cannot run a skill.",
                "Name the tools it runs instead.",
            )
        elif name in (listed or ()):
            self.bad(
                step.line,
                "S4",
                f"step {step.n}: agent {self.agent!r} does not own the tool {name!r}.",
                "Add it to the agent's tools=[...].",
            )
        else:
            have = ", ".join([*self.owned.names, *self.ops.names]) or "none"
            self.bad(
                step.line,
                "S3",
                f"step {step.n}: {name!r} names nothing agent {self.agent!r} has "
                f"(its tools and ops=: {have}).",
                "Fix the name, or add it to the agent's tools=[...] or to Skills(ops=[...]).",
            )
        return None

    def wiring(self, steps: List[BoundStep]) -> None:
        known = set(self.skill.inputs)
        vague: List[str] = []
        for bound in steps:
            step = bound.step
            for param, required in bound.params.items():
                if not required or param in known:
                    continue
                if vague:
                    self.notes.append(
                        f"{self.skill.file}:{step.line}: step {step.n} (`{step.target}`) needs "
                        f"{param!r}. Only a run can tell whether it is there: the code of "
                        f"{', '.join(vague)} does not say what it returns."
                    )
                    continue
                self.bad(
                    step.line,
                    "S5",
                    f"step {step.n}: `{step.target}` needs {param!r}, and no input or earlier "
                    f"step gives it (there is: {', '.join(sorted(known)) or 'nothing'}).",
                    f"Add {param} to inputs:, or a step before it that returns {param!r}.",
                )
            gives = _outputs(bound.tool, self.deep)
            if gives is None:
                vague.append(f"`{step.target}`")
            known |= {*(gives or ()), bound.result_name}


def _params(target: Tool) -> Dict[str, bool]:
    return {name: f.is_required() for name, f in target.args_model.model_fields.items()}


#: Return types that give a later step no name but the step's own.
_BARE = (str, bytes, int, float, bool, list, tuple, set, frozenset, type(None))


def _outputs(target: Tool, deep: bool) -> Optional[FrozenSet[str]]:
    """The names ``target``'s result gives, if its code says; else ``None``.
    ``deep`` builds a graph to read its outputs: for lint, not for a start."""
    if target.kind == "agent":
        return frozenset()  # an answer, as text
    if target.kind == "graph":
        return _graph_outputs(target.target) if deep else None
    if target.kind == "op":
        fn = target.target.__wrapped__
        keys = static_output_keys(fn)
        # `return n <= CAP`: one output, which operonx names itself
        return frozenset({SCALAR_OUTPUT}) if keys is None and _returns(fn) in _BARE else keys
    if target.kind != "function":
        return None
    origin = _returns(target.function)
    if inspect.isclass(origin):
        if issubclass(origin, BaseModel):
            return frozenset(origin.model_fields)
        if dataclasses.is_dataclass(origin):
            return frozenset(f.name for f in dataclasses.fields(origin))
        if typing.is_typeddict(origin):
            return frozenset(typing.get_type_hints(origin))
        if origin in _BARE:
            return frozenset()
    return static_output_keys(target.function)


def _returns(fn: Any) -> Any:
    """The type ``fn`` says it returns, without its parameters."""
    try:
        returns = typing.get_type_hints(fn).get("return")
    except Exception:  # noqa: BLE001 - an annotation that does not resolve says nothing
        return None
    return typing.get_origin(returns) or returns


def _graph_outputs(target: Any) -> Optional[FrozenSet[str]]:
    try:
        params = list(inspect.signature(target.__wrapped__).parameters)
        graph = target(**{p: None for p in params})
        graph.build()
        return frozenset(graph.outputs) or None
    except Exception:  # noqa: BLE001 - a graph that cannot be built here says nothing
        return None


# ── the tools ──────────────────────────────────────────────────────────


def _procedure_tool(skill: Skill, steps: Tuple[BoundStep, ...]) -> Tool:
    fields: Dict[str, Any] = {}
    for name, kind in skill.inputs.items():
        type_ = INPUT_TYPES[kind.removesuffix("?")]
        fields[name] = (Optional[type_], None) if kind.endswith("?") else (type_, ...)
    args_model = create_model(f"{skill.name}_args", __config__=ConfigDict(extra="forbid"), **fields)
    procedure = Procedure(skill, steps)
    specs = [s.tool.spec for s in steps]
    spec = ToolSpec(
        name=skill.name,
        description="\n\n".join(t for t in (skill.description, skill.body) if t),
        params_schema=model_schema(args_model),
        idempotent=procedure.idempotent,
        sequential=any(s.sequential for s in specs),
        # Every step's own answer is cut already.
        max_result_chars=0,
        readonly=all(s.readonly for s in specs),
        # A step that is asks for itself, with its real arguments.
        destructive=False,
    )
    return Tool(
        spec=spec,
        function=procedure.run,
        takes_context=True,
        args_model=args_model,
        kind="skill",
        target=procedure,
    )


class _Guides:
    """What ``load_skill`` reads (its ``Tool.target``)."""

    def __init__(self, guides: List[Skill]) -> None:
        self.guides = {s.name: s for s in guides}

    def trace_attrs(self, args: Dict[str, Any]) -> Dict[str, Any]:
        name = args.get("name")
        skill = self.guides.get(name) if isinstance(name, str) else None
        return trace_attrs(skill) if skill is not None else {}

    def load_skill(self, name: str, file: Optional[str] = None) -> str:
        """Read a skill: how to do one kind of task.

        Args:
            name: The skill's name, from the list of skills.
            file: Another file of the skill, when its text names one. Leave it
                out to read the skill itself.
        """
        skill = self.guides.get(name)
        if skill is None:
            raise ModelRetry(f"No skill named {name!r}. The skills: {', '.join(self.guides)}.")
        if file is None:
            return skill.body
        path = file.strip().replace("\\", "/")
        if path.startswith("/") or re.match(r"[A-Za-z]:", path) or ".." in path.split("/"):
            raise ModelRetry(
                f"{file!r} is outside the skill's folder. Give a path inside it, like 'policy.md'."
            )
        rel = PurePosixPath(path).as_posix()
        if rel in skill.files:
            return skill.files[rel]
        if rel == PurePosixPath(skill.file).name:
            return skill.body
        if rel in skill.skipped:
            raise ModelRetry(f"{file!r} of {name!r} cannot be read: {skill.skipped[rel]}.")
        have = ", ".join(skill.files) or "none"
        raise ModelRetry(f"The skill {name!r} has no file {file!r}. Its files: {have}.")


def _load_tool(guides: List[Skill]) -> Tool:
    target = _Guides(guides)
    made = tool(target.load_skill, readonly=True)
    return dataclasses.replace(made, kind="skill", target=target)
