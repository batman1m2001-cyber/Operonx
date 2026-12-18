"""The ``guardrail`` block (``docs/V2_BLOCK_CONTRACTS.md``, ``guardrail``): ``GuardrailOp``, the
resource guards of today (``operonx.core.registry.guards``) made usable as a node, on a
``guard:<name>`` resource. Its ports, a no that is not a failure, and each ``failed`` type of
what a guard stands on.

The use: mr-finance's never-list for what Ong remembers (``src/_ontology/memory/types.yaml``,
action ``remember``, and ``src/_ontology/rules.py``): no amount of money, no account or card
number, no password or OTP. In mr-finance the ontology judges a candidate before
``memory.add``; here the three rules are guards on ``guard:memory``, and a branch on ``ok``
keeps the candidate or says why not. The words and patterns are copied; the rest of the
ontology (a type's own rules, who is typing) is not a safety rule on text and is left out.
"""

from __future__ import annotations

import re
import textwrap

import pytest

from operonx import END, PARENT, START, ExecOp, graph, op
from operonx.cli.blocks import blocks, ports_of
from operonx.core.ops import GraphOp, if_
from operonx.core.registry import ResourceHub
from operonx.providers.guard import GuardConfig, GuardRules, create_guard
from operonx.providers.ops.guardrail import GuardrailOp

pytestmark = pytest.mark.unit


