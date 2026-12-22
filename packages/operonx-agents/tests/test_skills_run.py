"""Skills in a run: the prompt, ``load_skill``, and a procedure's steps going
through dispatch like any call, across an approval and a restart too."""

from __future__ import annotations

import json
from typing import Any

import pytest
from operonx import END, START, ExecOp, graph
from operonx.telemetry.consumers.langfuse import build_tree
from pydantic import BaseModel, SecretStr

from operonx_agents import (
    Agent,
    AgentOp,
    Approve,
    Ask,
    Deny,
    Hooks,
    InMemoryStateStore,
    Model,
    Runner,
    RunState,
    Skills,
    SQLiteStateStore,
    ToolPolicy,
    Tripwire,
    dispatch,
    tool,
)
from operonx_agents.run.interruption import skill_run_id
from tests.agents import RAN, asks, says
from tests.fakes import ScriptedLLM
from tests.skills_agent import TOY, check_refund_rules, lookup_order, refund, support
from tests.test_skills import need, write

FREE = ToolPolicy(default="allow", destructive="allow")
CALL = ("refund_order", {"order_id": "A1"})


@pytest.fixture(autouse=True)
def _ran():
    RAN.clear()
    yield


def model(hub, *script: Any) -> ScriptedLLM:
    llm = ScriptedLLM(*script)
    hub(m=llm)
    return llm


def answers(res) -> dict:
    return {m["name"]: m for m in res.messages if m["role"] == "tool"}


async def one(agent: Agent, name: str, args: dict, **kw) -> dict:
    """One call through dispatch, as the model makes it."""
    call = {"id": "c1", "name": name, "args": args}
    (message,) = await dispatch([call], agent.tools, policy=agent.policy, **kw)
    return message


def steps_agent(root, steps, tools, inputs="{x: str}", ops=(), **kw) -> Agent:
    write(root, "s", steps, inputs=inputs)
    return Agent(name="a", model=Model("m"), tools=list(tools), skills=Skills(root, ops=ops), **kw)


class TestGuides:
    async def test_the_index_ends_the_prompt_and_stays_the_same(self, hub):
        llm = model(
            hub,
            asks(("load_skill", {"name": "late_delivery"})),
            asks(("load_skill", {"name": "late_delivery", "file": "policy.md"})),
            says("ok"),
        )
        res = await Runner.run(support(), "my parcel is late")
        assert res.output == "ok"
        prompts = [r["messages"][0]["content"] for r in llm.requests]
        assert len(prompts) == 3 and len(set(prompts)) == 1
        assert prompts[0].startswith("You resolve order problems.\n\n# Skills\n")
        assert prompts[0].endswith("- late_delivery: Answer a customer whose parcel is late.")
        assert "refund_order" not in prompts[0]
        contents = [m["content"] for m in res.messages if m["role"] == "tool"]
        assert contents[0].startswith("Look the order up") and "7 days late" in contents[1]

    async def test_a_path_escape_is_an_error_the_model_reads(self):
        args = {"name": "late_delivery", "file": "../refund_order/SKILL.md"}
        message = await one(support(), "load_skill", args)
        assert message["status"] == "error" and "outside the skill's folder" in message["content"]


