"""Tool calls carried inside a ``json_schema`` (``tool_calling: schema``).

Some endpoints enforce ``response_format: json_schema`` but have no tool
calling (vLLM without ``--tool-call-parser``). On those, a tool call is
the reply itself: the system prompt lists the tools (:func:`tools_block`)
and the reply is constrained to one branch per tool or a final answer
(:func:`reply_schema`)::

    {"tool": "get_weather", "args": {"city": "Hanoi"}}
    {"final": "31 C and raining"}

See ``docs/SCHEMA_TOOLS_PLAN.md`` (D5).
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence

__all__ = ["reply_schema", "tools_block"]

STRING: Dict[str, Any] = {"type": "string"}


def _fn(definition: Dict[str, Any]) -> Dict[str, Any]:
    return definition.get("function", definition)


def _final(output: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "type": "object",
        "properties": {"final": output or STRING},
        "required": ["final"],
        "additionalProperties": False,
    }


def reply_schema(
    definitions: Sequence[Dict[str, Any]],
    output: Optional[Dict[str, Any]] = None,
    *,
    final_only: bool = False,
) -> Dict[str, Any]:
    """The JSON schema of one reply: a call to one of ``definitions``
    (``tools=[...]`` entries) or the final answer.

    Args:
        definitions: The agent's tool definitions, in order.
        output: The final answer's schema; ``None`` means a string.
        final_only: The last budgeted turn: only the final branch.
    """
    final = _final(output)
    if final_only or not definitions:
        return final
    branches: List[Dict[str, Any]] = []
    for d in definitions:
        fn = _fn(d)
        branches.append(
            {
                "type": "object",
                "properties": {
                    "tool": {"const": fn["name"]},
                    "args": fn.get("parameters") or {"type": "object", "properties": {}},
                },
                "required": ["tool", "args"],
                "additionalProperties": False,
            }
        )
    return {"anyOf": [*branches, final]}


def tools_block(definitions: Sequence[Dict[str, Any]]) -> str:
    """The system-prompt section listing the tools. Deterministic (sorted
    JSON keys), so the prompt prefix stays byte-stable across turns."""
    lines = [
        "## Tools",
        'Reply with exactly one JSON object: {"tool": "<name>", "args": {...}} to call a '
        'tool, or {"final": ...} with the answer when you are done.',
    ]
    for d in definitions:
        fn = _fn(d)
        params = json.dumps(
            fn.get("parameters") or {}, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        desc = (fn.get("description") or "").strip()
        lines.append(f"- {fn['name']}: {desc}" if desc else f"- {fn['name']}")
        lines.append(f"  parameters: {params}")
    return "\n".join(lines)
