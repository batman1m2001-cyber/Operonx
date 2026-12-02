"""``tool_calling: schema`` in the loop (docs/SCHEMA_TOOLS_PLAN.md T1/T2).

The endpoint has no ``tools=``: the tools go in the system prompt and each
reply is one JSON object, a call or the answer. Asserted: no ``tools`` or
``tool_choice`` is ever sent, a call round-trips into the canonical history
(the same shape an ``api`` run stores), the last budgeted turn can only
answer, a reply that is neither is re-asked, approvals and compaction run
as on ``api``, and a run whose resources disagree is refused before any
request.
"""

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel

from operonx_agents import (
    Agent,
    Approve,
    ContextPolicy,
    InMemorySession,
    InMemoryStateStore,
    Model,
    Runner,
    UsageLimits,
    tool,
)
from operonx_agents.run.events import TextDelta
from operonx_agents.run.runner import REASK
from tests.agents import RAN, TOOLS, asks, make, roles, says
from tests.fakes import ScriptedLLM

SCHEMA = {"tool_calling": "schema", "structured_output": "native"}


def call(name, **args):
    return says(json.dumps({"tool": name, "args": args}))


def final(value):
    return says(json.dumps({"final": value}))


def schema_of(request):
    return request["response_format"]["json_schema"]["schema"]


@pytest.fixture(autouse=True)
def _ran():
    RAN.clear()
    yield


class TestWire:
    async def test_a_call_round_trips(self, hub):
        agent, llm = make(hub, call("echo", a=1), final("done"), llm_kw=SCHEMA)
        res = await Runner.run(agent, "hi")
        assert (res.status, res.output, RAN) == ("completed", "done", ["echo:1"])
        assert roles(res.messages) == ["user", "assistant", "tool", "assistant"]
        (asked,) = res.messages[1]["tool_calls"]
        assert asked["name"] == "echo" and asked["args"] == {"a": 1}
        assert asked["id"] == f"sc-{res.run_id[:8]}-1-1"
        assert res.messages[2]["tool_call_id"] == asked["id"]
        for request in llm.requests:
            assert "tools" not in request and "tool_choice" not in request
            system = request["messages"][0]["content"]
            assert "## Tools" in system and "- echo: Echo a number." in system
        branches = schema_of(llm.requests[0])["anyOf"]
        assert [b["properties"].get("tool", {}).get("const") for b in branches] == [
            "echo",
            "note",
            "charge",
            "slow",
            None,
        ]

    async def test_the_history_has_the_api_shape(self, hub):
        schema_agent, _ = make(hub, call("echo", a=1), final("done"), llm_kw=SCHEMA)
        a = await Runner.run(schema_agent, "hi")
        api_agent, _ = make(hub, asks(("echo", {"a": 1})), says("done"))
        b = await Runner.run(api_agent, "hi")

        def shape(messages):
            return [
                (
                    m["role"],
                    sorted(m),
                    sorted(c) if (c := (m.get("tool_calls") or [None])[0]) else None,
                )
                for m in messages
            ]

        assert shape(a.messages) == shape(b.messages)
        assert a.messages[1]["content"] == b.messages[1]["content"] == ""

    async def test_the_system_prompt_is_the_same_every_turn(self, hub):
        agent, llm = make(
            hub,
            call("echo", a=1),
            call("echo", a=2),
            final("done"),
            llm_kw=SCHEMA,
            instructions="be terse",
        )
        await Runner.run(agent, "hi")
        systems = {r["messages"][0]["content"] for r in llm.requests}
        assert len(systems) == 1 and next(iter(systems)).startswith("be terse\n\n## Tools")

    async def test_the_last_budgeted_turn_can_only_answer(self, hub):
        agent, llm = make(
            hub,
            call("echo", a=1),
            final("partial"),
            llm_kw=SCHEMA,
            limits=UsageLimits(turns=2),
        )
        res = await Runner.run(agent, "hi")
        assert res.output == "partial" and RAN == ["echo:1"]
        assert "anyOf" in schema_of(llm.requests[0])
        assert schema_of(llm.requests[1]) == {
            "type": "object",
            "properties": {"final": {"type": "string"}},
            "required": ["final"],
            "additionalProperties": False,
        }

    async def test_a_typed_answer(self, hub):
        class Verdict(BaseModel):
            ok: bool
            why: str

        agent, llm = make(
            hub,
            call("echo", a=1),
            final({"ok": True, "why": "echoed"}),
            llm_kw=SCHEMA,
            output_type=Verdict,
        )
        res = await Runner.run(agent, "hi")
        assert res.output == Verdict(ok=True, why="echoed")
        assert schema_of(llm.requests[0])["anyOf"][-1]["properties"]["final"]["required"] == [
            "ok",
            "why",
        ]

    async def test_streaming_sends_the_answer_not_the_json(self, hub):
        agent, _ = make(hub, call("echo", a=1), final("done"), llm_kw=SCHEMA)
        events = [e async for e in Runner.stream(agent, "hi")]
        assert [e.text for e in events if isinstance(e, TextDelta)] == ["done"]

    async def test_an_agent_without_tools_is_a_plain_request(self, hub):
        agent, llm = make(hub, says("hello"), llm_kw=SCHEMA, tools=[])
        res = await Runner.run(agent, "hi")
        assert res.output == "hello" and "response_format" not in llm.requests[0]


