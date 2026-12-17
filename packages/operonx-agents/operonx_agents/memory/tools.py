"""The memory tools an agent calls: ``recall``, ``remember``, ``forget``.

The owner is never an argument: ``owner(ctx)`` reads it from the run (its
``deps``, typically the signed-in person), so a model cannot ask for
someone else's items. ``check(text)`` is the application's rule on what may
be kept (no amounts, no account numbers…): it returns why not, or ``None``.
``remember`` and ``forget`` read their effect back (``verify``); with
``confirm=True`` they wait for the person's approval first.

The tools call the memory's operations (:class:`~operonx_agents.memory.store.Memory`) in a
worker thread, on the store's own handle.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Dict, Iterable, List, Optional

from operonx_agents.memory.store import Memory, kinds_text
from operonx_agents.run.context import RunContext
from operonx_agents.tools.tool import Tool, tool

__all__ = ["memory_tools"]


def memory_tools(
    memory: Memory,
    *,
    owner: Callable[[RunContext], str],
    kinds: Optional[Iterable[str]] = None,
    max_chars: int = 200,
    check: Optional[Callable[[str], Optional[str]]] = None,
    expires: Optional[Callable[[str], Optional[float]]] = None,
    confirm: bool = False,
    limit: int = 15,
) -> List[Tool]:
    """``[recall, remember, forget]`` over ``memory`` for the run's owner.

    Args:
        memory: The memory, ``Memory(...)``.
        owner: The owner of the run, from its context.
        kinds: The kinds the model may keep; the memory's when None. One the memory does
            not have is refused here.
        max_chars: The longest text kept.
        check: Why a text may not be kept, or ``None``.
        expires: When an item of a kind expires (a time), or ``None`` for never.
        confirm: Writes wait for the person's approval.
        limit: The most items ``recall`` returns.
    """
    if not isinstance(memory, Memory):
        raise TypeError(f"memory_tools takes a Memory(...), got {memory!r}")
    kinds = memory.kinds if kinds is None else tuple(kinds)
    stray = [k for k in kinds if k not in memory.kinds]
    if stray:
        raise ValueError(f"memory_tools: {memory.name} has no kind {', '.join(stray)}")
    approval = "always" if confirm else "never"

    async def one(ctx: RunContext, item_id: str) -> Optional[Dict[str, Any]]:
        got = await asyncio.to_thread(memory.recall, owner=owner(ctx), key=item_id)
        return got["items"][0] if got["items"] else None

    @tool(readonly=True)
    async def recall(ctx: RunContext, query: str = "") -> List[Dict[str, Any]]:
        """What is remembered about the person: their active items (kind, text, id),
        those matching the query first; an empty query lists them."""
        got = await asyncio.to_thread(memory.recall, owner=owner(ctx), query=query, limit=limit)
        return [{"id": i["id"], "kind": i["kind"], "text": i["text"]} for i in got["items"]]

    async def remembered(ctx: RunContext, args: Dict[str, Any], result: Any):
        item = await one(ctx, result.get("id", "")) if isinstance(result, dict) else None
        return True if item is not None else "the item is not in the store"

    async def remember(ctx: RunContext, kind: str, text: str) -> Dict[str, Any]:
        if kind not in kinds:
            raise ValueError(f"kind must be one of {', '.join(kinds)}")
        text = " ".join(str(text or "").split())
        if len(text) > max_chars:
            raise ValueError(f"the text is {len(text)} characters; keep it under {max_chars}")
        why = check(text) if check else None
        if why:
            raise ValueError(f"not kept: {why}")
        item = {
            "kind": kind,
            "text": text,
            "source": {"run": ctx.run_id, "session": ctx.session_id},
            "expires": expires(kind) if expires else None,
        }
        got = await asyncio.to_thread(memory.keep, owner=owner(ctx), item=item)
        kept = got["item"]
        return {"id": kept["id"], "kind": kept["kind"], "text": kept["text"]}

    remember.__doc__ = (
        "Keep one short thing about the person for later conversations, only when\n"
        f"        they ask to be remembered: kind is {kinds_text(kinds)}; text is one\n"
        "        sentence."
    )
    remember = tool(approval=approval, idempotent=False, verify=remembered)(remember)

    async def forgotten(ctx: RunContext, args: Dict[str, Any], result: Any):
        return (
            True
            if await one(ctx, args.get("item_id", "")) is None
            else "the item is still there"
        )

    @tool(
        approval=approval, idempotent=True, verify=forgotten
    )  # not ``destructive``: ``confirm`` decides
    async def forget(ctx: RunContext, item_id: str) -> str:
        """Delete one remembered item (its id from recall), when the person asks to forget it."""
        got = await asyncio.to_thread(memory.forget, owner=owner(ctx), key=item_id)
        if not got["done"]:
            raise ValueError("no such item")
        return "forgotten"

    return [recall, remember, forget]
