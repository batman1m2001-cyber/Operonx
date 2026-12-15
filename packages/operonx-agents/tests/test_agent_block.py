"""The ``agent`` block (operonx's ``docs/V2_BLOCK_CONTRACTS.md``, ``agent``): ``AgentOp`` and
``AgentDoorOp`` as they are (*as today*: their ports and behaviour do not change), their kind
and verb, the ``failed`` types of the model errors this package raises, and their entry in
``operonx blocks --json``. Then one use, with ``memory``.

What the contract says and the code does not (left as it is, listed in the release notes):
``AgentOp`` takes ``input``, ``session_id``, ``deps`` and gives ``output``, ``status``,
``usage``, ``interruptions``, ``state_id``, ``error``, ``messages``, where the contract has
``input``, ``session`` and ``output``, ``steps``, ``stopped_by``. A run that fails or hits a
limit ends with ``status`` ``failed`` or ``limit``: it never fails the block, so nothing reaches
its error edge. A tool is a ``Tool``; a block of a known kind (a store operation) is handed to
the agent inside one.

The use: mr-finance's assistant, Ong (``src/assistant``): what it remembers about the person
typing goes into its instructions, it looks something up when what it was given is not enough
(in mr-finance an ontology query, answered and sent back to the model: ``ask``, ``look``, the
model again), and it proposes what to remember, which is kept. Here the memory is
``memory:assistant`` on ``store:main``, the look-up a store read handed to the agent as its
tool, and the model scripted.
"""

from __future__ import annotations

import json
import textwrap

import pytest
from operonx import END, PARENT, START, ExecOp, Store, graph, op
from operonx.cli.blocks import blocks
from operonx.core.ops import GraphOp
from operonx.core.policy import failure_type
from operonx.core.registry import ResourceHub

from operonx_agents import Agent, AgentOp, MemoryOp, Model, tool
from operonx_agents.errors import ModelError, ModelRefused, ModelTimeout, OutputInvalid
from operonx_agents.serve import AgentDoorOp
from operonx_agents.testing import ScriptedLLM, asks, says, scripted


@tool(readonly=True)
async def balance(account: str) -> str:
    """An account's balance."""
    return "1200"


TELLER = Agent(name="teller", model=Model("m"), tools=[balance])


# ─── the contract ───────────────────────────────────────────────────────


def test_its_ports_kind_and_verb_as_today():
    with GraphOp(name="g"):
        run = AgentOp.of(agent=TELLER, input="hi")
    assert (run.kind, run.type, run.verb) == ("agent", "agent", "run")
    assert list(run.inputs) == ["input", "session_id", "deps"]
    assert list(run.outputs) == [
        "output", "status", "usage", "interruptions", "state_id", "error", "messages",
    ]  # fmt: skip
    assert run.specific_metadata == {"agent": "teller", "model": "m", "verb": "run"}
    door = AgentDoorOp(agent=TELLER, store=None, sessions=None, deps=None, durability="turn")
    assert (door.kind, door.verb) == ("agent", "run")


def test_the_agent_kind_is_built():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "agent"]
    assert (kind["status"], kind["tier"], kind["verbs"]) == ("built", "composite", ["run"])
    assert kind["built_on"] == ["llm", "memory"]
    assert [c["name"] for c in kind["classes"]] == [
        "operonx_agents.compose.AgentOp", "operonx_agents.serve.AgentDoorOp",
    ]  # fmt: skip
    run, door = (c["ports"] for c in kind["classes"])
    assert [p["name"] for p in run["in"]] == ["input", "session_id", "deps"]
    assert "output" in [p["name"] for p in run["out"]]  # stream=True: `event` in its place
    assert [p["name"] for p in door["out"]] == ["frame"]


async def test_the_model_errors_are_typed_by_the_failure_map(hub):
    hub(down=ScriptedLLM(ConnectionError("the gateway is down")), gone=ScriptedLLM(
        TimeoutError("no answer")))  # fmt: skip
    with pytest.raises(ModelError) as raised:
        await Model("down", fallback=["gone"]).request([{"role": "user", "content": "hi"}])
    assert failure_type(raised.value) == "timeout"  # raised from the last model's error
    with pytest.raises(ModelError) as raised:
        await Model("down").request([{"role": "user", "content": "hi"}])
    assert failure_type(raised.value) == "transport"
    assert failure_type(OutputInvalid("did not validate")) == "invalid"
    assert failure_type(ModelRefused("every resource refused")) == "refused"
    assert failure_type(ModelTimeout(0.5, "llm:m")) == "timeout"


async def test_a_run_that_fails_ends_with_its_status_not_on_the_error_edge(hub):
    hub(m=ScriptedLLM(ConnectionError("the gateway is down")))

    @op
    def told(failed: dict = None):
        return {"type": failed["type"]}

    @graph
    def ask(question):
        run = AgentOp.of(agent=TELLER, input=question)
        handler = told()
        run.on_error(handler)
        run["status"] >> PARENT["status"]
        handler["type"] >> PARENT["type"]
        START >> run >> END

    out = await ExecOp(ask, params={"question": None}).invoke({"question": "balance?"})
    assert out["status"] == "failed" and out.get("type") is None  # as today


# ─── the use: mr-finance's Ong, with what it remembers ──────────────────

