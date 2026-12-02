"""``schema_tools``: the reply schema and the Tools block (SCHEMA_TOOLS_PLAN D5/D7)."""

from __future__ import annotations

from operonx_agents.model.schema_tools import reply_schema, tools_block

WEATHER = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Current weather for a city.",
        "parameters": {
            "type": "object",
            "properties": {"unit": {"enum": ["c", "f"]}, "city": {"type": "string"}},
            "required": ["city"],
        },
    },
}
SEARCH = {"type": "function", "function": {"name": "search", "parameters": None}}


def test_one_branch_per_tool_then_final():
    s = reply_schema([WEATHER, SEARCH])
    tool_branches, final = s["anyOf"][:-1], s["anyOf"][-1]
    assert [b["properties"]["tool"] for b in tool_branches] == [
        {"const": "get_weather"},
        {"const": "search"},
    ]
    assert tool_branches[0]["properties"]["args"] is WEATHER["function"]["parameters"]
    assert tool_branches[1]["properties"]["args"] == {"type": "object", "properties": {}}
    assert final["properties"]["final"] == {"type": "string"}
    assert all(b["additionalProperties"] is False for b in s["anyOf"])


def test_final_takes_the_output_schema():
    out = {"type": "object", "properties": {"intent": {"type": "string"}}}
    assert reply_schema([WEATHER], out)["anyOf"][-1]["properties"]["final"] is out


def test_last_turn_and_no_tools_are_final_only():
    assert "anyOf" not in reply_schema([WEATHER], final_only=True)
    assert reply_schema([])["required"] == ["final"]


def test_tools_block_is_deterministic_and_lists_every_tool():
    block = tools_block([WEATHER, SEARCH])
    assert block == tools_block([WEATHER, SEARCH])
    assert "- get_weather: Current weather for a city." in block
    assert "- search\n" in block
    # sorted keys: byte-stable whatever order the schema was written in
    assert '"properties":{"city":{"type":"string"},"unit":{"enum":["c","f"]}}' in block