class TestReask:
    async def test_a_reply_that_is_no_branch_is_reasked(self, hub):
        agent, llm = make(hub, says("sure, echoing"), final("done"), llm_kw=SCHEMA)
        res = await Runner.run(agent, "hi")
        assert (res.status, res.output, RAN) == ("completed", "done", [])
        fix = REASK.format(error="the reply is not a JSON object")
        assert llm.requests[1]["messages"][-1]["content"] == fix

    async def test_an_unknown_tool_is_reasked(self, hub):
        agent, llm = make(hub, call("wipe"), final("done"), llm_kw=SCHEMA)
        res = await Runner.run(agent, "hi")
        assert res.output == "done" and RAN == []
        assert "there is no tool 'wipe'" in llm.requests[1]["messages"][-1]["content"]

    async def test_reasks_count_against_output_retries(self, hub):
        agent, _ = make(hub, says("nope"), llm_kw=SCHEMA, output_retries=0)
        res = await Runner.run(agent, "hi")
        assert res.status == "failed" and "OutputInvalid" in res.error


@tool(idempotent=False, approval="always")
async def wipe(target: str) -> str:
    """Wipe a target (always asks)."""
    RAN.append(f"wipe:{target}")
    return "wiped"


class TestSameAsApi:
    async def test_a_parked_approval_resumes(self, hub):
        agent, llm = make(
            hub, call("wipe", target="db"), final("done"), llm_kw=SCHEMA, tools=[wipe]
        )
        store, session = InMemoryStateStore(), InMemorySession()
        res = await Runner.run(agent, "wipe it", store=store, session=session)
        assert (res.status, RAN, llm.calls) == ("interrupted", [], 1)
        (asked,) = res.interruptions
        assert asked.tool == "wipe" and asked.args == {"target": "db"}
        done = await Runner.resume(
            agent, res.run_id, store=store, session=session, approvals={asked.id: Approve()}
        )
        assert (done.status, done.output, RAN) == ("completed", "done", ["wipe:db"])
        assert roles(await session.get_items()) == ["user", "assistant", "tool", "assistant"]

    async def test_compaction_runs_as_on_api(self, hub):
        script = [
            says(json.dumps({"tool": "echo", "args": {"a": i}}), prompt_tokens=t)
            for i, t in enumerate((100, 200, 800))
        ] + [final("done")]
        llm = ScriptedLLM(*script, **SCHEMA)
        hub(m=llm, s=ScriptedLLM(says("notes so far")))
        agent = Agent(
            name="a",
            model=Model("m"),
            tools=TOOLS,
            context=ContextPolicy(summarizer=Model("s"), window=1000, keep_recent=2),
        )
        res = await Runner.run(agent, "go")
        assert res.output == "done" and RAN == ["echo:0", "echo:1", "echo:2"]
        last = llm.requests[-1]["messages"]
        assert "notes so far" in last[1]["content"] and "## Tools" in last[0]["content"]


class TestDeclaration:
    async def test_a_mixed_fallback_is_refused_before_any_request(self, hub):
        primary, backup = ScriptedLLM(final("x"), **SCHEMA), ScriptedLLM(says("x"))
        hub(m=primary, b=backup)
        agent = Agent(name="a", model=Model("m", fallback=["b"]), tools=TOOLS)
        with pytest.raises(ValueError, match="mixes tool_calling values") as err:
            await Runner.run(agent, "hi")
        assert "'m': 'schema'" in str(err.value) and "'b': 'api'" in str(err.value)
        assert primary.calls == backup.calls == 0

    async def test_none_with_tools_is_refused(self, hub):
        agent, llm = make(hub, says("x"), llm_kw={"tool_calling": "none"})
        with pytest.raises(ValueError, match="declares tool_calling: none"):
            await Runner.run(agent, "hi")
        assert llm.calls == 0

    async def test_none_without_tools_runs(self, hub):
        agent, _ = make(hub, says("x"), llm_kw={"tool_calling": "none"}, tools=[])
        assert (await Runner.run(agent, "hi")).output == "x"

    def test_describe_shows_it_per_resource(self, hub):
        hub(m=ScriptedLLM(says("x"), **SCHEMA), b=ScriptedLLM(says("x"), **SCHEMA))
        agent = Agent(name="a", model=Model("m", fallback=["b"]), tools=TOOLS)
        assert agent.describe()["tool_calling"] == {"m": "schema", "b": "schema"}

    def test_model_reads_the_declaration(self, hub):
        hub(m=ScriptedLLM(says("x"), **SCHEMA), n=ScriptedLLM(says("x")))
        assert Model("m").tool_calling() == "schema" and Model("n").tool_calling() == "api"