FLOWS = Store(
    "t5d_flows", "The household's money in and out, by month.", resource="store:main",
    tables=["month_flows"],
)  # fmt: skip


@FLOWS.writes(idempotent=True)
def _ready(db) -> None:
    db.executescript(
        "create table if not exists month_flows (month text primary key, money_in real, "
        "money_out real);"
        "insert or replace into month_flows values ('2026-10', 41000000, 38500000);"
        "insert or replace into month_flows values ('2026-11', 42000000, 45200000);"
    )


@FLOWS.reads
def month_flow(db, month: str) -> dict:
    row = db.execute(
        "select money_in, money_out from month_flows where month = ?", (month,)
    ).fetchone()
    return {"month": month, "in": row[0], "out": row[1]} if row else {"month": month}


@tool(readonly=True)
async def look(month: str) -> dict:
    """The household's money in and out in one month (YYYY-MM): look it up when the question
    needs a month that is not in what you were given."""
    return month_flow(month=month)


def _instructions(ctx) -> str:
    return "Bạn là Ong, trợ lý tài chính của nhà mình.\nOng nhớ:\n" + ctx.deps


ONG = Agent(name="ong", model=Model("assistant"), tools=[look], instructions=_instructions)


@op
def profile(mine: list, ours: list) -> dict:
    """What Ong remembers, as its instructions read it (mr-finance's ``memory.profile``)."""
    lines = [f"- [{i['id']}] {i['kind']}: {i['text']}" for i in [*mine, *ours]]
    return {"text": "\n".join(lines) or "(nothing yet)"}


@op
def proposal(output: str, speaker: str) -> dict:
    """The reply, and the first thing Ong proposes to remember (mr-finance's ``parse``)."""
    got = json.loads(output)
    first = (got.get("remember") or [{}])[0]
    item = {"kind": first.get("type"), "text": first.get("text"), "source": {"said": "told"}}
    return {"reply": got["reply"], "about": first.get("about") or speaker, "item": item}


@graph
def ong_answers(question: str, speaker: str):
    mine = MemoryOp.of(resource="memory:assistant", verb="recall", owner=speaker)
    ours = MemoryOp.of(resource="memory:assistant", verb="recall", owner="chung")
    made = profile(mine=mine["items"], ours=ours["items"])
    ong = AgentOp.of(agent=ONG, input=question, deps=made["text"])
    said = proposal(output=ong["output"], speaker=speaker)
    keep = MemoryOp.of(
        resource="memory:assistant", verb="keep", owner=said["about"], item=said["item"]
    )
    said["reply"] >> PARENT["reply"]
    ong["status"] >> PARENT["status"]
    keep["done"] >> PARENT["kept"]
    START >> [mine, ours] >> made >> ong >> said >> keep >> END


@pytest.fixture
def ong_hub(tmp_path):
    yaml = textwrap.dedent(f"""
        store:main:
          api_type: sqlite
          path: {(tmp_path / "state.db").as_posix()}
        memory:assistant:
          on: store:main
    """)
    (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:
        _ready()
        yield
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


@graph
def seed(owner: str, kind: str, text: str):
    made = seed_item(kind=kind, text=text)
    keep = MemoryOp.of(resource="memory:assistant", verb="keep", owner=owner, item=made["item"])
    START >> made >> keep >> END


@op
def seed_item(kind: str, text: str) -> dict:
    return {"item": {"kind": kind, "text": text, "source": {"said": "told"}}}


async def test_mr_finance_s_ong_recalls_looks_up_and_keeps_what_it_is_told(ong_hub):
    async def run(g, **inputs):
        return await ExecOp(g, params={k: None for k in inputs}).invoke(inputs)

    await run(seed, owner="anh", kind="alias", text="Anh gọi quỹ khẩn cấp là quỹ đen")
    await run(seed, owner="chung", kind="plan", text="Nhà mình để dành mua xe năm 2028")
    answer = {
        "reply": "Tháng 11 nhà mình chi 45,2 triệu, nhiều hơn thu 3,2 triệu.",
        "remember": [{"type": "habit", "about": "anh", "text": "Anh xem chi tiêu vào cuối tháng"}],
    }
    model = ScriptedLLM(asks(("look", {"month": "2026-11"})), says(json.dumps(answer)))
    with scripted(assistant=model):
        out = await run(ong_answers, question="Tháng trước nhà mình tiêu bao nhiêu?", speaker="anh")
        assert (out["status"], out["reply"], out["kept"]) == ("completed", answer["reply"], True)
        system = model.requests[0]["messages"][0]["content"]
        assert "alias: Anh gọi quỹ khẩn cấp là quỹ đen" in system
        assert "plan: Nhà mình để dành mua xe năm 2028" in system
        looked = [m for m in model.requests[1]["messages"] if m.get("role") == "tool"]
        assert "45200000" in looked[0]["content"]  # the store read the agent called

        @graph
        def recall(owner: str):
            got = MemoryOp.of(resource="memory:assistant", verb="recall", owner=owner)
            got["items"] >> PARENT["items"]
            START >> got >> END

        items = (await run(recall, owner="anh"))["items"]
    assert [(i["kind"], i["text"]) for i in items] == [
        ("habit", "Anh xem chi tiêu vào cuối tháng"),
        ("alias", "Anh gọi quỹ khẩn cấp là quỹ đen"),
    ]