class TestSteps:
    async def test_the_steps_run_in_order_wired_by_name(self):
        message = await one(support(policy=FREE), "refund_order", {"order_id": "A1"})
        assert (message["status"], message["content"]) == ("success", "refunded 900 on A1")
        assert RAN == ["lookup:A1", "check:A1", "refund:A1:900:not said"], (
            "an optional input left out leaves the step's own default"
        )
        RAN.clear()
        await one(support(policy=FREE), "refund_order", {"order_id": "A1", "reason": "late"})
        assert RAN[-1] == "refund:A1:900:late"

    async def test_the_latest_value_wins_and_a_name_holds_the_whole_result(self, tmp_path):
        seen = []

        @tool
        def bump(x: int) -> dict:
            """Adds one."""
            return {"x": x + 1}

        @tool
        def last(x: int, bump: dict, first: dict) -> str:
            """Sees all of it."""
            seen.append((x, bump, first))
            return "ok"

        steps = "1. `bump` as first — a\n2. `bump` — b\n3. `last` — c"
        a = steps_agent(tmp_path, steps, [bump, last], "{x: int}")
        assert (await one(a, "s", {"x": 1}))["content"] == "ok"
        assert seen == [(3, {"x": 3}, {"x": 2})]

    async def test_a_value_that_is_missing_at_run_time(self, tmp_path):
        @tool
        def maybe(x: str) -> dict:
            """Its keys are known only when it runs."""
            return dict(z=x)

        a = steps_agent(tmp_path, "1. `maybe` — a\n2. `need` — b", [maybe, need])
        message = await one(a, "s", {"x": "1"})
        assert message["status"] == "error"
        assert "step 2 of 2" in message["content"] and "`need`" in message["content"]
        assert "needs 'y'" in message["content"] and "Available: x, z, maybe" in message["content"]

    async def test_a_failed_step_stops_the_rest(self):
        message = await one(support(policy=FREE), "refund_order", {"order_id": "unpaid"})
        text = message["content"]
        assert message["status"] == "error" and RAN == ["lookup:unpaid", "check:unpaid"]
        assert "step 2 of 3" in text and "the order is not paid" in text
        assert "Steps that ran before it: 1 `lookup_order`." in text and "Not run: `refund`" in text
        RAN.clear()
        message = await one(support(policy=FREE), "refund_order", {"order_id": "none"})
        assert "no such order" in message["content"] and "No step ran" in message["content"]

    async def test_a_denied_step_stops_the_rest(self):
        policy = ToolPolicy(default="allow", rules={"check_refund_rules": "deny"})
        message = await one(support(policy=policy), "refund_order", {"order_id": "A1"})
        assert "policy forbids calling 'check_refund_rules'" in message["content"]
        assert message["status"] == "error" and RAN == ["lookup:A1"]

    async def test_a_step_that_must_ask_is_refused_when_nobody_can_answer(self, hub):
        model(hub, asks(CALL), says("no"))
        res = await Runner.run(support(), "refund A1")
        assert "no way to ask" in answers(res)["refund_order"]["content"]
        assert (res.status, RAN) == ("completed", ["lookup:A1", "check:A1"])

    async def test_a_steps_verify_counts(self, tmp_path):
        pay = tool(need.function, verify=lambda ctx, args, result: "not in the ledger")
        a = steps_agent(tmp_path, "1. `need` — a\n2. `need` — b", [pay], "{y: str}")
        message = await one(a, "s", {"y": "1"})
        assert "step 1 of 2" in message["content"] and "not in the ledger" in message["content"]


class Watch(Hooks):
    def __init__(self) -> None:
        self.before, self.after = [], []

    async def before_tool(self, ctx, call):
        self.before.append((call.name, call.id, ctx.tool_call_id))
        if call.name == "refund":
            return call.replace(args={**call.args, "amount": 1})

    async def after_tool(self, ctx, call, content):
        self.after.append(call.name)
        return content.replace("refunded", "paid") if call.name == "refund" else None


class Raises(Hooks):
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def before_tool(self, ctx, call):
        if call.name == "refund":
            raise self.error


class TestHooks:
    async def test_hooks_see_and_change_every_step(self, hub):
        watch = Watch()
        model(hub, asks(CALL), says("ok"))
        res = await Runner.run(support(policy=FREE, hooks=[watch]), "refund A1")
        names = ["refund_order", "lookup_order", "check_refund_rules", "refund"]
        assert [b[0] for b in watch.before] == names
        outer = watch.before[0][1]
        assert [b[1] for b in watch.before[1:]] == [f"{outer}.{n}" for n in (1, 2, 3)]
        assert all(b[1] == b[2] for b in watch.before)
        assert watch.after == names[1:] + names[:1]
        assert RAN[-1] == "refund:A1:1:not said"
        assert answers(res)["refund_order"]["content"] == "paid 1 on A1"

    async def test_a_tripwire_in_a_step_blocks_the_run(self, hub):
        store = InMemoryStateStore()
        model(hub, asks(CALL), says("never"))
        a = support(policy=FREE, hooks=[Raises(Tripwire("stop here"))])
        res = await Runner.run(a, "refund A1", store=store)
        assert (res.status, res.error) == ("blocked", "Tripwire: stop here")
        assert len(store) == 1, "only the run itself is left"

    async def test_a_broken_hook_fails_the_run_as_around_any_call(self, hub):
        model(hub, asks(CALL), says("never"))
        a = support(policy=FREE, hooks=[Raises(KeyError("oops"))])
        res = await Runner.run(a, "refund A1")
        assert (res.status, res.error) == ("failed", "KeyError: 'oops'")


def stores(tmp_path, kind):
    """``() -> store``: the same one, or the file opened again."""
    if kind == "memory":
        store = InMemoryStateStore()
        return lambda: store
    return lambda: SQLiteStateStore(tmp_path / "runs.db")


