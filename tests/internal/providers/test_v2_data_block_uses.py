"""Real uses of the step 5b blocks, written twice: the 1.57 way and with the block.

Copies of the shapes, never the projects (``V2_BLOCK_CONTRACTS.md`` §10, point 4); what
the projects reach outside is a stand-in:

* ``cache``: mr-finance's MSN key (``src/prices/sources.py``, ``msn_key``): a key fetched
  from MSN's public configuration and kept for a day, ``fresh=True`` to fetch it again.
"""

from __future__ import annotations

import textwrap
import time
from typing import Any, Dict, List

import pytest

from operonx import END, START, ExecOp, graph, op, transform
from operonx.core.ops import if_
from operonx.providers.ops.cache import CacheOp

pytestmark = pytest.mark.unit


async def _run(g, errors="raise", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


@pytest.fixture
def hub(tmp_path):
    """A hub with the resources the uses name; ``hub.yaml(text)`` adds to it."""
    from operonx.core.registry import ResourceHub

    before = ResourceHub._instance

    def install(text: str) -> Any:
        path = tmp_path / "resources.yaml"
        path.write_text(textwrap.dedent(text), encoding="utf-8")
        found = ResourceHub.from_yaml(str(path))
        ResourceHub.set_instance(found)
        return found

    try:
        yield install
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


# ─── cache: mr-finance's MSN key ────────────────────────────────────────

MSN_KEY_PATH = ("shared/msn-ns/HoroscopeAnswerCardWC/default", "properties", "horoscopeAnswerServiceClientSettings")  # fmt: skip
FETCHED: List[str] = []  # each fetch of MSN's configuration, the stand-in's record


def msn_config_stand_in() -> Dict[str, Any]:
    """What MSN's configuration answers: the key, under the path the source reads."""
    FETCHED.append("config")
    node: Dict[str, Any] = {"apikey": f"key-{len(FETCHED)}"}
    for k in reversed(MSN_KEY_PATH[1:]):
        node = {k: node}
    return {"configs": {MSN_KEY_PATH[0]: node}}


# The 1.57 way: a module dict with the time the key was fetched.
_msn_key: Dict[str, object] = {}


def msn_key_157(get=msn_config_stand_in, fresh: bool = False) -> str:
    """The anonymous key MSN's own pages use, from its public configuration (kept for a day)."""
    if not fresh and _msn_key.get("key") and time.time() - float(_msn_key["at"]) < 86400:
        return str(_msn_key["key"])
    cfg = get()
    node = cfg["configs"][MSN_KEY_PATH[0]]
    for k in MSN_KEY_PATH[1:]:
        node = node[k]
    _msn_key.update(key=node["apikey"], at=time.time())
    return str(node["apikey"])


# With the block: the key is kept on a cache resource with a day to live; the fetch (an
# `http` block in the project, a stand-in here) runs only when it is not there or asked fresh.


@op
def msn_config() -> dict:
    """Stand-in for ``HttpOp`` on MSN's configuration."""
    return {"config": msn_config_stand_in()}


@transform
def key_of(config: dict) -> dict:
    node = config["configs"][MSN_KEY_PATH[0]]
    for k in MSN_KEY_PATH[1:]:
        node = node[k]
    return {"key": str(node["apikey"])}


@transform
def fetch_needed(hit: bool, fresh: bool = False) -> bool:
    return fresh or not hit


@transform
def the_key(key: str) -> dict:
    return {"key": key}


@graph
def msn_key(fresh: bool):
    """The key from the cache, or fetched and kept for a day."""
    kept = CacheOp.of(resource="cache:prices", verb="get", key="msn:key")
    cfg = msn_config()
    found = key_of(config=cfg["config"])
    keep = CacheOp.of(resource="cache:prices", verb="set", key="msn:key", value=found["key"],
                      ttl=86400)  # fmt: skip
    routed = if_(fetch_needed(hit=kept["hit"], fresh=fresh), cfg).build()
    out = the_key(key=routed.join("key", default=kept["value"]))
    cfg >> found >> keep
    START >> kept >> routed
    out >> END


async def test_mr_finance_msn_key_kept_on_a_cache(hub):
    hub("cache:prices:\n  api_type: memory\n")
    FETCHED.clear()
    _msn_key.clear()
    old = [msn_key_157(), msn_key_157(), msn_key_157(fresh=True), msn_key_157()]
    old_fetches = len(FETCHED)

    FETCHED.clear()
    new = [(await _run(msn_key, fresh=f))["key"] for f in (False, False, True, False)]
    assert new == old == ["key-1", "key-1", "key-2", "key-2"]
    assert len(FETCHED) == old_fetches == 2
    built = msn_key(fresh=False)
    assert [(built._ops[n].kind, built._ops[n].verb) for n in ("kept", "keep")] == [
        ("cache", "get"), ("cache", "set"),
    ]  # fmt: skip
