"""Real uses of the step 5 blocks, written twice: the 1.57 way and with the block.

Copies of the shapes, never the projects (``V2_BLOCK_CONTRACTS.md`` §10, point 4):

* ``store``: mr-finance's ledger (``src/ledger/store.py``): the read ``transactions`` and
  the write ``change``, on a real sqlite file. The purposes (``purpose.py``) are left out:
  they are the project's own rules, not the store's shape.
* ``http``: mr-finance's Binance account call (``src/connectors/binance.py``,
  ``Binance.balances``' first request), against a local server that answers as Binance does.
* ``llm`` + ``check``: qc-snatcher's card_number case (``src/cases/card_number``), with a
  scripted model in place of the real one.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Any, Dict, Iterable, List, Optional

import pytest

from operonx import END, START, ExecOp, Store, graph

pytestmark = pytest.mark.unit


async def _run(g, errors="raise", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


# ─── store: mr-finance's ledger ─────────────────────────────────────────

SCHEMA = """
create table if not exists accounts (
  id text primary key, name text not null, kind text not null, owner text not null,
  currency text not null default 'VND', note text);
create table if not exists assets (
  id text primary key, name text not null, class text not null, unit text not null default '',
  series text, quote text not null default 'VND');
create table if not exists transactions (
  id integer primary key autoincrement, date text not null, type text not null, account_id text not null,
  asset_id text not null, qty real not null default 0, price real, amount real, fee real not null default 0,
  tax real not null default 0, counter_id text, note text, batch text, created real not null);
create index if not exists transactions_date on transactions (date);
create table if not exists synced (ref text primary key, tx_id integer, at integer not null);
create table if not exists proofs (
  id integer primary key autoincrement, tx_id integer not null, kind text not null, ref text, file text, text text,
  at real not null);
create table if not exists held (ref text primary key, change text not null, at real not null);
"""
PROOF_FIELDS = ("kind", "ref", "file", "text")
TX_FIELDS = ("date", "type", "account_id", "asset_id", "qty", "price", "amount", "fee", "tax", "counter_id", "note")
_ZERO = {"qty": 0, "fee": 0, "tax": 0}


def _values(r: Dict[str, Any]) -> List[Any]:
    return [_ZERO.get(f) if r.get(f) is None else r.get(f) for f in TX_FIELDS]


# The 1.57 way: a Store that only marks; each public function opens its own connection.

LEDGER_157 = Store("t5a_ledger_157", "What we own and every change to it.")
STATE: Dict[str, Any] = {}


@contextmanager
def _db():
    import sqlite3

    con = sqlite3.connect(STATE["path"], timeout=30)
    con.row_factory = sqlite3.Row
    try:
        con.executescript(SCHEMA)
        yield con
        con.commit()
    finally:
        con.close()


@LEDGER_157.writes
def _put_accounts_157(con, rows: Iterable[Dict[str, Any]]) -> None:
    con.executemany(
        "insert or replace into accounts (id, name, kind, owner, currency, note) values (?, ?, ?, ?, ?, ?)",
        [(r["id"], r["name"], r["kind"], r["owner"], r.get("currency") or "VND", r.get("note")) for r in rows],
    )


@LEDGER_157.writes
def _put_assets_157(con, rows: Iterable[Dict[str, Any]]) -> None:
    con.executemany(
        "insert or replace into assets (id, name, class, unit, series, quote) values (?, ?, ?, ?, ?, ?)",
        [(r["id"], r["name"], r["class"], r.get("unit") or "", r.get("series"), r.get("quote") or "VND") for r in rows],
    )


@LEDGER_157.writes
def _add_157(con, rows: Iterable[Dict[str, Any]], batch: Optional[str]) -> List[int]:
    now, ids = time.time(), []
    for r in rows:
        cur = con.execute(
            f"insert into transactions ({', '.join(TX_FIELDS)}, batch, created) "
            f"values ({', '.join('?' * len(TX_FIELDS))}, ?, ?)",
            _values(r) + [batch, now],
        )
        ids.append(cur.lastrowid)
        if r.get("proof"):
            con.execute("insert into proofs (tx_id, kind, ref, file, text, at) values (?, ?, ?, ?, ?, ?)",
                        (cur.lastrowid, *[r["proof"].get(f) for f in PROOF_FIELDS], now))
        if r.get("ref"):
            con.execute("insert or replace into synced values (?, ?, ?)", (r["ref"], cur.lastrowid, int(r["at"])))
    return ids


@LEDGER_157.writes
def _remove_157(con, ids: Iterable[int]) -> int:
    ids = [(int(i),) for i in ids]
    con.executemany("delete from proofs where tx_id = ?", ids)
    return sum(con.execute("delete from transactions where id = ?", i).rowcount for i in ids)


@LEDGER_157.reads
def transactions_157(until: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every transaction (up to the day ``until``), oldest first."""
    q, args = "select * from transactions", []
    if until:
        q += " where date <= ?"
        args.append(until)
    with _db() as con:
        return [dict(r) for r in con.execute(q + " order by date, id", args)]