class TestApproval:
    @pytest.mark.parametrize("kind", ["memory", "sqlite"])
    async def test_a_step_parks_the_run_and_a_resume_goes_on_from_it(self, hub, tmp_path, kind):
        opened = stores(tmp_path, kind)
        model(hub, asks(CALL), says("Refunded."))
        res = await Runner.run(support(), "refund A1", store=opened())
        assert res.status == "interrupted" and RAN == ["lookup:A1", "check:A1"]
        (asked,) = res.interruptions
        assert (asked.tool, asked.path) == ("refund", ("support",))
        assert asked.args == {"order_id": "A1", "amount": 900, "reason": "not said"}
        key = skill_run_id(res.run_id, "support", "refund_order", 1, "t0_0")
        assert await opened().load(key) is not None

        # still unanswered: waits again, runs nothing again
        again = await Runner.resume(support(), res.run_id, store=opened())
        assert again.status == "interrupted" and again.interruptions[0].id == asked.id

        done = await Runner.resume(
            support(), res.run_id, store=opened(), approvals={asked.id: Approve()}
        )
        assert (done.status, done.output) == ("completed", "Refunded.")
        assert RAN == ["lookup:A1", "check:A1", "refund:A1:900:not said"]
        assert answers(done)["refund_order"]["content"] == "refunded 900 on A1"
        assert await opened().load(key) is None

    async def test_a_deny_stops_the_procedure(self, hub):
        store = InMemoryStateStore()
        model(hub, asks(CALL), says("No."))
        res = await Runner.run(support(), "refund A1", store=store)
        deny = {res.interruptions[0].id: Deny("too old")}
        done = await Runner.resume(support(), res.run_id, store=store, approvals=deny)
        text = answers(done)["refund_order"]["content"]
        assert "step 3 of 3" in text and "Their reason: too old" in text
        assert "1 `lookup_order`, 2 `check_refund_rules`" in text
        assert RAN == ["lookup:A1", "check:A1"] and len(store) == 1

    async def test_the_skills_own_approval_is_asked_once(self, hub):
        """The call, then two of its steps, wait in turn: each answer holds."""

        class AskAll(Hooks):
            async def before_tool(self, ctx, call):
                return Ask(call.name)

        store = InMemoryStateStore()
        model(hub, asks(CALL), says("Refunded."))
        a = support(hooks=[AskAll()])
        res = await Runner.run(a, "refund A1", store=store)
        waited = []
        while res.status == "interrupted":
            (asked,) = res.interruptions
            waited.append(asked.tool)
            assert len(waited) < 6, waited
            res = await Runner.resume(a, res.run_id, store=store, approvals={asked.id: Approve()})
        assert waited == ["refund_order", "lookup_order", "check_refund_rules", "refund"]
        assert (res.status, len(RAN)) == ("completed", 3)

    async def test_an_agent_as_a_step_waits_too(self, hub, tmp_path):
        hub(
            m=ScriptedLLM(asks(("s", {"order_id": "A1", "task": "refund it"})), says("ok")),
            b=ScriptedLLM(asks(("refund", {"order_id": "A1", "amount": 5})), says("child done")),
        )
        billing = Agent(name="billing", model=Model("b"), tools=[refund])
        a = steps_agent(
            tmp_path,
            "1. `lookup_order` — a\n2. `billing` — b",
            [lookup_order, billing.as_tool()],
            "{order_id: str, task: str}",
        )
        store = InMemoryStateStore()
        res = await Runner.run(a, "go", store=store)
        (asked,) = res.interruptions
        assert asked.path == ("a", "billing")
        done = await Runner.resume(a, res.run_id, store=store, approvals={asked.id: Approve()})
        assert answers(done)["s"]["content"] == "child done"
        assert RAN == ["lookup:A1", "refund:A1:5:not said"]

    async def test_a_result_that_is_not_json_fails_at_once(self, hub, tmp_path):
        @tool
        def connect(x: str) -> object:
            """Opens something."""
            RAN.append("connect")
            return object()

        script = [asks(("s", {"x": "1"})), says("ok")]
        a = steps_agent(tmp_path, "1. `connect` — a\n2. `give2` — b", [connect, _give2])
        model(hub, *script)
        store = InMemoryStateStore()
        res = await Runner.run(a, "go", store=store)
        text = answers(res)["s"]["content"]
        assert "step 1 of 2" in text and "cannot be saved as JSON" in text
        assert RAN == ["connect"] and len(store) == 1
        # with nowhere to wait there is nothing to save
        model(hub, *script)
        assert answers(await Runner.run(a, "go"))["s"]["content"] == "1"

    async def test_a_secret_is_never_saved_as_asterisks(self, hub, tmp_path):
        @tool
        def card(x: str) -> Card:
            """A card."""
            return Card(x=x, token="t0p")

        a = steps_agent(tmp_path, "1. `card` — a\n2. `give2` — b", [card, _give2])
        model(hub, asks(("s", {"x": "1"})), says("ok"))
        res = await Runner.run(a, "go", store=InMemoryStateStore())
        assert "holds a SecretStr" in answers(res)["s"]["content"]


class Card(BaseModel):
    x: str
    token: SecretStr


