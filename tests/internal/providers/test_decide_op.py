"""The ``decide`` block (``docs/V2_BLOCK_CONTRACTS.md``, ``decide``): ``DecisionOp``, its ports,
each ``failed`` type it gives (against a local server speaking the ``run`` envelope) and its
default policies.

Its use (§10) is qc-snatcher's filter decider (``src/cases/sentiment_agent/l3_decider``): the
graph is built with an ``llm`` decider or a ``decide`` block (Jev) in its place, never both,
and the Jev answer is turned into the llm's reply shape. In 1.57 the switch is config read in
the graph's body (``config.JEV_FILTER_DECIDER_RESOURCE_KEY``); in 2 it is a build parameter the
``ExecOp`` passes (``V2_SYSTEM_PLAN.md`` §9.2, rule B6). The request and the reading of the
answer (``_jev.request``, ``jev_decider_out_fn``) are copied from 1.57.
"""

from __future__ import annotations

import asyncio
import re
import textwrap
from typing import Any

import pytest
from aiohttp import web

from operonx import END, PARENT, START, ExecOp, graph, op
from operonx.cli.blocks import blocks, ports_of
from operonx.core.ops import GraphOp
from operonx.core.registry import ResourceHub
from operonx.providers import LLMOp
from operonx.providers.ops.decision import DecisionOp
from operonx.testing import fake_model

pytestmark = pytest.mark.unit

QUESTIONS = {"refund": {"type": "noul", "instructions": "The customer asks for a refund."}}


# ─── the contract ───────────────────────────────────────────────────────


def test_its_ports_and_policies():
    with GraphOp(name="g"):
        d = DecisionOp.of(resource="jev", state="s", questions=QUESTIONS)
    assert (d.kind, d.type, d.resource) == ("decide", "decision", "jev")
    assert (list(d.inputs), list(d.outputs)) == (
        ["state", "questions", "assets"], ["answers", "usage", "cost_usd", "model_used"],
    )  # fmt: skip
    assert all(p.description for p in [*d.inputs.values(), *d.outputs.values()])
    assert d.bound == "io"
    assert d._policy is None and not d._retry_off  # the backend retries a 429 or a 5xx itself


def test_the_decide_kind_is_built_and_lists_its_ports():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "decide"]
    assert kind["status"] == "built"
    assert (kind["resource_category"], kind["verbs"]) == ("decide", ["decide", "classify"])
    (cls,) = kind["classes"]
    assert cls["name"] == "operonx.providers.ops.decision.DecisionOp"
    assert cls["ports"] == ports_of(DecisionOp, ["decide", "classify"])
    assert set(cls["ports"]) == {"decide", "classify"}  # by verb


async def _endpoint(request: web.Request) -> web.Response:
    """The ``run`` endpoint: ``/status/<n>`` answers ``n``; ``/slow`` takes a second; ``/text``
    is not JSON; ``/short`` answers no question; ``/ok`` answers each."""
    what = request.path
    if what.startswith("/status/"):
        return web.json_response({"detail": "no"}, status=int(what.split("/")[2]))
    if what == "/slow":
        await asyncio.sleep(1.0)
    if what == "/text":
        return web.Response(text="<html>a proxy page</html>")
    answers = {} if what == "/short" else {"refund": {"type": "noul", "noul": 0.9}}
    return web.json_response({"status": 200, "response": {"answers": answers, "model": "jev"}})


