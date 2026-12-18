"""Real uses of the step 5b blocks, written twice: the 1.57 way and with the block.

Copies of the shapes, never the projects (``V2_BLOCK_CONTRACTS.md`` §10, point 4); what
the projects reach outside is a stand-in:

* ``cache``: mr-finance's MSN key (``src/prices/sources.py``, ``msn_key``): a key fetched
  from MSN's public configuration and kept for a day, ``fresh=True`` to fetch it again.
* ``blob``: mr-finance's evidence files (``src/ledger/evidence.py``, ``keep`` and ``path``): a
  proof kept once under the hash of its bytes, read back by a name that must be one.
* ``queue``: mr-finance's inbox (``src/inbox/store.py`` ``keep`` / ``unread``,
  ``src/inbox/ops.py`` ``receive`` / ``retry``): a bank email kept once by its ref, and read
  into the ledger later by whoever takes what is unread. With the block, ``receive``
  publishes and a job drains the queue. Reading an email (``_book.settle``) is a stand-in.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import textwrap
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from operonx import END, PARENT, START, ExecOp, Queue, check, graph, op, transform
from operonx.app import JobOp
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


# ─── queue: mr-finance's inbox ──────────────────────────────────────────

BANKS = {"vib.com.vn": "vib", "mbbank.com.vn": "mb"}


def settle_stand_in(bank: Optional[str], text: str) -> Dict[str, Any]:
    """Stand-in for ``_book.settle``: a known bank's email that says an amount is read."""
    found = re.search(r"(\d[\d,]*) VND", text)
    if bank is None:
        return {"status": "unread", "problem": "no reader for this sender"}
    if not found:
        return {"status": "ignored", "problem": None}
    return {"status": "added", "amount": float(found.group(1).replace(",", ""))}


def bank_of(sender: str) -> Optional[str]:
    domain = sender.rpartition("@")[2].lower()
    return next((b for d, b in BANKS.items() if domain == d or domain.endswith("." + d)), None)


# The 1.57 way: an `inbox` table with a status; `retry` reads what is still unread.
INBOX_DB: Dict[str, Path] = {}


def _db():
    con = sqlite3.connect(INBOX_DB["path"])
    con.row_factory = sqlite3.Row
    con.execute("create table if not exists inbox (ref text primary key, bank text, sender text, "
                "text text, status text not null default 'unread', result text, at real)")  # fmt: skip
    return con


def keep_mail_157(ref: str, bank: Optional[str], sender: str, text: str) -> bool:
    """The email kept as it came; False when that ``ref`` is already kept."""
    with _db() as con:
        cur = con.execute("insert or ignore into inbox (ref, bank, sender, text, at) values (?, ?, ?, ?, ?)",
                          (ref, bank, sender, text, time.time()))  # fmt: skip
        return cur.rowcount == 1


def retry_157() -> Dict[str, Dict[str, Any]]:
    """Every email not read yet, read; what each gave."""
    import json

    with _db() as con:
        rows = list(con.execute("select * from inbox where status = 'unread' order by at, ref"))
    done = {}
    for r in rows:
        done[r["ref"]] = settle_stand_in(r["bank"], r["text"])
        with _db() as con:
            con.execute("update inbox set status = ?, result = ? where ref = ?",
                        (done[r["ref"]]["status"], json.dumps(done[r["ref"]]), r["ref"]))  # fmt: skip
    return done


# With the block: `receive` publishes the email, keyed by its ref (the same email twice is a
# `conflict`, handled: `new` is False); the job `read_inbox` drains the queue, one email for
# each item, and its record holds what each gave.
INBOX = Queue("t5b_inbox", "Bank emails received and not read into the ledger yet.",
              resource="queue:inbox")  # fmt: skip


@transform
def mail_of(ref: str, sender: str, text: str) -> dict:
    return {"mail": {"ref": ref, "bank": bank_of(sender), "sender": sender, "text": text}}


@op
def already_kept() -> dict:
    """The error edge of a publish whose ref is taken: the email was kept before."""
    return {"new": False}


@transform
def kept_now(id: int) -> dict:
    return {"new": True}


@graph
def receive(ref: str, sender: str, text: str):
    """One bank email in: handed to whoever reads the inbox, once by its ref."""
    mail = mail_of(ref=ref, sender=sender, text=text)
    sent = INBOX.publish(message=mail["mail"], key=ref)
    new = kept_now(id=sent["id"])
    seen = already_kept()
    sent.on_error(seen)
    new["new"] >> PARENT["new"]
    seen["new"] >> PARENT["new"]
    START >> mail >> sent >> new >> END
    seen >> END


@op
def settle(mail: dict) -> dict:
    """Stand-in for ``_book.settle``: read one email into the ledger."""
    return {"read": settle_stand_in(mail["bank"], mail["text"])}


@graph
def read_mail(mail: dict):
    s = settle(mail=mail)
    START >> s >> END


MAILS = [
    ("gmail:1", "alerts@vib.com.vn", "Tai khoan -250,000 VND luc 07:02"),
    ("gmail:2", "news@mbbank.com.vn", "Uu dai thang 12"),
    (
        "gmail:1",
        "alerts@vib.com.vn",
        "Tai khoan -250,000 VND luc 07:02",
    ),  # the script sent it again
    ("gmail:3", "someone@example.com", "Chuyen khoan 1,000 VND"),
]


async def test_mr_finance_inbox_handed_over_by_a_queue(hub, tmp_path):
    INBOX_DB["path"] = tmp_path / "inbox_157.db"
    hub("queue:inbox:\n  api_type: memory\n")

    old_new = [keep_mail_157(ref, bank_of(sender), sender, text) for ref, sender, text in MAILS]
    old = retry_157()

    new_new = []
    for ref, sender, text in MAILS:
        out = await _run(receive, ref=ref, sender=sender, text=text)
        new_new.append(out["new"])
    job = JobOp("t5b_read_inbox", graph=read_mail, items=INBOX, input="mail",
                key=lambda mail: mail["ref"], record_dir=tmp_path / "runs")  # fmt: skip
    run = await job.run()

    assert new_new == old_new == [True, True, False, True]
    assert run.status == "ok"
    assert {ref: r["read"] for ref, r in run.results.items()} == old
    assert {k: v["status"] for k, v in old.items()} == {
        "gmail:1": "added", "gmail:2": "ignored", "gmail:3": "unread",
    }  # fmt: skip
    assert (await job.run()).counts["ok"] == 0  # drained: nothing waits
