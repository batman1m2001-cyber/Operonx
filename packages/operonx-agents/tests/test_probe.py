"""``probe``'s verdicts from the A0 measurements (``docs/AGENTS_V2_PLAN.md``
§2c, recorded by the spike): ``inhouse`` declares ``native``,
``qwen3.7-plus`` ``tool``, and the dead ``qwen-turbo`` nothing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from operonx_agents.probe import ProbeReport, requests_for, summarize, union_reply_ok

A0 = json.loads(Path(__file__).with_name("fixtures").joinpath("probe_a0.json").read_text())


def verdict(name: str) -> ProbeReport:
    raw = dict(A0[name])
    model = raw.pop("model", name)
    return summarize(ProbeReport(resource=name, model=model, results=raw))


def test_inhouse_is_native():
    r = verdict("inhouse")
    assert r.declare == "native"
    assert r.json_schema.startswith("enforced")
    assert r.forced_tool.startswith("unsupported") and "--tool-call-parser" in r.forced_tool
    assert r.logprobs == "returned"


def test_qwen37_plus_is_tool():
    r = verdict("qwen3.7-plus")
    assert r.declare == "tool"
    assert "silently ignored" in r.json_schema
    assert r.forced_tool.startswith("forced, but arguments not schema-checked")
    assert r.logprobs == "returned"


def test_qwen_turbo_is_unavailable():
    r = verdict("qwen-turbo")
    assert r.declare is None
    assert "no vendors found" in r.json_schema


def test_the_controls_are_built_to_fail():
    reqs = requests_for("m")
    assert reqs["bad-schema"]["response_format"]["json_schema"]["schema"] == {
        "type": "no-such-type"
    }
    assert reqs["bad-tool"]["tool_choice"]["function"]["name"] not in {
        t["function"]["name"] for t in reqs["bad-tool"]["tools"]
    }


@pytest.mark.parametrize(
    "kind", ["plain", "schema", "tool", "bad-schema", "bad-tool", "api-tool", "schema-union"]
)
def test_every_request_targets_the_model(kind):
    assert requests_for("gemma")[kind]["model"] == "gemma"


# --- tool_calling: the T0 measurements (docs/SCHEMA_TOOLS_PLAN.md D11) ----------------

T0 = json.loads(Path(__file__).with_name("fixtures").joinpath("probe_t0.json").read_text())


def measured(name: str, **override) -> ProbeReport:
    raw = {**T0[name], **override}
    model = raw.pop("model", name)
    return summarize(ProbeReport(resource=name, model=model, results=raw))


def test_inhouse_carries_tools_in_the_schema():
    r = measured("inhouse")
    assert (r.declare, r.declare_tools) == ("native", "schema")
    assert "--tool-call-parser" in r.tool_calls and "union is honoured" in r.tool_calls


def test_qwen37_plus_has_api_tools():
    r = measured("qwen3.7-plus")
    assert (r.declare, r.declare_tools) == ("tool", "api")


def test_api_needs_a_call_back_not_only_a_200():
    """tools= accepted but the model never calls, forced or not: not api."""
    silent = {"status": 200, "tool_call": {"name": None, "arguments": ""}, "ok": False}
    r = measured("qwen3.7-plus", **{"api-tool": silent, "tool": silent})
    assert r.declare_tools == "none"  # and json_schema is not enforced there
    assert "no call ever comes back" in r.tool_calls


def test_an_auto_choice_without_a_call_still_counts_when_forcing_works():
    silent = {"status": 200, "tool_call": {"name": None, "arguments": ""}, "ok": False}
    assert measured("qwen3.7-plus", **{"api-tool": silent}).declare_tools == "api"


def test_union_not_honoured_means_none():
    escaped = {"status": 200, "content": '{"tool": "delete_everything"}', "ok": False}
    r = measured("inhouse", **{"schema-union": escaped})
    assert r.declare_tools == "none" and "not honoured" in r.tool_calls


def test_schema_needs_an_enforced_json_schema():
    ignored = {"status": 200, "content": "{}", "ok": False}
    r = measured("inhouse", **{"bad-schema": ignored})
    assert r.declare == "prompted" and r.declare_tools == "none"


def test_older_measurements_say_not_measured():
    r = verdict("inhouse")
    assert r.declare_tools is None and r.tool_calls == "not measured"


def test_unavailable_endpoint_declares_nothing():
    r = measured("inhouse", plain={"status": None, "error": "ConnectError", "ok": False})
    assert r.declare is None and r.declare_tools is None


@pytest.mark.parametrize(
    "content,ok",
    [
        ('{"tool": "classify", "args": {"intent": "agree"}}', True),
        ('{"tool": "escalate", "args": {"reason": "angry"}}', True),
        ('{"final": {"intent": "busy"}}', True),
        ('{"tool": "delete_everything", "args": {"x": 1}}', False),
        ('{"tool": "classify", "args": {"intent": "banana"}}', False),
        ('{"tool": "classify", "args": {"intent": "agree", "x": 1}}', False),
        ('{"final": "agree"}', False),
        ("not json", False),
        ("[]", False),
    ],
)
def test_union_reply_ok(content, ok):
    assert union_reply_ok(content) is ok


def test_the_union_request_lists_tools_and_constrains_the_reply():
    req = requests_for("m")["schema-union"]
    assert "tools" not in req and "tool_choice" not in req
    assert "- classify:" in req["messages"][0]["content"]
    branches = req["response_format"]["json_schema"]["schema"]["anyOf"]
    assert [b["properties"].get("tool", {}).get("const") for b in branches] == [
        "classify",
        "escalate",
        None,
    ]
