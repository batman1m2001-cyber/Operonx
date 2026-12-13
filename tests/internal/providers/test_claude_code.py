"""``api_type: claude-code`` (CLAUDE_CODE_LLM_PLAN C1/C2) against a stand-in ``claude`` script:
no real call, no real account."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from operonx import END, START, Operon, graph
from operonx.core.registry import ResourceHub
from operonx.providers.llms import claude_code
from operonx.providers.llms.config import ClaudeCodeConfig, LLMConfig
from operonx.providers.llms.factory import create_llm
from operonx.providers.ops import LLMOp

pytestmark = pytest.mark.unit

STAND_IN = Path(__file__).parent / "_claude_stand_in" / "claude"
ASK = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "hi"}]


@pytest.fixture
def box(tmp_path, monkeypatch):
    """An empty machine: its own HOME, its own sign-in root, the stand-in binary."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OPERONX_CLAUDE_BIN", str(STAND_IN))
    monkeypatch.setenv("OPERONX_CLAUDE_HOME", str(tmp_path / "signins"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-leak")
    claude_code._known.clear()
    claude_code._gates.clear()
    return tmp_path


def sign_in(box, account=None, email="shared@x.test"):
    home = claude_code.home_of(account)
    home.mkdir(parents=True, exist_ok=True)
    (home / "auth.json").write_text(json.dumps({"email": email}))


def machine(box, email="box@x.test"):
    (box / ".machine-auth.json").write_text(json.dumps({"email": email}))


def llm(**kw):
    return create_llm(LLMConfig.create_config({"api_type": "claude-code", "model": "haiku", **kw}))


def said(completion):
    return json.loads(completion.choices[0].message.content)


def calls(box):
    return [json.loads(ln) for ln in (box / "calls.log").read_text().splitlines()]


def test_the_config_is_chosen_by_api_type():
    config = LLMConfig.create_config({"api_type": "claude-code"})
    assert isinstance(config, ClaudeCodeConfig) and config.model == "sonnet"
    assert config.machine_login and config.accounts == "any" and config.parallel == 2
    with pytest.raises(ValueError, match="'any' or 'own'"):
        LLMConfig.create_config({"api_type": "claude-code", "accounts": "all"})


async def test_generate_is_one_clean_headless_call(box):
    machine(box)
    got = await llm().generate(ASK)
    answer = said(got)
    assert answer == {
        "who": "box@x.test", "model": "haiku", "system": "Be brief.", "prompt": "hi",
        "cwd_empty": True, "tools": "",
    }  # fmt: skip
    assert got.usage.prompt_tokens == 115 and got.usage.completion_tokens == 7
    assert got.usage.prompt_tokens_details.cached_tokens == 100
    assert got.usage.notional_cost_usd == 0.0123
    assert got.system_fingerprint == "claude-code:machine"
    run = calls(box)[-1]
    assert not [k for k in run["env"] if k.startswith(("ANTHROPIC", "CLAUDE"))]
    for flag in ("--setting-sources=", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in run["args"]


async def test_several_turns_become_labelled_blocks(box):
    machine(box)
    turns = [
        {"role": "user", "content": "one"},
        {"role": "assistant", "content": "two"},
        {"role": "user", "content": [{"type": "text", "text": "three"}]},
    ]
    answer = said(await llm().generate(turns))
    assert answer["prompt"] == "[user]\none\n\n[assistant]\ntwo\n\n[user]\nthree"
    assert answer["system"] == ""  # named even when empty: never Claude Code's own agent prompt


PNG = "data:image/png;base64,iVBORw0KGgo="
PDF = "data:application/pdf;base64,JVBERi0xLjQ="


async def test_a_photo_and_a_pdf_go_in_as_content_blocks(box):
    machine(box)
    ask = [{"role": "system", "content": "Read it."}, {"role": "user", "content": [
        {"type": "text", "text": "what does it say?"},
        {"type": "image_url", "image_url": {"url": PNG}},
        {"type": "file", "file": {"filename": "a.pdf", "file_data": PDF}},
    ]}]  # fmt: skip
    got = await llm().generate(ask)
    answer = said(got)
    sent = json.loads(answer["prompt"])
    assert sent["type"] == "user" and sent["message"]["role"] == "user"
    assert sent["message"]["content"] == [
        {"type": "text", "text": "what does it say?"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}},
        {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": "JVBERi0xLjQ="}},
    ]  # fmt: skip
    assert answer["system"] == "Read it." and got.usage.notional_cost_usd == 0.0123
    args = calls(box)[-1]["args"]
    assert args[args.index("--input-format") + 1] == "stream-json"
    assert args[args.index("--output-format") + 1] == "stream-json" and "--verbose" in args
    streamed = "".join(
        c.choices[0].delta.content or "" for c in [c async for c in llm().stream(ask)] if c.choices
    )
    assert json.loads(json.loads(streamed)["prompt"]) == sent


async def test_text_only_stays_text_and_a_linked_photo_is_refused(box):
    machine(box)
    await llm().generate(ASK)
    assert "--input-format" not in calls(box)[-1]["args"]
    linked = [
        {
            "role": "user",
            "content": [{"type": "image_url", "image_url": {"url": "https://x.test/a.png"}}],
        }
    ]
    with pytest.raises(claude_code.ClaudeCodeError, match="data: URL"):
        await llm().generate(linked)


async def test_stream_yields_the_text_then_the_usage(box):
    machine(box)
    chunks = [c async for c in llm().stream(ASK)]
    text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
    assert json.loads(text)["prompt"] == "hi"
    assert len([c for c in chunks if c.choices and c.choices[0].delta.content]) > 1
    assert chunks[-2].choices[0].finish_reason == "stop"
    assert chunks[-1].choices == [] and chunks[-1].usage.total_tokens == 122


async def test_the_answer_comes_at_the_result_not_when_the_process_ends(box):
    machine(box)
    model = llm(parallel=1)
    lingers = [{"role": "user", "content": "LINGER"}]
    began = time.monotonic()
    assert said(await model.generate(lingers))["prompt"] == "LINGER"
    assert time.monotonic() - began < 1.2  # the CLI lingers 1.5 s after its result: not waited for
    began = time.monotonic()
    chunks = [c async for c in model.stream(lingers)]
    assert time.monotonic() - began < 2.7  # the call waited for the first one's place (parallel=1), not for its own end
    assert chunks[-1].usage.total_tokens == 122 and json.loads(
        "".join(c.choices[0].delta.content or "" for c in chunks if c.choices))["prompt"] == "LINGER"
    for _ in range(40):  # each process is still reaped, and its place given back
        if not claude_code._reaping:
            break
        await asyncio.sleep(0.1)
    assert not claude_code._reaping
    assert [c["args"] for c in calls(box)].count(["exited"]) == 2
    assert said(await model.generate(ASK))["prompt"] == "hi"


async def test_a_json_schema_is_handed_to_the_cli(box):
    machine(box)
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    got = await llm().generate(
        ASK, response_format={"type": "json_schema", "json_schema": {"name": "x", "schema": schema}}
    )
    assert said(got) == {"schema": schema}


async def test_the_lookup_order_is_own_then_shared_then_machine(box):
    model = llm()
    with pytest.raises(claude_code.ClaudeCodeSignedOut, match="not signed in for 'lan'"):
        with claude_code.use_account("lan"):
            await model.generate(ASK)
    assert not (box / "calls.log").exists() or all("-p" not in c["args"] for c in calls(box))

    machine(box)
    claude_code._known.clear()
    with claude_code.use_account("lan"):
        assert said(await model.generate(ASK))["who"] == "box@x.test"
    sign_in(box)
    claude_code._known.clear()
    with claude_code.use_account("lan"):
        assert said(await model.generate(ASK))["who"] == "shared@x.test"
    sign_in(box, "lan", "lan@x.test")
    with claude_code.use_account("lan"):
        got = await model.generate(ASK)
    assert said(got)["who"] == "lan@x.test" and got.system_fingerprint == "claude-code:own"
    assert said(await model.generate(ASK))["who"] == "shared@x.test"  # outside: no account


async def test_accounts_own_and_machine_login_false_turn_the_fallbacks_off(box):
    machine(box)
    sign_in(box)
    with pytest.raises(claude_code.ClaudeCodeSignedOut):
        with claude_code.use_account("lan"):
            await llm(accounts="own").generate(ASK)
    claude_code.home_of(None).joinpath("auth.json").unlink()
    claude_code._known.clear()
    with pytest.raises(claude_code.ClaudeCodeSignedOut):
        await llm(machine_login=False).generate(ASK)
    assert (await llm().account_status())["source"] == "machine"


async def test_two_people_run_at_once_on_two_accounts(box):
    sign_in(box, "lan", "lan@x.test")
    sign_in(box, "minh", "minh@x.test")
    model = llm(parallel=1)

    async def ask(who):
        with claude_code.use_account(who):
            return said(await model.generate([{"role": "user", "content": "SLOW"}]))["who"]

    await ask("lan")  # the sign-in checks are remembered: what follows times the calls only
    await ask("minh")
    began = time.monotonic()
    assert await asyncio.gather(ask("lan"), ask("minh")) == ["lan@x.test", "minh@x.test"]
    side_by_side = time.monotonic() - began
    began = time.monotonic()
    await asyncio.gather(ask("lan"), ask("lan"))
    one_after_another = time.monotonic() - began
    assert side_by_side < 0.75 < one_after_another  # parallel counts per sign-in


async def test_refusals_and_failures(box):
    machine(box)
    model = llm()
    with pytest.raises(claude_code.ClaudeCodeError, match="calls no tools"):
        await model.generate(ASK, tools=[{"type": "function", "function": {"name": "f"}}])
    with pytest.raises(claude_code.ClaudeCodeError, match="one answer"):
        await model.generate(ASK, n=2)
    with pytest.raises(claude_code.ClaudeCodeError, match="overloaded"):
        await model.generate([{"role": "user", "content": "BOOM"}])
    with pytest.raises(claude_code.ClaudeCodeError, match="overloaded"):
        [c async for c in model.stream([{"role": "user", "content": "BOOM"}])]
    with pytest.raises(claude_code.ClaudeCodeError, match="did not answer in 0 s"):
        await llm(timeout=0.1).generate([{"role": "user", "content": "SLOW"}])
    (box / ".machine-auth.json").unlink()  # signed out behind our back: the CLI says so
    with pytest.raises(claude_code.ClaudeCodeSignedOut):
        await model.generate(ASK)


def test_an_account_names_a_directory_and_nothing_else(box):
    for bad in ("../x", "a/b", "_shared", ".hidden", "a b"):
        with pytest.raises(ValueError):
            claude_code.home_of(bad)
    assert claude_code.home_of("lan@x.test").name == "lan@x.test"
    assert claude_code.home_of(None).name == "_shared"


async def test_sign_in_by_link_and_code(box):
    assert await claude_code.status("lan") == {"signed_in": False, "email": None, "source": None}
    login = await claude_code.start_login("lan")
    assert login.url == "https://claude.example/oauth?state=abc123"
    assert await login.finish("good-lan@x.test") == {
        "signed_in": True, "email": "lan@x.test", "error": None,
    }  # fmt: skip
    assert await claude_code.status("lan") == {
        "signed_in": True,
        "email": "lan@x.test",
        "source": "own",
    }
    assert oct(claude_code.home_of("lan").stat().st_mode)[-3:] == "700"
    assert not (box / ".machine-auth.json").exists()  # never the machine's login
    assert (await claude_code.logout("lan")) == {"signed_in": False, "email": None}


async def test_a_refused_code_is_not_repeated_back(box):
    login = await claude_code.start_login()
    got = await login.finish("secret-code-1")
    assert got["signed_in"] is False and "secret-code-1" not in got["error"] and "…" in got["error"]
    assert (await login.finish("good-a@x.test"))["error"] == "That sign-in has ended — start again"
    assert (await claude_code.own_status())["signed_in"] is False


async def test_two_people_sign_in_at_once(box):
    lan, minh = await asyncio.gather(
        claude_code.start_login("lan"), claude_code.start_login("minh")
    )
    assert (await minh.finish("good-minh@x.test"))["email"] == "minh@x.test"
    assert (await lan.finish("good-lan@x.test"))["email"] == "lan@x.test"
    assert (await claude_code.status("minh"))["email"] == "minh@x.test"


async def test_an_unfinished_sign_in_ends_itself(box, monkeypatch):
    monkeypatch.setattr(claude_code, "LOGIN_WAIT_S", 0.2)
    login = await claude_code.start_login("lan")
    await asyncio.sleep(0.6)
    assert login.ended
    assert (await login.finish("good-lan@x.test"))["signed_in"] is False


RESOURCES = """
llm:drafter:
  api_type: claude-code
  model: haiku
"""


@graph
def claude_code_draft(question):
    answer = LLMOp.of(
        resource="drafter", prompt={"system": "Be brief.", "user": "{question}"}, question=question
    )
    START >> answer >> END


async def test_an_llmop_in_a_graph_runs_on_the_callers_account(box, tmp_path):
    path = tmp_path / "resources.yaml"
    path.write_text(RESOURCES)
    saved = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(path))
    try:
        sign_in(box, "lan", "lan@x.test")
        with claude_code.use_account("lan"):
            out = await Operon(claude_code_draft, params={"question": None}).run({"question": "hi"})
    finally:
        ResourceHub._instance = saved
    assert not out.get("$errors"), out
    answer = json.loads(out["content"])
    assert (
        answer["who"] == "lan@x.test"
        and answer["prompt"] == "hi"
        and answer["system"] == "Be brief."
    )
    assert out["usage"]["prompt_tokens"] == 115
    assert out.get("cost_usd") is None  # the notional cost is not spend


def test_the_cli_says_who_a_call_would_run_as(box, capsys):
    from operonx.cli import claude as cli

    assert cli.main(["status", "--account", "lan"]) == 1
    assert "not signed in" in capsys.readouterr().out
    sign_in(box)
    assert cli.main(["status", "--account", "lan"]) == 0
    assert "the shared sign-in (shared@x.test)" in capsys.readouterr().out
    assert cli.main(["logout"]) == 0 and cli.main(["status"]) == 1
    assert cli.main(["status", "--account", "../x"]) == 2


def test_the_cli_signs_in_by_link_and_code(box, capsys, monkeypatch):
    from operonx.cli import claude as cli

    monkeypatch.setattr(cli.getpass, "getpass", lambda _: "good-lan@x.test")
    assert cli.main(["login", "--account", "lan"]) == 0
    out = capsys.readouterr().out
    assert "https://claude.example/oauth?state=abc123" in out and "Signed in as lan@x.test" in out
    assert "good-lan" not in out