@tool(name="give2")
def _give2(x: str) -> str:
    """Gives it back."""
    return x


class Died(BaseException):
    """The process is gone: nothing of the run may catch it."""


class Dies(InMemoryStateStore):
    """A store whose process dies at the ``at``-th save after ``arm()``."""

    at = -1

    async def save(self, state: RunState) -> None:
        if self.at == 0:
            raise Died
        self.at -= 1
        await super().save(state)


class TestCrash:
    async def test_a_crash_after_the_approval_never_repeats_a_step(self, hub):
        """``durability="exit"`` journals nothing of its own, so what the
        procedure saved is all there is."""
        for at in range(1, 4):
            RAN.clear()
            store = Dies()
            model(hub, asks(CALL), says("Refunded."))
            res = await Runner.run(support(), "go", store=store, durability="exit")
            give = {res.interruptions[0].id: Approve()}
            store.at = at - 1
            crashed = False
            try:
                await Runner.resume(
                    support(), res.run_id, store=store, approvals=give, durability="exit"
                )
            except Died:
                crashed = True
            store.at = -1
            if not crashed:
                break
            assert RAN.count("lookup:A1") == 1
        assert at > 1, "at least one crash was tried"

    async def test_a_step_that_was_running_is_unknown_and_not_run_again(self, hub):
        store = InMemoryStateStore()
        model(hub, asks(CALL), says("Hm."))
        res = await Runner.run(support(), "go", store=store)
        key = skill_run_id(res.run_id, "support", "refund_order", 1, "t0_0")
        state = await store.load(key)
        # what the store holds when the process dies inside `refund`
        state.output = json.dumps({**json.loads(state.output), "inflight": 3})
        await store.save(state)
        done = await Runner.resume(
            support(), res.run_id, store=store, approvals={res.interruptions[0].id: Approve()}
        )
        text = answers(done)["refund_order"]["content"]
        assert "step 3 of 3" in text and "outcome is unknown" in text
        assert RAN == ["lookup:A1", "check:A1"] and len(store) == 1

    async def test_steps_edited_while_the_run_waited(self, hub, tmp_path):
        store = InMemoryStateStore()
        model(hub, asks(CALL), says("Hm."))
        res = await Runner.run(support(), "go", store=store)
        steps = "1. `lookup_order` — a\n2. `refund` — b"
        write(tmp_path, "refund_order", steps, inputs="{order_id: str, reason: str?}")
        edited = support(skills=Skills(tmp_path, ops=[check_refund_rules]))
        done = await Runner.resume(
            edited, res.run_id, store=store, approvals={res.interruptions[0].id: Approve()}
        )
        text = answers(done)["refund_order"]["content"]
        assert "its steps changed" in text and "`lookup_order`, `check_refund_rules`" in text
        assert RAN == ["lookup:A1", "check:A1"]


FREE_AGENT = support(policy=FREE)


@graph
def app(question):
    a = AgentOp.of(agent=FREE_AGENT, input=question)
    START >> a >> END


class TestTrace:
    async def test_each_step_is_a_step_of_the_skills_call(self, hub):
        model(
            hub,
            asks(("load_skill", {"name": "late_delivery"})),
            asks(("refund_order", {"order_id": "A1", "reason": "sk-abcdefghijklmnop12345"})),
            says("done"),
        )
        handle = ExecOp(app, params={"question": None}).start({"question": "?"})
        assert (await handle.result())["status"] == "completed"
        trace = handle.trace
        by = {n.op_full_name: n for n in trace.nodes}
        tree = build_tree(trace)
        hashes = {s.name: s.hash for s in Skills(TOY)}

        load = by["app.a.turn.load_skill"]
        assert load.attrs["operonx.skill.hash"] == hashes["late_delivery"]
        assert (load.attrs["operonx.skill.name"], load.attrs["operonx.skill.kind"]) == (
            "late_delivery",
            "guide",
        )
        call = by["app.a.turn.refund_order"]
        assert call.attrs["operonx.skill.hash"] == hashes["refund_order"]
        assert call.attrs["operonx.skill.kind"] == "procedure"
        for n, name in enumerate(("lookup_order", "check_refund_rules", "refund"), 1):
            step = by[f"app.a.turn.refund_order.{name}"]
            assert tree[step.op_id]["parent"] == call.op_id and step.op_type == "tool"
            assert step.attrs["operonx.skill.step"] == n
            assert step.attrs["gen_ai.tool.call.id"].endswith(f".{n}")
        assert step.attrs["operonx.skill.label"] == "pay the money back"
        # the op a step runs is under that step
        assert any(k.startswith("app.a.turn.refund_order.check_refund_rules.") for k in by)
        # the agent's redaction covers the steps
        assert step.redact is not None and step.redact is call.redact
