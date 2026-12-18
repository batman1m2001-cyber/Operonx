"""``@STORE.writes(replace=True)``: a store's content replaced as a whole, all or nothing.

Round r2 of the rebuild: to rebuild a store and keep the old one if anything failed, the
agent wrote the new file at a temporary path and swapped it in with ``os.replace``. A
replace empties the store's ``tables=`` in the write's own transaction before the function
writes the new rows; a raise rolls all of it back.
"""

from __future__ import annotations

import sqlite3
import textwrap
from typing import List

import pytest

from operonx import END, START, ExecOp, Store, graph
from operonx.core.registry import ResourceHub

pytestmark = pytest.mark.unit

CORPUS = Store(
    "r2_corpus",
    "Entries, rebuilt as a whole from a file.",
    resource="store:r2",
    tables=["entries", "meta"],
)


@CORPUS.writes(replace=True)
def rebuild(db, rows: List[str], version: str, fail_after: int = -1) -> int:
    """Every entry, and the version they came from; raises after *fail_after* rows."""
    db.execute("create table if not exists entries (text text not null)")
    db.execute("create table if not exists meta (key text primary key, value text)")
    for i, text in enumerate(rows):
        if i == fail_after:
            raise RuntimeError("the model failed halfway")
        db.execute("insert into entries values (?)", (text,))
    db.execute("insert into meta values ('version', ?)", (version,))
    return len(rows)


@CORPUS.writes(replace=True)
async def arebuild(db, rows: List[str]) -> int:
    """The same, async: the async handle."""
    db.execute("create table if not exists entries (text text not null)")
    db.executemany("insert into entries values (?)", [(r,) for r in rows])
    return len(rows)


@CORPUS.reads
def entries(db) -> List[str]:
    return [r["text"] for r in db.execute("select text from entries order by rowid")]


@CORPUS.reads
def version(db) -> str:
    row = db.execute("select value from meta where key = 'version'").fetchone()
    return row["value"] if row else ""


@pytest.fixture
def hub(tmp_path):
    path = (tmp_path / "data" / "corpus.db").as_posix()
    yaml = f"store:r2:\n  api_type: sqlite\n  path: {path}\n  timeout: 0.2\n"
    (tmp_path / "resources.yaml").write_text(textwrap.dedent(yaml), encoding="utf-8")
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:
        yield tmp_path / "data" / "corpus.db"
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


def test_a_replace_on_a_new_file_writes_the_content(hub):
    assert rebuild(rows=["a", "b"], version="v1") == 2
    assert entries() == ["a", "b"] and version() == "v1"


def test_a_replace_drops_what_was_there(hub):
    rebuild(rows=["a", "b"], version="v1")
    rebuild(rows=["c"], version="v2")
    assert entries() == ["c"] and version() == "v2"


def test_a_failed_replace_keeps_the_old_content_whole(hub):
    rebuild(rows=["a", "b"], version="v1")
    with pytest.raises(RuntimeError):
        rebuild(rows=["c", "d", "e"], version="v2", fail_after=2)
    assert entries() == ["a", "b"] and version() == "v1"
    with sqlite3.connect(hub) as con:  # on disk too
        assert con.execute("select count(*) from entries").fetchone()[0] == 2


async def test_in_a_graph_a_replace_is_a_retried_write_node(hub):
    rebuild(rows=["old"], version="v1")

    @graph
    def again(rows):
        r = rebuild(rows=rows, version="v2")
        START >> r >> END

    node = again(rows=["x"])._ops["r"]
    assert node.replace and node.idempotent and not node._retry_off
    assert node.operation["replace"] is True
    out = await ExecOp(again, params={"rows": None}, errors="raise").run(inputs={"rows": ["x"]})
    assert out["value"] == 1 and entries() == ["x"]


async def test_an_async_replace(hub):
    rebuild(rows=["old"], version="v1")
    assert await arebuild(rows=["n1", "n2"]) == 2
    assert entries() == ["n1", "n2"]


def test_a_replace_needs_the_tables_it_empties():
    bare = Store("r2_bare", "No tables named.", resource="store:r2")
    with pytest.raises(TypeError, match="tables="):

        @bare.writes(replace=True)
        def fill(db) -> None: ...


def test_a_replace_is_refused_where_there_is_no_transaction():
    from operonx.stores import _emptier

    class NoTransaction:
        pass

    with pytest.raises(TypeError, match="sqlite and postgres"):
        _emptier(NoTransaction(), "store:cache", "fill", "empty")
