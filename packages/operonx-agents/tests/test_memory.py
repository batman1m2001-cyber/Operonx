"""Long-term memory as a store the library writes (operonx's ``docs/V2_SYSTEM_PLAN.md`` §17):
``Memory`` on a ``store:`` resource, its three operations on the store's per-resource handle
(one transaction with another store on the file, stacked marks), its options (kinds, id form,
refresh rule, codec), and three tools whose owner comes from the run, never the model."""

from __future__ import annotations

import base64
import sqlite3
import textwrap
import time

import pytest
from operonx import Store
from operonx.core.registry import ResourceHub

from operonx_agents import Approve, InMemoryStateStore, Runner, memory_tools
from operonx_agents.memory import KINDS, Memory, fold
from operonx_agents.testing import FakeHub
from tests.agents import asks as call
from tests.agents import make, says

MEM = Memory("t17_memory", "What the tests remember.", resource="store:t17")
ONG = Memory(
    "t17_ong", "Seven kinds, short ids, a refresh takes the new expiry.", resource="store:t17b",
    kinds=("alias", "habit", "preference", "plan", "constraint", "voice", "context"),
    id_length=12, refresh_expires=True,
)  # fmt: skip
NOTES = Store("t17_notes", "Notes beside the memory.", resource="store:t17", tables=["notes"],
              schema="create table if not exists notes (text text not null);")  # fmt: skip


@NOTES.writes
def note_and_keep(db, text: str, fail: bool = False) -> dict:
    db.execute("insert into notes (text) values (?)", (text,))
    kept = MEM.keep(owner="ann", item={"kind": "fact", "text": text})
    if fail:
        raise RuntimeError("after both writes")
    return {"id": kept["item"]["id"]}


@NOTES.reads
@MEM.reads
def both(db) -> dict:
    notes = [r[0] for r in db.execute("select text from notes")]
    return {"notes": notes, "items": [i["text"] for i in MEM.recall(limit=None)["items"]]}