@pytest.fixture
def hub(tmp_path):
    yaml = textwrap.dedent("""
        guard:t5d_memory: {}
        guard:t5d_outbound:
          on: llm:moderator
    """)
    (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    removes = []
    try:
        yield lambda key, fn: removes.append(ResourceHub.guard(key, fn))
    finally:
        for remove in removes:
            remove()
        ResourceHub._instance = before
        ResourceHub.revision += 1


async def _run(g, errors="raise", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


# ─── the contract ───────────────────────────────────────────────────────


def test_its_ports_and_policies():
    with GraphOp(name="g"):
        judged = GuardrailOp.of(resource="t5d_memory", text="x")
    assert (judged.kind, judged.type, judged.resource) == ("guardrail", "guardrail", "t5d_memory")
    assert (list(judged.inputs), list(judged.outputs)) == (["text"], ["ok", "reason", "text"])
    assert judged.inputs["text"].required
    assert all(p.description for p in [*judged.inputs.values(), *judged.outputs.values()])
    assert judged.bound == "io"
    assert judged._policy is None and not judged._retry_off  # no retry of its own


def test_the_config_names_what_it_stands_on():
    assert GuardConfig().on is None
    assert GuardConfig.model_validate({True: "llm:moderator"}).on == "llm:moderator"  # YAML 1.1
    assert GuardConfig(on="decide:toxic").on == "decide:toxic"
    with pytest.raises(ValueError, match="llm:<name> or decide:<name>"):
        GuardConfig(on="store:main")
    assert isinstance(create_guard(GuardConfig()), GuardRules)


def test_the_guardrail_kind_is_built_and_lists_its_ports():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "guardrail"]
    assert kind["status"] == "built"
    assert (kind["resource_category"], kind["built_on"]) == ("guard", ["check", "decide", "llm"])
    (cls,) = kind["classes"]
    assert cls["name"] == "operonx.providers.ops.guardrail.GuardrailOp"
    assert cls["ports"] == ports_of(GuardrailOp)


@graph
def judge(text: str):
    judged = GuardrailOp.of(resource="guard:t5d_outbound", text=text)
    handler = told()
    judged.on_error(handler)
    judged["ok"] >> PARENT["ok"]
    judged["reason"] >> PARENT["reason"]
    judged["text"] >> PARENT["text"]
    handler["type"] >> PARENT["type"]
    START >> judged >> END


@op
def told(failed: dict = None):
    return {"type": failed["type"]}


async def test_with_no_guard_it_passes_and_a_permission_error_is_a_no(hub):
    out = await _run(judge, text="hello")
    assert (out["ok"], out["reason"], out["text"]) == (True, None, "hello")

    def no_shouting(key, method, args, kwargs):
        if args[0].isupper():
            raise PermissionError("no shouting")

    hub("guard:t5d_outbound", no_shouting)  # added after the resource was made: it counts
    out = await _run(judge, text="HELLO")
    assert (out["ok"], out["reason"], out["text"]) == (False, "no shouting", "HELLO")
    assert out.get("type") is None  # a no is not a failure


@pytest.mark.parametrize(
    "error,expected",
    [(TimeoutError("the moderator did not answer"), "timeout"),
     (ConnectionError("the moderator is down"), "transport")],
    ids=["timeout", "transport"],
)  # fmt: skip
async def test_a_guard_that_fails_fails_the_block_as_what_it_stands_on(hub, error, expected):
    async def asks_the_moderator(key, method, args, kwargs):
        raise error

    hub("guard:t5d_outbound", asks_the_moderator)
    out = await _run(judge, text="hello")
    assert out["type"] == expected and out.get("ok") is None


async def test_a_guard_on_another_resource_does_not_judge_this_one(hub):
    def never(key, method, args, kwargs):
        raise PermissionError("never")

    hub("guard:t5d_memory", never)
    out = await _run(judge, text="hello")
    assert out["ok"] is True


# ─── the use: mr-finance's never-list for what Ong remembers ────────────

# Copied from src/_ontology/rules.py and the action `remember` in src/_ontology/memory/types.yaml.
_UNIT = r"(?:k|K|nghìn|ngàn|ng|tr|triệu|củ|tỷ|tỉ|đ|đồng|vnd|vnđ|usd|\$|đô|xu)"
MONEY = re.compile(
    rf"\d+(?:[.,]\d+)*\s*{_UNIT}(?!\w)" r"|\$\s*\d" r"|\d{1,3}(?:[.,]\d{3})+(?!\d)",
    re.IGNORECASE,
)
SECRET = re.compile(
    r"mật\s*khẩu|mat\s*khau|password|passcode|\bpass\b|\botp\b|mã\s*pin|\bpin\b|\bcvv\b|"
    r"mã\s*xác\s*(?:thực|nhận)",
    re.IGNORECASE,
)
NUMBER = re.compile(r"(?:\d[ .-]?){9,}")


def no_money(key, method, args, kwargs):
    if MONEY.search(args[0]):
        raise PermissionError("không nhớ số tiền: sổ sách giữ việc đó")


def no_account_number(key, method, args, kwargs):
    if NUMBER.search(args[0]):
        raise PermissionError("không nhớ số tài khoản, số thẻ hay số giấy tờ")


def no_secret(key, method, args, kwargs):
    if SECRET.search(args[0]):
        raise PermissionError("không nhớ mật khẩu hay mã OTP")


KEPT: list = []


@op
def keep(about: str, kind: str, text: str):
    KEPT.append((about, kind, text))
    return {"remembered": {"about": about, "kind": kind, "text": text}}


@op
def refused(reason: str):
    return {"remembered": None, "why": reason}


@graph
def remember(about: str, kind: str, text: str):
    judged = GuardrailOp.of(resource="guard:t5d_memory", text=text)
    kept = keep(about=about, kind=kind, text=judged["text"])
    no = refused(reason=judged["reason"])
    routed = if_(judged["ok"] == True, kept).else_(no)  # noqa: E712
    routed.join("remembered") >> PARENT["remembered"]
    no["why"] >> PARENT["why"]
    START >> judged >> routed


@pytest.mark.parametrize(
    "text,why",
    [
        ("Anh gọi quỹ khẩn cấp là quỹ đen", None),
        ("Em để dành 5 triệu mỗi tháng", "không nhớ số tiền: sổ sách giữ việc đó"),
        ("Số tài khoản của anh là 0123 456 789", "không nhớ số tài khoản, số thẻ hay số giấy tờ"),
        ("Mật khẩu ngân hàng là hoa hồng", "không nhớ mật khẩu hay mã OTP"),
        ("Đi chợ vào ngày 5 mỗi tháng, 2 lần", None),  # a day and a count are not money
    ],
)
async def test_mr_finance_s_never_list_as_guards_on_guard_memory(hub, text, why):
    for rule in (no_money, no_account_number, no_secret):
        hub("guard:t5d_memory", rule)
    KEPT.clear()
    out = await _run(remember, about="anh", kind="alias", text=text)
    if why is None:
        assert out["remembered"] == {"about": "anh", "kind": "alias", "text": text}
        assert KEPT == [("anh", "alias", text)]
    else:
        assert (out["remembered"], out["why"], KEPT) == (None, why, [])