@pytest.fixture
async def endpoint(tmp_path):
    app = web.Application()
    app.router.add_post("/{tail:.*}", _endpoint)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    paths = ["ok", "status/503", "status/429", "status/401", "slow", "text", "short"]
    yaml = "".join(
        f"decide:t5c_{p.replace('/', '_')}:\n  api_type: run\n  base_url: {url}/{p}\n"
        f"  model: jev\n  timeout: 0.3\n  retry: {{max_attempts: 1}}\n"
        for p in paths
    )
    (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:
        yield
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1
        await runner.cleanup()


CASES = [
    ("status_503", "transport"), ("status_429", "limit"), ("status_401", "denied"),
    ("slow", "timeout"), ("text", "invalid"), ("short", "invalid"),
]  # fmt: skip


@pytest.mark.parametrize("which,expected", CASES, ids=[c[0] for c in CASES])
async def test_each_failure_type_on_the_error_edge(endpoint, which, expected):
    seen = []

    @op
    def handler(failed: dict = None):
        seen.append(failed)
        return {"ok": True}

    @graph
    def g():
        d = DecisionOp.of(resource=f"decide:t5c_{which}", state="s", questions=QUESTIONS)
        d.on_error(handler())
        START >> d >> END

    await ExecOp(g).invoke({})
    assert [(f["type"], f["kind"], f["block"]) for f in seen] == [(expected, "decide", "d")]


async def test_an_answer_on_the_local_endpoint(endpoint):
    @graph
    def g():
        d = DecisionOp.of(resource="decide:t5c_ok", state="s", questions=QUESTIONS)
        d["answers"] >> PARENT["answers"]
        START >> d >> END

    out = await ExecOp(g).invoke({})
    assert out["answers"]["refund"]["noul"] == 0.9


# ─── the use: qc-snatcher's filter decider, llm or Jev by a build parameter ─
#
# 1.57, copied from src/cases/sentiment_agent/_jev.py (the wording cut short: the test checks
# the plumbing, not the Vietnamese) and l3_decider/ops.py.

THRESHOLD = 0.5
OTHER = "vi_pham_khac"


def _pattern(item: dict, sep: str) -> str:
    desc = (item.get("description") or "").strip()
    return f"câu ví dụ: {item.get('text') or ''}" + (f"{sep}mô tả: {desc}" if desc else "")


def _listed(items: list) -> str:
    return "\n".join("- " + _pattern(it, " — ") for it in items) or "(không có)"


def request_157(evidence: str, context: str, positives: list, carveouts: list) -> dict:
    pos, cvo = list(positives or []), list(carveouts or [])
    state = f"Câu bằng chứng (AGENT):\n{evidence}\n\nNgữ cảnh hội thoại:\n{(context or '').strip()}"
    questions: dict[str, Any] = {
        "co_vi_pham": {
            "type": "noul",
            "instructions": (f"Có vi phạm không?\n\nMẫu vi phạm:\n{_listed(pos)}"
                             f"\n\nNgoại lệ:\n{_listed(cvo)}"),
            "criteria": {"true": "Có vi phạm.", "false": "Không vi phạm."},
        },
    }  # fmt: skip
    keys = {f"mau_{i:02d}": {"entry_id": it.get("entry_id") or "", "severity": it.get("severity")
                             or ""} for i, it in enumerate(pos, 1)}  # fmt: skip
    if keys:
        criteria = {k: _pattern(it, "\n") for k, it in zip(keys, pos)}
        criteria[OTHER] = "Có vi phạm nhưng không giống mẫu vi phạm nào ở trên."
        questions["mau_vi_pham"] = {"type": "choice", "instructions": "Chọn mẫu khớp nhất.",
                                    "criteria": criteria}  # fmt: skip
    return {"state": state, "questions": questions, "keys": keys}


def verdict_157(answers, error, keys: dict, resource: str) -> dict:
    if error or not isinstance(answers, dict) or "co_vi_pham" not in answers:
        return {"probability": None, "pattern": None}
    p = answers["co_vi_pham"]["noul"]
    chosen = keys.get((answers.get("mau_vi_pham") or {}).get("choice") or "")
    return {"probability": p, "pattern": chosen}


def jev_out_157(answers: dict = None, keys: dict = None, threshold: float = 0.5,
                resource: str = "") -> dict:  # fmt: skip
    v = verdict_157(answers, None, keys or {}, resource)
    if v["probability"] is None:
        raise RuntimeError(f"Jev ({resource}) gave no answer to co_vi_pham")
    p = v["probability"]
    pick = ((answers or {}).get("mau_vi_pham") or {}).get("choice") or ""
    cited = (
        [f"P{int(pick[4:])}"]
        if pick.startswith("mau_") and pick[4:].isdigit() and v["pattern"]
        else []
    )
    return {"result": {"violation": p >= threshold, "cited_positives": cited, "cited_carveouts": [],
                       "reason": f"Jev {resource}: P(vi phạm) = {p:.3f}, ngưỡng {threshold}"}}  # fmt: skip


# 2: the same steps as blocks; the switch is the graph's parameter `jev`, passed when built.


@op
def jev_request(evidence: str = "", context: str = "", positives: list = None,
                carveouts: list = None) -> dict:  # fmt: skip
    """What the llm decider would be shown, as Jev's request."""
    return request_157(evidence, context, positives or [], carveouts or [])


@op
def jev_out(answers: dict = None, keys: dict = None, threshold: float = 0.5, resource: str = ""):
    """Jev's answer in the llm decider's reply shape."""
    return jev_out_157(answers, keys, threshold, resource)


@graph
def filter_decider(evidence: str, context: str, positives: list, carveouts: list,
                   jev: str = None, threshold: float = THRESHOLD):  # fmt: skip
    if jev:  # a build parameter: the graph has the decide block or the llm, never both
        ask = jev_request(evidence=evidence, context=context, positives=positives,
                          carveouts=carveouts)  # fmt: skip
        decided = DecisionOp.of(resource=jev, state=ask["state"], questions=ask["questions"])
        out = jev_out(answers=decided["answers"], keys=ask["keys"], threshold=threshold,
                      resource=jev)  # fmt: skip
        out["result"] >> PARENT["result"]
        START >> ask >> decided >> out >> END
    else:
        decided = LLMOp.of(
            resource="t5c_decider",  # LLMOp names its model without the category
            prompt="Evidence: {evidence}\nContext: {context}\nP: {positives}\nC: {carveouts}",
            parser="json",
            evidence=evidence, context=context, positives=positives, carveouts=carveouts,
            fields=["result: dict"],
        )  # fmt: skip
        decided["result"] >> PARENT["result"]
        START >> decided >> END


CALL = {
    "evidence": "[00:12]: anh không trả thì em báo công an đấy",
    "context": "[3] AGENT: anh không trả thì em báo công an đấy\n[4] CUSTOMER: sao lại thế",
    "positives": [
        {"text": "nói khách là lừa đảo", "severity": "cao", "entry_id": "v-7"},
        {"text": "dọa báo công an", "description": "đe dọa khách", "severity": "nghiêm trọng",
         "entry_id": "v-9"},
    ],
    "carveouts": [{"text": "nhắc hậu quả pháp lý theo hợp đồng", "entry_id": "c-1"}],
}  # fmt: skip

JEV_YAML = """
    decide:t5c_jev:
      api_type: fake
      script: [{co_vi_pham: {noul: 0.82}, mau_vi_pham: {choice: mau_02}}]
"""


@pytest.fixture
def jev_hub(tmp_path):
    (tmp_path / "resources.yaml").write_text(textwrap.dedent(JEV_YAML), encoding="utf-8")
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:
        yield ResourceHub._instance
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


def _kinds(built) -> list:
    return sorted(o.kind for o in built._ops.values() if o.kind)


def test_the_build_parameter_picks_the_block():
    unbound = {k: None for k in CALL}
    with_jev = filter_decider(**unbound, jev="decide:t5c_jev")
    with_llm = filter_decider(**unbound)
    assert "decide" in _kinds(with_jev) and "llm" not in _kinds(with_jev)
    assert "llm" in _kinds(with_llm) and "decide" not in _kinds(with_llm)


async def test_jev_in_the_llm_decider_s_place_gives_the_llm_s_reply_shape(jev_hub):
    llm_reply = (
        '{"result": {"violation": true, "cited_positives": ["P2"], "cited_carveouts": [],'
        ' "reason": "dọa báo công an"}}'
    )
    params = {k: None for k in CALL}
    with fake_model(llm_reply, key="llm:t5c_decider") as llm:
        by_llm = await ExecOp(filter_decider, params=params).invoke(CALL)
        by_jev = await ExecOp(filter_decider, params={**params, "jev": "decide:t5c_jev"}).invoke(
            CALL
        )
    assert len(llm.calls) == 1  # the llm was asked once, by the graph built without Jev
    # the same shape, read by the same apply_decider_result_fn in 1.57
    assert set(by_jev["result"]) == set(by_llm["result"])
    assert (by_jev["result"]["violation"], by_jev["result"]["cited_positives"]) == (True, ["P2"])
    assert re.search(r"P\(vi phạm\) = 0\.820", by_jev["result"]["reason"])

    # 1.57's steps on the same answer give the same result
    jev = jev_hub.get("decide:t5c_jev")
    (sent,) = jev.calls
    asked = request_157(CALL["evidence"], CALL["context"], CALL["positives"], CALL["carveouts"])
    assert (sent["state"], sent["questions"]) == (asked["state"], asked["questions"])
    answers = {"co_vi_pham": {"noul": 0.82}, "mau_vi_pham": {"choice": "mau_02"}}
    then = jev_out_157(answers, asked["keys"], THRESHOLD, "decide:t5c_jev")
    assert by_jev["result"] == then["result"]


async def test_a_jev_failure_fails_the_call_it_is_never_a_no(tmp_path):
    (tmp_path / "resources.yaml").write_text(
        "decide:t5c_jev:\n  api_type: fake\n  script: [{status: 503}]\n"
        "  retry: {max_attempts: 1}\n",
        encoding="utf-8",
    )
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:
        params = {**{k: None for k in CALL}, "jev": "decide:t5c_jev"}
        out = await ExecOp(filter_decider, params=params, errors="record").invoke(CALL)
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1
    assert "result" not in out or out["result"] is None
    assert [e["failed"] for e in out["$errors"].values()] == ["transport"]