@pytest.fixture
def files(tmp_path):
    yaml = textwrap.dedent(f"""
        store:t17:
          api_type: sqlite
          path: {(tmp_path / "state.db").as_posix()}
        store:t17b:
          api_type: sqlite
          path: {(tmp_path / "ong.db").as_posix()}
    """)
    (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
    before = ResourceHub._instance
    real = ResourceHub.from_yaml(str(tmp_path / "resources.yaml"))
    ResourceHub.set_instance(real)
    ResourceHub.revision += 1
    try:
        yield real, tmp_path
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


@pytest.fixture
def hub(files):
    """The agents' scripted models over the real stores."""

    def install(**llms):
        fake = FakeHub(under=files[0], **llms)
        ResourceHub.set_instance(fake)
        ResourceHub.revision += 1
        return fake

    yield install


def items(owner=None, memory=MEM):
    return memory.recall(owner=owner, limit=None)["items"]


# ─── the operations ──────────────────────────────────────────────────────


def test_a_read_on_a_new_file_is_empty(files):
    assert MEM.recall(owner="ann")["items"] == [] and MEM.recall()["items"] == []
    assert MEM.tables == ("operonx_agents_memory",) and MEM.kinds == KINDS


def test_keep_gives_the_item_and_the_same_text_twice_is_one_item(files):
    item = {"kind": "preference", "text": "Thích  báo cáo ngắn"}
    item |= {"source": {"conversation": "c1"}, "expires": time.time() + 99}
    a = MEM.keep(owner="ann", item=item)["item"]
    assert len(a["id"]) == 32 and a["owner"] == "ann" and a["text"] == "Thích báo cáo ngắn"
    b = MEM.keep(owner="ann", item={"kind": "preference", "text": "THÍCH BÁO CÁO NGẮN",
                                    "confidence": 0.5, "expires": None})["item"]  # fmt: skip
    assert b["id"] == a["id"] and b["confidence"] == 1.0 and b["updated"] >= a["updated"]
    assert b["expires"] == a["expires"]  # kept by default
    assert b["source"] == {"conversation": "c1"} and len(items("ann")) == 1


def test_short_ids_and_a_refresh_takes_the_new_expiry(files):
    a = ONG.keep(item={"owner": "em", "kind": "context", "text": "Đi Đà Nẵng",
                       "expires": time.time() + 99})["item"]  # fmt: skip
    assert len(a["id"]) == 12 and int(a["id"], 16) >= 0
    b = ONG.keep(owner="em", item={"kind": "context", "text": "đi đà nẵng", "expires": None})[
        "item"
    ]
    assert b["id"] == a["id"] and b["expires"] is None


def test_a_kind_outside_the_memory_is_refused(files):
    with pytest.raises(ValueError, match="one of preference, goal, fact, constraint"):
        MEM.keep(owner="ann", item={"kind": "alias", "text": "x"})
    with pytest.raises(ValueError, match="one of alias"):
        ONG.keep(owner="em", item={"kind": "fact", "text": "x"})
    with pytest.raises(ValueError, match="needs its owner"):
        MEM.keep(item={"kind": "fact", "text": "x"})
    assert items() == []


def test_recall_over_every_owner_or_one_by_key_and_query(files):
    a = MEM.keep(owner="ann", item={"kind": "goal", "text": "Mua nhà năm 2028"})["item"]
    MEM.keep(owner="bob", item={"kind": "goal", "text": "Mua xe"})
    MEM.keep(owner="ann", item={"kind": "fact", "text": "Đã hết hạn", "expires": time.time() - 1})
    assert [i["owner"] for i in items()] == ["bob", "ann"]  # newest first, the expired not given
    assert [i["text"] for i in items("ann")] == ["Mua nhà năm 2028"]
    assert MEM.recall(key=a["id"])["items"][0]["id"] == a["id"]
    assert MEM.recall(owner="bob", key=a["id"])["items"] == []
    assert [i["owner"] for i in MEM.recall(query="mua NHA")["items"]] == ["ann", "bob"]
    assert len(MEM.recall(limit=1)["items"]) == 1


def test_keep_with_a_key_changes_the_item_and_its_owner(files):
    a = MEM.keep(owner="ann", item={"kind": "goal", "text": "Mua nhà"})["item"]
    assert MEM.keep(owner="bob", key=a["id"], item={"text": "x"})["item"] is None  # not bob's
    b = MEM.keep(key=a["id"], item={"owner": "chung", "text": "Mua nhà chung", "confidence": 1})
    assert (b["item"]["id"], b["item"]["owner"], b["item"]["text"]) == (
        a["id"],
        "chung",
        "Mua nhà chung",
    )
    assert items("ann") == [] and [i["owner"] for i in items()] == ["chung"]
    assert MEM.keep(key="nope", item={"text": "x"})["item"] is None


def test_forget_in_a_scope_and_without(files):
    a = MEM.keep(owner="ann", item={"kind": "goal", "text": "Mua nhà"})["item"]
    assert MEM.forget(owner="bob", key=a["id"]) == {"done": False}
    assert MEM.forget(key=a["id"]) == {"done": True}
    assert MEM.forget(key=a["id"]) == {"done": False} and MEM.forget(key=None) == {"done": False}


def test_one_transaction_with_another_store_and_a_stacked_read(files):
    note_and_keep(text="Mua nhà")
    with pytest.raises(RuntimeError):
        note_and_keep(text="Mua xe", fail=True)  # neither the note nor the item is kept
    assert both() == {"notes": ["Mua nhà"], "items": ["Mua nhà"]}


def test_rows_of_the_old_table_are_read_and_written_as_they_are(files):
    path = files[1] / "ong.db"
    con = sqlite3.connect(path)
    con.executescript(
        "create table operonx_agents_memory (id text primary key, owner text not null, kind text "
        "not null, text text not null, source text not null, confidence real not null, created "
        "real not null, updated real not null, expires real);"
        "insert into operonx_agents_memory values ('0123456789ab', 'em', 'alias', 'Thẻ đen', "
        '\'{"said": "told", "refers_to": "tcb_em"}\', 1.0, 1.0, 1.0, null);'
    )
    con.commit()
    con.close()
    (old,) = items(memory=ONG)
    assert old["id"] == "0123456789ab" and old["source"]["refers_to"] == "tcb_em"
    again = ONG.keep(owner="em", item={"kind": "alias", "text": "thẻ ĐEN"})["item"]
    assert again["id"] == "0123456789ab"
    assert ONG.forget(key="0123456789ab") == {"done": True}


def test_a_codec_seals_the_text_at_rest(files):
    class B64:
        def encode(self, text, place):
            return base64.b64encode(f"{place}|{text}".encode()).decode()

        def decode(self, text, place):
            p, _, t = base64.b64decode(text).decode().partition("|")
            assert p == place
            return t

    sealed = Memory("t17_sealed", resource="store:t17b", codec=B64())
    a = sealed.keep(owner="ann", item={"kind": "fact", "text": "Bí mật"})["item"]
    assert (
        sealed.keep(owner="ann", item={"kind": "fact", "text": "bí mật"})["item"]["id"] == a["id"]
    )
    con = sqlite3.connect(files[1] / "ong.db")
    (raw,) = con.execute("select text from operonx_agents_memory").fetchone()
    con.close()
    assert "Bí mật" not in raw and sealed.recall(owner="ann")["items"][0]["text"] == "Bí mật"


def test_the_sql_on_a_postgres_handle_and_any_other_handle_refused():
    from operonx_agents.memory.store import _sql

    Pg = type("Connection", (), {"__module__": "psycopg.connection"})
    assert (
        _sql(Pg(), "select 1 where id = ? and owner = ?") == "select 1 where id = %s and owner = %s"
    )
    with pytest.raises(TypeError, match="sqlite or postgres"):
        _sql(object(), "select 1")


def test_fold():
    assert fold("  Đổ  XĂNG ") == fold("do xang") == "do xang"


def test_the_options_are_checked():
    with pytest.raises(TypeError, match="id_length"):
        Memory("t17_bad", resource="store:t17", id_length=40)
    with pytest.raises(TypeError, match="kinds="):
        Memory("t17_bad", resource="store:t17", kinds="fact")
    with pytest.raises(TypeError, match="store:<name>"):
        Memory("t17_bad", resource="memory:x")


# ─── the tools ───────────────────────────────────────────────────────────


class TestTools:
    def tools(self, memory=MEM, **kw):
        return memory_tools(memory, owner=lambda ctx: ctx.deps, **kw)

    def test_the_tools_as_the_model_sees_them_are_as_before(self):
        recall, remember, forget = self.tools()
        assert [t.name for t in (recall, remember, forget)] == ["recall", "remember", "forget"]
        assert (
            "kind is preference, goal, fact or constraint; text is one" in remember.spec.description
        )
        _, seven, _ = self.tools(ONG)
        assert "kind is alias, habit, preference, plan, constraint, voice or context" in (
            seven.spec.description
        )
        with pytest.raises(ValueError, match="has no kind mood"):
            self.tools(kinds=["fact", "mood"])

    async def test_remember_then_recall_for_the_run_owner_only(self, hub):
        MEM.keep(owner="bob", item={"kind": "goal", "text": "Bí mật của Bob"})
        agent, llm = make(
            hub,
            call(("remember", {"kind": "preference", "text": "Thích báo cáo ngắn"})),
            call(("recall", {"query": ""}), turn=1),
            says("Đã nhớ."),
            tools=self.tools(),
        )
        res = await Runner.run(agent, "Hãy nhớ tôi thích báo cáo ngắn", deps="ann")
        assert res.status == "completed"
        tool_msgs = [m["content"] for m in res.messages if m["role"] == "tool"]
        assert "Verified" in tool_msgs[0] and "Thích báo cáo ngắn" in tool_msgs[1]
        assert "Bob" not in " ".join(tool_msgs)
        (item,) = items("ann")
        assert item["source"]["run"] == res.run_id
        schema = {
            t["function"]["name"]: t["function"]["parameters"] for t in llm.requests[0]["tools"]
        }
        assert all(
            "owner" not in s.get("properties", {}) for s in schema.values()
        )  # never the model's to say

    async def test_the_rules_refuse_and_nothing_is_kept(self, hub):
        no_numbers = lambda t: "an amount" if any(c.isdigit() for c in t) else None  # noqa: E731
        agent, _ = make(
            hub,
            call(("remember", {"kind": "fact", "text": "Có 5 tỷ tiền gửi"})),
            call(("remember", {"kind": "mood", "text": "Vui"}), turn=1),
            call(("remember", {"kind": "fact", "text": "x" * 201}), turn=2),
            says("Không lưu được."),
            tools=self.tools(check=no_numbers),
        )
        res = await Runner.run(agent, "nhớ giúp", deps="ann")
        errors = [m["content"] for m in res.messages if m["role"] == "tool"]
        assert (
            "not kept: an amount" in errors[0]
            and "kind must be one of" in errors[1]
            and "201" in errors[2]
        )
        assert items("ann") == []

    async def test_forget_is_checked_and_scoped(self, hub):
        mine = MEM.keep(owner="ann", item={"kind": "goal", "text": "Mua nhà"})["item"]
        theirs = MEM.keep(owner="bob", item={"kind": "goal", "text": "Mua xe"})["item"]
        agent, _ = make(
            hub,
            call(("forget", {"item_id": theirs["id"]})),
            call(("forget", {"item_id": mine["id"]}), turn=1),
            says("Đã quên."),
            tools=self.tools(),
        )
        res = await Runner.run(agent, "quên đi", deps="ann")
        out = [m["content"] for m in res.messages if m["role"] == "tool"]
        assert "no such item" in out[0] and "Verified" in out[1]
        assert MEM.recall(key=theirs["id"])["items"] and items("ann") == []

    async def test_with_confirm_a_write_waits_for_the_person(self, hub):
        agent, _ = make(
            hub,
            call(("remember", {"kind": "goal", "text": "Nghỉ hưu sớm"})),
            says("Đã nhớ."),
            tools=self.tools(confirm=True),
        )
        runs = InMemoryStateStore()
        res = await Runner.run(agent, "nhớ giúp", deps="ann", store=runs)
        assert res.status == "interrupted" and items("ann") == []
        done = await Runner.resume(
            agent,
            res.run_id,
            store=runs,
            deps="ann",
            approvals={res.interruptions[0].id: Approve()},
        )
        assert done.status == "completed" and [i["text"] for i in items("ann")] == ["Nghỉ hưu sớm"]

    async def test_expiry_by_kind(self, hub):
        agent, _ = make(
            hub,
            call(("remember", {"kind": "fact", "text": "Đang thuê nhà"})),
            says("ok"),
            tools=self.tools(expires=lambda k: time.time() + 180 * 86400 if k == "fact" else None),
        )
        await Runner.run(agent, "nhớ", deps="ann")
        (item,) = items("ann")
        assert 179 * 86400 < item["expires"] - time.time() <= 180 * 86400
