"""Real uses of the step 5b blocks, written twice: the 1.57 way and with the block.

Copies of the shapes, never the projects (``V2_BLOCK_CONTRACTS.md`` §10, point 4); what
the projects reach outside is a stand-in:

* ``cache``: mr-finance's MSN key (``src/prices/sources.py``, ``msn_key``): a key fetched
  from MSN's public configuration and kept for a day, ``fresh=True`` to fetch it again.
* ``blob``: mr-finance's evidence files (``src/ledger/evidence.py``, ``keep`` and ``path``): a
  proof kept once under the hash of its bytes, read back by a name that must be one.
"""

from __future__ import annotations

import hashlib
import re
import textwrap
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from operonx import END, START, ExecOp, check, graph, op, transform
from operonx.core.ops import if_
from operonx.providers.ops.blob import BlobOp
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


# ─── blob: mr-finance's evidence files ──────────────────────────────────

NAME = re.compile(r"[0-9a-f]{64}\.[a-z0-9]{1,5}")
PROOFS: Dict[str, Path] = {}  # the 1.57 folder, set by the test


# The 1.57 way: open() on a folder the module knows.
def folder() -> Path:
    return PROOFS["folder"]


def keep_157(raw: bytes, ext: str) -> str:
    """A file kept as evidence; its name."""
    name = f"{hashlib.sha256(raw).hexdigest()}.{ext.lower()}"
    path = folder() / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    return name


def path_157(name: str) -> Optional[Path]:
    """A kept file, by its name; None for a name that is not one."""
    p = folder() / str(name or "")
    return p if NAME.fullmatch(str(name or "")) and p.is_file() else None


# With the block: the folder is the resource blob:proofs; naming is a transform, the rule on
# a name a check, and the bytes go through `blob` nodes.


@transform
def proof_name(raw: bytes, ext: str) -> dict:
    return {"key": f"{hashlib.sha256(raw).hexdigest()}.{ext.lower()}"}


@check
def a_proof_name(name: str = None) -> bool:
    """A name `keep` gives: the hash of the bytes and an extension."""
    return bool(NAME.fullmatch(str(name or "")))


@graph
def keep_proof(raw: bytes, ext: str):
    """A file kept as evidence; its ref (its name is the ref's key)."""
    name = proof_name(raw=raw, ext=ext)
    kept = BlobOp.of(resource="blob:proofs", verb="put", key=name["key"], data=raw)
    START >> name >> kept >> END


@transform
def the_bytes(data: bytes = None) -> dict:
    return {"data": data}


@graph
def proof(name: str):
    """A kept file's bytes, by its name; None for a name that is not one."""
    named = a_proof_name(name=name)
    got = BlobOp.of(resource="blob:proofs", verb="get", key=name)
    routed = if_(named["ok"], got).build()
    out = the_bytes(data=routed.join("data", default=None))
    START >> named >> routed
    out >> END


async def test_mr_finance_evidence_kept_in_a_blob(hub, tmp_path):
    PROOFS["folder"] = tmp_path / "proofs_157"
    hub(f"blob:proofs:\n  api_type: local\n  root: {(tmp_path / 'proofs').as_posix()}\n")
    photo, statement = b"\xff\xd8\xff a photo", b"%PDF-1.4 a statement"

    old = [keep_157(photo, "JPG"), keep_157(statement, "pdf"), keep_157(photo, "jpg")]
    new = [(await _run(keep_proof, raw=r, ext=e))["ref"] for r, e in
           ((photo, "JPG"), (statement, "pdf"), (photo, "jpg"))]  # fmt: skip
    assert [r["key"] for r in new] == old
    assert [(r["size"], r["type"]) for r in new] == [
        (len(photo), "image/jpeg"), (len(statement), "application/pdf"), (len(photo), "image/jpeg"),
    ]  # fmt: skip
    # the same file sent twice is kept once, in both
    assert sorted(p.name for p in (tmp_path / "proofs").iterdir()) == sorted(
        p.name for p in PROOFS["folder"].iterdir()
    ) == sorted(set(old))  # fmt: skip

    for name in (old[0], old[1], "../" + old[0], "", "notes.txt"):
        before = path_157(name)
        after = (await _run(proof, name=name))["data"]
        assert after == (before.read_bytes() if before is not None else None), name
    # a name that is one, of a file that is not kept: None in 1.57, `not_found` with the block
    missing = "a" * 64 + ".jpg"
    out = await _run(proof, errors="record", name=missing)
    assert path_157(missing) is None and out.get("data") is None
    assert [e["failed"] for e in out["$errors"].values()] == ["not_found"]