@LEDGER_157.writes
def change_157(accounts: Iterable[Dict[str, Any]] = (), assets: Iterable[Dict[str, Any]] = (),
               removed: Iterable[int] = (), edited: Optional[Dict[int, Dict[str, Any]]] = None,
               added: Iterable[Dict[str, Any]] = (), unheld: Iterable[str] = (),
               batch: Optional[str] = None) -> List[int]:
    """Accounts and assets set, transactions removed, changed in place and added, held rows answered; in one
    database transaction. The ids added."""
    with _db() as con:
        _put_accounts_157(con, accounts)
        _put_assets_157(con, assets)
        _remove_157(con, removed)
        con.executemany(f"update transactions set {', '.join(f + ' = ?' for f in TX_FIELDS)} where id = ?",
                        [_values(r) + [int(i)] for i, r in (edited or {}).items()])
        con.executemany("delete from held where ref = ?", [(r,) for r in unheld])
        return _add_157(con, added, batch)


# With the block: the store names its resource and tables; each operation takes the handle.

LEDGER = Store("t5a_ledger", "What we own and every change to it.", resource="store:ledger",
               tables=["accounts", "assets", "transactions", "synced", "proofs", "held"])  # fmt: skip


@LEDGER.writes(idempotent=True)
def _ready(db) -> None:
    """The tables, made if they are not there."""
    db.executescript(SCHEMA)


@LEDGER.writes
def _put_accounts(db, rows: Iterable[Dict[str, Any]]) -> None:
    db.executemany(
        "insert or replace into accounts (id, name, kind, owner, currency, note) values (?, ?, ?, ?, ?, ?)",
        [(r["id"], r["name"], r["kind"], r["owner"], r.get("currency") or "VND", r.get("note")) for r in rows],
    )


@LEDGER.writes
def _put_assets(db, rows: Iterable[Dict[str, Any]]) -> None:
    db.executemany(
        "insert or replace into assets (id, name, class, unit, series, quote) values (?, ?, ?, ?, ?, ?)",
        [(r["id"], r["name"], r["class"], r.get("unit") or "", r.get("series"), r.get("quote") or "VND") for r in rows],
    )


@LEDGER.writes
def _add(db, rows: Iterable[Dict[str, Any]], batch: Optional[str]) -> List[int]:
    now, ids = time.time(), []
    for r in rows:
        cur = db.execute(
            f"insert into transactions ({', '.join(TX_FIELDS)}, batch, created) "
            f"values ({', '.join('?' * len(TX_FIELDS))}, ?, ?)",
            _values(r) + [batch, now],
        )
        ids.append(cur.lastrowid)
        if r.get("proof"):
            db.execute("insert into proofs (tx_id, kind, ref, file, text, at) values (?, ?, ?, ?, ?, ?)",
                       (cur.lastrowid, *[r["proof"].get(f) for f in PROOF_FIELDS], now))
        if r.get("ref"):
            db.execute("insert or replace into synced values (?, ?, ?)", (r["ref"], cur.lastrowid, int(r["at"])))
    return ids


@LEDGER.writes
def _remove(db, ids: Iterable[int]) -> int:
    ids = [(int(i),) for i in ids]
    db.executemany("delete from proofs where tx_id = ?", ids)
    return sum(db.execute("delete from transactions where id = ?", i).rowcount for i in ids)


