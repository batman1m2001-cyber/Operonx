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
from typing import Any, Collection, Dict, List, Optional, Sequence, Tuple

__all__ = ["read_reply", "reply_format", "reply_schema", "tools_block"]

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


def reply_format(
    definitions: Sequence[Dict[str, Any]],
    output: Optional[Dict[str, Any]] = None,
    *,
    final_only: bool = False,
) -> Dict[str, Any]:
    """The ``response_format`` carrying :func:`reply_schema` (as ``probe``
    measured it: named ``reply``, strict)."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "reply",
            "schema": reply_schema(definitions, output, final_only=final_only),
            "strict": True,
        },
    }


def read_reply(
    content: str, names: Collection[str]
) -> Tuple[Optional[Tuple[str, Dict[str, Any]]], Any, Optional[str]]:
    """Read one reply: ``((tool, args), None, None)`` for a call,
    ``(None, final, None)`` for the answer, ``(None, None, why)`` when it is
    neither (re-asked, D9). ``names``: the tools this turn offered."""
    try:
        obj = json.loads((content or "").strip())
    except ValueError:
        return None, None, "the reply is not a JSON object"
    if not isinstance(obj, dict):
        return None, None, "the reply is not a JSON object"
    if "tool" in obj:
        name, args = obj.get("tool"), obj.get("args")
        if name not in names:
            known = ", ".join(sorted(names)) or "none this turn"
            return None, None, f"there is no tool {name!r} (tools: {known})"
        if not isinstance(args, dict):
            return None, None, f'the "args" of {name!r} are not a JSON object'
        return (name, args), None, None
    if "final" in obj:
        return None, obj["final"], None
    return None, None, 'the reply has neither "tool" nor "final"'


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
