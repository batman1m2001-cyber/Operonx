"""A procedure skill running: its steps in order, as one tool call.

Each step is a call through dispatch, by the same rules as a call the model
makes: the policy, the hooks, the approval gate, the tool's ``verify``, the
redaction, a trace step of its own under the skill's. The first step that does
not succeed ends the procedure, and the model reads which one and why.

**Waiting for a human.** A step that needs approval parks the run like any
call. What the finished steps returned is kept in the run's store under the
call's own key (:func:`~operonx_agents.run.interruption.skill_run_id`), so a
resume, in this process or another, goes on from the step that waited. The
same record says when a step that is not ``idempotent`` is about to run: after
a crash its outcome is unknown, and it is never run again.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from operonx.core import LOGGER
from pydantic import BaseModel, SecretBytes, SecretStr
from pydantic_core import to_jsonable_python

from operonx_agents.errors import Interrupted, ModelRetry, Tripwire, _StepRaised
from operonx_agents.run.context import RunContext
from operonx_agents.run.interruption import skill_run_id
from operonx_agents.run.state import RunState
from operonx_agents.skills.parse import Skill, Step
from operonx_agents.tools.tool import NAMED_OUTPUTS, Tool
from operonx_agents.tools.toolset import Toolset

__all__ = ["BoundStep", "Procedure", "trace_attrs"]

STOPPED = (
    "Stopped: step {n} of {total} of {skill!r} (`{target}`: {label}) did not succeed. {reason}\n\n"
    "{ran} {rest}Do not report {skill!r} as done; calling it again starts from step 1."
)
UNKNOWN = (
    "It was running when the run stopped, and its outcome is unknown. Check whether it took "
    "effect before calling anything again."
)
CHANGED = (
    "Stopped: {skill!r} cannot go on: {why} since this call started. {ran} "
    "Do not report {skill!r} as done; check what took effect before calling it again."
)


def trace_attrs(skill: Skill) -> Dict[str, Any]:
    return {
        "operonx.skill.name": skill.name,
        "operonx.skill.kind": skill.kind,
        "operonx.skill.hash": skill.hash,
    }


@dataclass(frozen=True)
class BoundStep:
    """A step and what it runs. ``params``: ``{name: is it required}``."""

    step: Step
    tool: Tool
    params: Dict[str, bool]

    @property
    def result_name(self) -> str:
        return self.step.name or self.step.target


class Procedure:
    """What a procedure skill's tool runs (its ``Tool.target``)."""

    def __init__(self, skill: Skill, steps: Tuple[BoundStep, ...]) -> None:
        self.skill = skill
        self.steps = steps
        self.toolset = Toolset({s.tool.name: s.tool for s in steps}.values())
        self.idempotent = all(s.tool.spec.idempotent for s in steps)

    def trace_attrs(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return trace_attrs(self.skill)

    async def run(self, ctx: RunContext, /, **args: Any) -> str:
        """Run the steps; the answer is the last one's, as the model would
        have read it."""
        if ctx.run_steps is None:
            raise RuntimeError(
                f"skill {self.skill.name!r} runs as a call of its agent (Runner, dispatch): "
                "called directly, its steps would skip the policy and the approvals."
            )
        progress = await _Progress.open(self, ctx, args)
        # An optional input the model left out is not there: a step's own
        # default stands.
        given = {k: v for k, v in args.items() if v is not None}
        scope = dict(given)
        for values in progress.done:
            scope.update(values)
        answer = ""
        for bound in self.steps[len(progress.done) :]:
            n = bound.step.n
            if progress.inflight == n:
                await self._stop(progress, n, UNKNOWN)
            call_args: Dict[str, Any] = {}
            for name, required in bound.params.items():
                if name in scope:
                    call_args[name] = scope[name]
                elif required and name in args:
                    call_args[name] = None
                elif required:
                    have = ", ".join(scope) or "nothing"
                    await self._stop(
                        progress,
                        n,
                        f"It needs {name!r}, and no input or earlier step gave it. "
                        f"Available: {have}.",
                    )
            try:
                await progress.starting(bound)
            except Exception as exc:  # noqa: BLE001 - a store that fails, not the step
                why = f"It did not run: the progress so far could not be saved ({exc})."
                await self._stop(progress, n, why)
            outcome, result, outputs = await self._call(ctx, bound, call_args, progress)
            if not isinstance(outcome, dict):
                await progress.waiting()
                raise Interrupted(outcome.interruptions)
            if outcome["status"] != "success":
                await self._stop(progress, n, str(outcome["content"]))
            answer = outcome["content"]
            if n == len(self.steps):
                break
            values = _values(bound, result, outputs)
            try:
                values = {k: _plain(v) for k, v in values.items()}
            except Exception as exc:  # noqa: BLE001 - whatever a result cannot do
                if progress.key is not None:
                    why = (
                        f"It ran, but its result (a {type(result).__name__}) cannot be saved as "
                        f"JSON ({exc}), so a later step could not wait for a human. "
                        "Return plain data from it."
                    )
                    await self._stop(progress, n, why)
            scope.update(values)
            progress.done.append(values)
        await progress.end()
        return answer

    async def _call(
        self, ctx: RunContext, bound: BoundStep, args: Dict[str, Any], progress: "_Progress"
    ) -> Tuple[Any, Any, Optional[Dict[str, Any]]]:
        """One step through dispatch: its message (or ``Paused``), its raw
        result, and an op's or a graph's outputs by name."""
        step = bound.step
        results: List[Any] = []
        named: List[Dict[str, Any]] = []
        token = NAMED_OUTPUTS.set(named)
        try:
            (outcome,) = await ctx.run_steps(
                [{"id": f"{ctx.tool_call_id}.{step.n}", "name": step.target, "args": args}],
                self.toolset,
                on_result=lambda _id, result: results.append(result),
                attrs={"operonx.skill.step": step.n, "operonx.skill.label": step.label},
            )
        except _StepRaised as raised:
            if isinstance(raised.error, Tripwire):  # the run is over, for good
                await progress.end()
            raise
        finally:
            NAMED_OUTPUTS.reset(token)
        by_name = named[0] if named and bound.tool.kind in ("op", "graph") else None
        return outcome, results[0] if results else None, by_name

    async def _stop(self, progress: "_Progress", n: int, reason: str) -> None:
        """End the procedure at step ``n``: the model reads ``reason``."""
        await progress.end()
        step, total = self.steps[n - 1].step, len(self.steps)
        rest = [f"`{s.step.target}`" for s in self.steps[n:]]
        raise ModelRetry(
            STOPPED.format(
                n=n,
                total=total,
                skill=self.skill.name,
                target=step.target,
                label=step.label,
                reason=reason,
                ran=self.ran(n - 1),
                rest=f"Not run: {', '.join(rest)}. " if rest else "",
            )
        )

    def ran(self, count: int) -> str:
        names = [f"{s.step.n} `{s.step.target}`" for s in self.steps[:count]]
        return (
            f"Steps that ran before it: {', '.join(names)}." if names else "No step ran before it."
        )


class _Progress:
    """The finished steps of one call, in the run's store. With no store
    (``key`` is ``None``) nothing can wait, and nothing is written."""

    def __init__(self, procedure: Procedure, ctx: RunContext, args: Dict[str, Any]) -> None:
        self.store = ctx.store
        self.owner = f"{ctx.agent or ''}.{procedure.skill.name}"
        self.key: Optional[str] = None
        if ctx.store is not None and ctx.run_id is not None and ctx.tool_call_id is not None:
            self.key = skill_run_id(
                ctx.run_id, ctx.agent or "", procedure.skill.name, ctx.turn, ctx.tool_call_id
            )
        self.args = _plain(args)
        self.plan = [[s.step.target, s.step.name] for s in procedure.steps]
        self.done: List[Dict[str, Any]] = []
        self.inflight: Optional[int] = None
        self.saved = False

    @classmethod
    async def open(cls, procedure: Procedure, ctx: RunContext, args: Dict[str, Any]) -> "_Progress":
        self = cls(procedure, ctx, args)
        state = await self.store.load(self.key) if self.key is not None else None
        if state is None:
            return self
        self.saved = True
        data = json.loads(state.output)
        why = None
        if data["steps"] != self.plan:
            why = "its steps changed"
        elif data["args"] != self.args:
            why = "its arguments changed"
        if why is None:
            self.done, self.inflight = data["done"], data["inflight"]
        elif not procedure.idempotent:
            await self.end()
            ran = [f"`{target}`" for target, _ in data["steps"][: len(data["done"])]]
            if data["inflight"] is not None:
                ran.append(f"`{data['steps'][data['inflight'] - 1][0]}` (outcome unknown)")
            raise ModelRetry(
                CHANGED.format(
                    skill=procedure.skill.name,
                    why=why,
                    ran=f"Steps that ran: {', '.join(ran)}." if ran else "No step ran.",
                )
            )
        return self  # all its steps may run twice: start again

    async def starting(self, bound: BoundStep) -> None:
        """Before a step: what is done, and that this one may take effect."""
        self.inflight = None if bound.tool.spec.idempotent else bound.step.n
        if self.done or self.inflight is not None:
            await self._save()

    async def waiting(self) -> None:
        """The step waits for a human: it did not take effect."""
        if self.inflight is not None:
            self.inflight = None
            await self._save()

    async def end(self) -> None:
        """The procedure is over. Its answer stands even if the store fails
        here: what is left behind is a record nobody reads."""
        if not self.saved:
            return
        try:
            await self.store.delete(self.key)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("skill %s: its progress was not removed (%s)", self.owner, exc)

    async def _save(self) -> None:
        if self.key is None:
            return
        data = {
            "steps": self.plan,
            "args": self.args,
            "done": self.done,
            "inflight": self.inflight,
        }
        # As text: the store's own JSON has no NaN.
        state = RunState(run_id=self.key, agent=self.owner, output=json.dumps(data))
        self.saved = True
        await self.store.save(state)


# ── results ────────────────────────────────────────────────────────────


def _values(bound: BoundStep, result: Any, outputs: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """What a step's result gives the later ones: its keys, and the whole
    result. An ``as`` name is the whole result even when a key has that name;
    the target's own name gives way to such a key."""
    values = dict(outputs) if outputs is not None else _keys(result)
    if bound.step.name is not None:
        values[bound.step.name] = result
    else:
        values.setdefault(bound.step.target, result)
    return values


def _keys(result: Any) -> Dict[str, Any]:
    if isinstance(result, Mapping):
        return {k: v for k, v in result.items() if isinstance(k, str)}
    if isinstance(result, BaseModel):
        fields = {name: getattr(result, name) for name in type(result).model_fields}
        return {**fields, **(result.model_extra or {})}
    if dataclasses.is_dataclass(result) and not isinstance(result, type):
        return {f.name: getattr(result, f.name) for f in dataclasses.fields(result)}
    return {}


def _plain(value: Any) -> Any:
    """``value`` as JSON data, as a store gives it back; raises when it has
    no faithful form."""
    if isinstance(value, Iterator) or inspect.isasyncgen(value):
        raise ValueError("it can be read only once")
    out = json.loads(json.dumps(to_jsonable_python(value)))
    if _holds_secret(value):  # it would be written as asterisks
        raise ValueError("it holds a SecretStr")
    return out


def _holds_secret(value: Any) -> bool:
    if isinstance(value, (SecretStr, SecretBytes)):
        return True
    if isinstance(value, Mapping):
        return any(map(_holds_secret, value.values()))
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(map(_holds_secret, value))
    return any(map(_holds_secret, _keys(value).values()))