@LEDGER.reads
def transactions(db, until: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every transaction (up to the day ``until``), oldest first."""
    q, args = "select * from transactions", []
    if until:
        q += " where date <= ?"
        args.append(until)
    return [dict(r) for r in db.execute(q + " order by date, id", args)]


@LEDGER.writes
def change(db, accounts: Iterable[Dict[str, Any]] = (), assets: Iterable[Dict[str, Any]] = (),
           removed: Iterable[int] = (), edited: Optional[Dict[int, Dict[str, Any]]] = None,
           added: Iterable[Dict[str, Any]] = (), unheld: Iterable[str] = (),
           batch: Optional[str] = None) -> List[int]:
    """Accounts and assets set, transactions removed, changed in place and added, held rows answered; in one
    database transaction: all of it is kept or none. The ids added."""
    _ready(db)  # the other operations of the store, on this handle: one transaction
    _put_accounts(db, accounts)
    _put_assets(db, assets)
    _remove(db, removed)
    db.executemany(f"update transactions set {', '.join(f + ' = ?' for f in TX_FIELDS)} where id = ?",
                   [_values(r) + [int(i)] for i, r in (edited or {}).items()])
    db.executemany("delete from held where ref = ?", [(r,) for r in unheld])
    return _add(db, added, batch)


@graph
def keep_ledger(first: dict, second: dict, until: str):
    """mr-finance's ``ledger_apply`` then ``ledger`` (book), as two store nodes."""
    made = change(accounts=first["accounts"], assets=first["assets"], added=first["added"], batch="b1")
    fixed = change(removed=second["removed"], edited=second["edited"], added=second["added"])
    book = transactions(until=until)
    START >> made >> fixed >> book >> END


FIRST = {
    "accounts": [{"id": "vcb", "name": "Vietcombank", "kind": "bank", "owner": "an"}],
    "assets": [{"id": "BTC", "name": "Bitcoin", "class": "crypto", "quote": "USD"}],
    "added": [
        {"date": "2026-11-02", "type": "deposit", "account_id": "vcb", "asset_id": "VND", "qty": 5e6,
         "proof": {"kind": "statement", "text": "salary"}},
        {"date": "2026-11-05", "type": "buy", "account_id": "vcb", "asset_id": "BTC", "qty": 0.01, "price": 2.5e9,
         "ref": "binance:trade:BTCUSDT:42", "at": 1762300000000},
        {"date": "2026-12-01", "type": "withdraw", "account_id": "vcb", "asset_id": "VND", "qty": 1e6},
    ],
}  # fmt: skip
SECOND = {
    "removed": [3],
    "edited": {1: {"date": "2026-11-01", "type": "deposit", "account_id": "vcb", "asset_id": "VND", "qty": 6e6}},
    "added": [{"date": "2026-11-20", "type": "fee", "account_id": "vcb", "asset_id": "VND", "qty": 22000}],
}  # fmt: skip


@pytest.fixture
def ledger_hub(tmp_path):
    from operonx.core.registry import ResourceHub

    (tmp_path / "resources.yaml").write_text(
        f"store:ledger:\n  api_type: sqlite\n  path: {(tmp_path / 'v2' / 'state.db').as_posix()}\n",
        encoding="utf-8",
    )
    STATE["path"] = tmp_path / "state_157.db"
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:
        yield tmp_path
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


def _book(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{k: v for k, v in r.items() if k != "created"} for r in rows]


async def test_mr_finance_ledger_change_and_transactions_as_store_nodes(ledger_hub):
    # 1.57: functions called by hand, each with its own connection
    change_157(accounts=FIRST["accounts"], assets=FIRST["assets"], added=FIRST["added"], batch="b1")
    change_157(removed=SECOND["removed"], edited=SECOND["edited"], added=SECOND["added"])
    old = transactions_157(until="2026-11-30")

    # with the block: one graph, three store nodes on store:ledger
    built = keep_ledger(first=FIRST, second=SECOND, until="2026-11-30")
    assert [(n.kind, n.verb) for n in (built._ops[k] for k in ("made", "fixed", "book"))] == [
        ("store", "write"), ("store", "write"), ("store", "read"),
    ]  # fmt: skip
    out = await _run(keep_ledger, first=FIRST, second=SECOND, until="2026-11-30")
    assert _book(out["value"]) == _book(old)
    assert [(r["id"], r["date"], r["type"], r["qty"]) for r in out["value"]] == [
        (1, "2026-11-01", "deposit", 6e6),
        (2, "2026-11-05", "buy", 0.01),
        (4, "2026-11-20", "fee", 22000),
    ]


async def test_mr_finance_change_keeps_all_or_nothing(ledger_hub):
    change(accounts=FIRST["accounts"], added=FIRST["added"][:1])
    bad = {"date": "2026-11-09", "type": "buy", "account_id": "vcb", "asset_id": "BTC", "qty": None,
           "ref": "binance:trade:BTCUSDT:43"}  # no `at`: the synced row cannot be written  # fmt: skip
    with pytest.raises(KeyError):
        change(added=[FIRST["added"][2], bad])
    assert [r["id"] for r in transactions()] == [1]  # the first of the two rows was not kept either
