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

from operonx import (
    END,
    PARENT,
    START,
    ExecOp,
    Outside,
    Store,
    Verdict,
    check,
    graph,
    op,
    transform,
)
from operonx.core.ops import if_
from operonx.providers.ops import LLMOp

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
TX_FIELDS = (
    "date",
    "type",
    "account_id",
    "asset_id",
    "qty",
    "price",
    "amount",
    "fee",
    "tax",
    "counter_id",
    "note",
)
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
        [
            (r["id"], r["name"], r["kind"], r["owner"], r.get("currency") or "VND", r.get("note"))
            for r in rows
        ],
    )


@LEDGER_157.writes
def _put_assets_157(con, rows: Iterable[Dict[str, Any]]) -> None:
    con.executemany(
        "insert or replace into assets (id, name, class, unit, series, quote) values (?, ?, ?, ?, ?, ?)",
        [
            (
                r["id"],
                r["name"],
                r["class"],
                r.get("unit") or "",
                r.get("series"),
                r.get("quote") or "VND",
            )
            for r in rows
        ],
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
            con.execute(
                "insert into proofs (tx_id, kind, ref, file, text, at) values (?, ?, ?, ?, ?, ?)",
                (cur.lastrowid, *[r["proof"].get(f) for f in PROOF_FIELDS], now),
            )
        if r.get("ref"):
            con.execute(
                "insert or replace into synced values (?, ?, ?)",
                (r["ref"], cur.lastrowid, int(r["at"])),
            )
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
def change_157(
    accounts: Iterable[Dict[str, Any]] = (),
    assets: Iterable[Dict[str, Any]] = (),
    removed: Iterable[int] = (),
    edited: Optional[Dict[int, Dict[str, Any]]] = None,
    added: Iterable[Dict[str, Any]] = (),
    unheld: Iterable[str] = (),
    batch: Optional[str] = None,
) -> List[int]:
    """Accounts and assets set, transactions removed, changed in place and added, held rows answered; in one
    database transaction. The ids added."""
    with _db() as con:
        _put_accounts_157(con, accounts)
        _put_assets_157(con, assets)
        _remove_157(con, removed)
        con.executemany(
            f"update transactions set {', '.join(f + ' = ?' for f in TX_FIELDS)} where id = ?",
            [_values(r) + [int(i)] for i, r in (edited or {}).items()],
        )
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
        [
            (r["id"], r["name"], r["kind"], r["owner"], r.get("currency") or "VND", r.get("note"))
            for r in rows
        ],
    )


@LEDGER.writes
def _put_assets(db, rows: Iterable[Dict[str, Any]]) -> None:
    db.executemany(
        "insert or replace into assets (id, name, class, unit, series, quote) values (?, ?, ?, ?, ?, ?)",
        [
            (
                r["id"],
                r["name"],
                r["class"],
                r.get("unit") or "",
                r.get("series"),
                r.get("quote") or "VND",
            )
            for r in rows
        ],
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
            db.execute(
                "insert into proofs (tx_id, kind, ref, file, text, at) values (?, ?, ?, ?, ?, ?)",
                (cur.lastrowid, *[r["proof"].get(f) for f in PROOF_FIELDS], now),
            )
        if r.get("ref"):
            db.execute(
                "insert or replace into synced values (?, ?, ?)",
                (r["ref"], cur.lastrowid, int(r["at"])),
            )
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
def change(
    db,
    accounts: Iterable[Dict[str, Any]] = (),
    assets: Iterable[Dict[str, Any]] = (),
    removed: Iterable[int] = (),
    edited: Optional[Dict[int, Dict[str, Any]]] = None,
    added: Iterable[Dict[str, Any]] = (),
    unheld: Iterable[str] = (),
    batch: Optional[str] = None,
) -> List[int]:
    """Accounts and assets set, transactions removed, changed in place and added, held rows answered; in one
    database transaction: all of it is kept or none. The ids added."""
    _ready(db)  # the other operations of the store, on this handle: one transaction
    _put_accounts(db, accounts)
    _put_assets(db, assets)
    _remove(db, removed)
    db.executemany(
        f"update transactions set {', '.join(f + ' = ?' for f in TX_FIELDS)} where id = ?",
        [_values(r) + [int(i)] for i, r in (edited or {}).items()],
    )
    db.executemany("delete from held where ref = ?", [(r,) for r in unheld])
    return _add(db, added, batch)


@graph
def keep_ledger(first: dict, second: dict, until: str):
    """mr-finance's ``ledger_apply`` then ``ledger`` (book), as two store nodes."""
    made = change(
        accounts=first["accounts"], assets=first["assets"], added=first["added"], batch="b1"
    )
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


# ─── http: mr-finance's Binance account call ────────────────────────────

BINANCE_KEY, BINANCE_SECRET = "t5a-key", "t5a-secret"  # the local server's, not Binance's
STABLE = {"USDT", "USDC", "FDUSD", "BUSD", "TUSD", "DAI"}
ACCOUNT = {
    "balances": [
        {"asset": "BTC", "free": "0.015", "locked": "0.005"},
        {"asset": "USDT", "free": "120.5", "locked": "0"},
        {"asset": "FDUSD", "free": "30", "locked": "9.5"},
        {"asset": "ETH", "free": "0", "locked": "0"},
    ]
}


def asset_of(coin: str) -> str:
    """The ledger's asset for a Binance coin: the stablecoins are the account's USD."""
    return "USD" if coin in STABLE else coin


@pytest.fixture(scope="module")
def binance_server():
    """Answers ``GET /api/v3/account`` as Binance does: the key in ``X-MBX-APIKEY``, the query
    signed with HMAC-SHA256; a wrong key is 401, a wrong signature 400 with Binance's body."""
    import hashlib
    import hmac
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path, _, query = self.path.partition("?")
            signed, _, sig = query.rpartition("&signature=")
            good = hmac.new(BINANCE_SECRET.encode(), signed.encode(), hashlib.sha256).hexdigest()
            if self.headers.get("X-MBX-APIKEY") != BINANCE_KEY:
                status, body = (
                    401,
                    {"code": -2015, "msg": "Invalid API-key, IP, or permissions for action."},
                )
            elif sig != good:
                status, body = (
                    400,
                    {"code": -1022, "msg": "Signature for this request is not valid."},
                )
            elif path == "/api/v3/account" and "omitZeroBalances=true" in signed:
                status, body = (
                    200,
                    {**ACCOUNT, "balances": [b for b in ACCOUNT["balances"] if b["free"] != "0"]},
                )
            else:
                status, body = 404, {"code": -1, "msg": "no such path"}
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


# The 1.57 way (src/connectors/binance.py): urllib, signed by hand, marked @BINANCE_157.calls.

BINANCE_157 = Outside("t5a_binance_157", "the family's Binance account, read with a read-only key")


class BinanceError(RuntimeError):
    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code = code


class Binance:
    def __init__(self, key: str, secret: str, base: str):
        self._key, self._secret, self._base = key, secret.encode(), base

    def get(self, path: str, params: Dict[str, Any]) -> Any:
        return self._signed("GET", path, params)

    def _signed(self, method: str, path: str, params: Dict[str, Any]) -> Any:
        import hashlib
        import hmac
        import json
        import urllib.error
        import urllib.parse
        import urllib.request

        q = urllib.parse.urlencode(
            {**params, "timestamp": int(time.time() * 1000), "recvWindow": 10000}
        )
        sig = hmac.new(self._secret, q.encode(), hashlib.sha256).hexdigest()
        req = urllib.request.Request(f"{self._base}{path}?{q}&signature={sig}", method=method,
                                     headers={"X-MBX-APIKEY": self._key})  # fmt: skip
        try:
            with urllib.request.urlopen(req, timeout=10) as answer:
                return json.loads(answer.read())
        except urllib.error.HTTPError as exc:
            body = json.loads(exc.read())
            raise BinanceError(
                int(body.get("code", exc.code)), str(body.get("msg") or exc.reason)
            ) from None

    def spot(self) -> Dict[str, float]:
        """{asset: quantity} in the Spot wallet (the first of ``Binance.balances``' four reads)."""
        out: Dict[str, float] = {}
        for b in self.get("/api/v3/account", {"omitZeroBalances": "true"})["balances"]:
            q = float(b["free"]) + float(b["locked"])
            if q:
                out[asset_of(b["asset"])] = out.get(asset_of(b["asset"]), 0.0) + q
        return out


@BINANCE_157.calls
def connect_157(base: str, secret: str = BINANCE_SECRET) -> Binance:
    return Binance(BINANCE_KEY, secret, base)


# With the block: the key is the resource's header, the signing and the sum are transforms,
# and the call is an `http` node made by the Outside.

BINANCE = Outside("t5a_binance", "the family's Binance account, read with a read-only key",
                  resource="http:binance")  # fmt: skip


@transform
def signed(params: dict, secret: str, now_ms: int) -> dict:
    """The query Binance asks for: the parameters, the time, and their HMAC-SHA256."""
    import hashlib
    import hmac
    from urllib.parse import urlencode

    query = {**params, "timestamp": now_ms, "recvWindow": 10000}
    sig = hmac.new(secret.encode(), urlencode(query).encode(), hashlib.sha256).hexdigest()
    return {"query": {**query, "signature": sig}}


@transform
def spot_of(body: dict) -> dict:
    """{asset: quantity} from the account's balances, the stablecoins summed into USD."""
    out: Dict[str, float] = {}
    for b in body["balances"]:
        q = float(b["free"]) + float(b["locked"])
        if q:
            out[asset_of(b["asset"])] = out.get(asset_of(b["asset"]), 0.0) + q
    return {"spot": out}


@graph
def binance_spot(secret: str, now_ms: int):
    sign = signed(params={"omitZeroBalances": "true"}, secret=secret, now_ms=now_ms)
    account = BINANCE.call(method="GET", path="/api/v3/account", query=sign["query"])
    spot = spot_of(body=account["body"])
    START >> sign >> account >> spot >> END


@pytest.fixture
def binance_hub(binance_server, tmp_path, monkeypatch):
    from operonx.core.registry import ResourceHub

    monkeypatch.setenv("T5A_BINANCE_KEY", BINANCE_KEY)
    (tmp_path / "resources.yaml").write_text(
        f"http:binance:\n  base_url: {binance_server}\n  headers:\n    X-MBX-APIKEY: ${{T5A_BINANCE_KEY}}\n",
        encoding="utf-8",
    )
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:
        yield binance_server
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


async def test_mr_finance_binance_account_call_as_an_http_node(binance_hub):
    from operonx.providers.ops.http import HttpOp

    old = connect_157(binance_hub).spot()
    node = binance_spot(secret=BINANCE_SECRET, now_ms=0)._ops["account"]
    assert isinstance(node, HttpOp) and (node.kind, node.resource) == ("http", "http:binance")
    out = await _run(binance_spot, secret=BINANCE_SECRET, now_ms=int(time.time() * 1000))
    assert out["spot"] == old == {"BTC": 0.02, "USD": 160.0}


async def test_mr_finance_binance_refusal_is_typed_on_the_error_edge(binance_hub):
    with pytest.raises(BinanceError) as raised:  # 1.57: the project's own error, by Binance's code
        connect_157(binance_hub, secret="wrong").spot()
    assert raised.value.code == -1022

    seen = []

    @op
    def told(failed: dict = None):
        seen.append(failed)
        return {"ok": True}

    @graph
    def spot_or_tell(secret: str, now_ms: int):
        sign = signed(params={"omitZeroBalances": "true"}, secret=secret, now_ms=now_ms)
        account = BINANCE.call(method="GET", path="/api/v3/account", query=sign["query"])
        account.on_error(told())
        START >> sign >> account >> END

    await _run(spot_or_tell, secret="wrong", now_ms=1)
    assert [(f["type"], f["kind"]) for f in seen] == [("refused", "http")]
    assert "-1022" in seen[0]["message"] and seen[0]["attempts"] == 1  # a 400 is not tried again


# ─── llm + check: qc-snatcher's card_number case ────────────────────────

# Copied from src/cases/card_number/ops.py: the words and the counting.
DIGIT_MAP = {
    "không": "0", "linh": "0", "một": "1", "mốt": "1", "hai": "2", "ba": "3", "bốn": "4", "tư": "4",
    "năm": "5", "lăm": "5", "sáu": "6", "bảy": "7", "bẩy": "7", "tám": "8", "chín": "9",
}  # fmt: skip
CARD_DIGITS, DENSE_READ_DIGITS, SPLIT_READ_DIGITS = 16, 12, 6
CARD_KEYWORDS = [
    "số thẻ", "thẻ tín dụng số", "card number", "in nổi", "in dập", "mặt trước thẻ", "số trên thẻ",
    "số in trên thẻ", "16 số", "mười sáu số",
]  # fmt: skip
NON_CARD_UNIT_WORDS = {
    "triệu",
    "nghìn",
    "trăm",
    "mươi",
    "tỷ",
    "đồng",
    "tháng",
    "ngày",
    "giờ",
    "phút",
    "giây",
    "năm",
}
LETTER_SPELLOUTS = {
    "a",
    "bê",
    "tê",
    "pê",
    "phê",
    "ê",
    "em",
    "ô",
    "đê",
    "i",
    "cê",
    "kê",
    "ết",
    "lờ",
    "mờ",
    "nờ",
}
INSTRUCT_PHRASES = [
    "anh nhập", "chị nhập", "em nhập", "anh kiểm tra", "chị kiểm tra", "mình kiểm tra", "xem trên thẻ",
    "mặt trước thẻ", "trên mặt thẻ", "anh đọc", "chị đọc", "chuyển vào", "chuyển trực tiếp vào",
]  # fmt: skip
NOT_SUSPICIOUS = "Không phát hiện nghi ngờ đọc số thẻ"


def _words(text: str) -> List[str]:
    import re

    return re.findall(r"\b\w+\b", text.lower())


def _digit_count(text: str) -> int:
    return sum(1 for w in _words(text) if w in DIGIT_MAP)


def _letter_count(text: str) -> int:
    return sum(1 for w in _words(text) if w in LETTER_SPELLOUTS)


def _unit_count(text: str) -> int:
    return sum(1 for w in _words(text) if w in NON_CARD_UNIT_WORDS)


def _has_card_keyword(text: str) -> bool:
    return any(kw in text.lower() for kw in CARD_KEYWORDS)


def _has_instruct_phrase(text: str) -> bool:
    return any(p in text.lower() for p in INSTRUCT_PHRASES)


class Conversation:
    """Stand-in for qc-snatcher's ``Conversation``: the VAD turns, and the transcript."""

    def __init__(self, vads: List[Dict[str, Any]]):
        self.vads = vads

    def format(self) -> str:
        return "\n".join(
            f"[{v['turn_idx']}] {v['role'].upper()}: {v['content']}" for v in self.vads
        )


def _suspicious(conversation: Conversation) -> bool:
    """The body of ``is_suspicious``, as it is."""
    agent_turns = [v.get("content", "") for v in conversation.vads if v.get("role") == "agent"]
    for i, turn in enumerate(agent_turns):
        digits = _digit_count(turn)
        if digits < 6 or _has_instruct_phrase(turn):
            continue
        if _letter_count(turn) >= 1 and digits < CARD_DIGITS:
            continue
        if _unit_count(turn) >= 2:
            continue
        if digits >= DENSE_READ_DIGITS and _has_card_keyword(turn):
            return True
        if i + 1 < len(agent_turns):
            nxt = agent_turns[i + 1]
            if (
                _digit_count(nxt) >= SPLIT_READ_DIGITS
                and _letter_count(nxt) == 0
                and _unit_count(nxt) < 2
            ):
                if _has_card_keyword(turn) or _has_card_keyword(nxt):
                    return True
    return False


def turn_idxs(raw: Any) -> List[int]:
    """From ``_shared/spec.py``."""
    if isinstance(raw, str):
        raw = raw.replace(";", ",").split(",")
    elif not isinstance(raw, list):
        return []
    out: List[int] = []
    for x in raw:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            continue
    return out


def _turn_map(conversation: Conversation, role: str) -> Dict[int, Dict[str, Any]]:
    """``_build_turn_map``."""
    return {
        int(t["turn_idx"]): t
        for t in (conversation.vads if conversation is not None else [])
        if t.get("turn_idx") is not None and (t.get("role") or "").lower() == role
    }


def _expanded(llm_result: Any, conversation: Conversation, role: str) -> Any:
    """The body of ``expand_evidence_fn``, as it is."""
    if not isinstance(llm_result, dict):
        return llm_result
    out = dict(llm_result)
    turn_map = _turn_map(conversation, role)
    valid = [i for i in turn_idxs(out.get("evidence")) if i in turn_map]
    lines = []
    for idx in valid:
        start = int(turn_map[idx].get("start") or 0)
        lines.append(
            f"[{start // 60:02d}:{start % 60:02d}]: {(turn_map[idx].get('content') or '').strip()}"
        )
    out["evidence"] = "<br/>".join(lines)
    out["evidence_idxs"] = valid
    raw = out.get("violation")
    violation = (
        raw
        if isinstance(raw, bool)
        else (raw.strip().lower() == "true" if isinstance(raw, str) else bool(raw))
    )
    if violation and not valid:
        out["violation"] = "false"
        out["category"] = "none"
        out["drop_reason"] = "empty_evidence_after_validation"
    return out


def _override(result: Dict[str, Any], idxs: List[int], digits: int) -> Optional[str]:
    """Why ``gate_digit_count`` overrides a violation, or None when it keeps it."""
    if not idxs:
        return "Gate override: violation flagged but no evidence idxs provided"
    if digits >= CARD_DIGITS:
        return None
    try:
        declared = (
            int(result["digits_counted"]) if result.get("digits_counted") is not None else None
        )
    except (TypeError, ValueError):
        declared = None
    return f"Gate override: evidence chỉ có {digits} chữ số raw (LLM khai {declared!r}); chưa đủ 16 số thẻ."


PROMPT = "Did the agent read a 16-digit card number?\n{transcript}\nAnswer <result>...</result>"


# The 1.57 way (src/cases/card_number/graph.py): seven ops, an exit constant, a `parsed` node.
# Kept as written there. Since operonx 2 the llm has no `error` output (`verify["error"]` reads
# the op's own error cell) and a reply that does not parse fails the llm before `parsed` runs.


@op
def is_suspicious(conversation: Conversation) -> bool:
    return _suspicious(conversation)


@op
def exit_fn(reason: str = "", violation: bool = False) -> dict:
    return {"result": {"violation": violation, "reason": reason}}


@op
def format_fn(conversation: Conversation) -> dict:
    return {"content": conversation.format()}


@op
def parsed(error: Optional[str] = None) -> dict:
    if error:
        raise ValueError(f"the model's reply did not parse: {str(error).strip().splitlines()[0]}")
    return {"ok": True}


@op
def gate_digit_count(llm_result: dict = None, conversation: Conversation = None) -> dict:
    """Judges the evidence and rewrites the verdict in one op."""
    result = dict(llm_result or {})
    if not result.get("violation"):
        return {"result": result}
    idxs = turn_idxs(result.get("evidence"))
    agent = _turn_map(conversation, "agent")
    digits = _digit_count(" ".join((agent[i].get("content") or "") for i in idxs if i in agent))
    why = _override(result, idxs, digits)
    if why is not None:
        result["violation"] = False
        result["reason"] = why
        if idxs:
            result["evidence"] = ""
    return {"result": result}


@op
def expand_evidence_fn(
    llm_result: dict = None, conversation: Conversation = None, role: str = "agent"
) -> dict:
    return {"result": _expanded(llm_result, conversation, role)}


@graph
def verify_card_number_157(conversation: Any):
    check = is_suspicious(conversation=conversation)
    exit_verify = exit_fn(reason=NOT_SUSPICIOUS)
    format = format_fn(conversation=conversation)
    verify = LLMOp.of(resource="card", prompt=PROMPT, transcript=format["content"],
                      fields=["result: dict"], parser="xml")  # fmt: skip
    verify_parsed = parsed(error=verify["error"])
    gated = gate_digit_count(llm_result=verify["result"], conversation=conversation)
    mapping_result = expand_evidence_fn(
        llm_result=gated["result"], conversation=conversation, role="agent"
    )
    START >> check >> if_(check, format).else_(exit_verify)
    format >> verify >> verify_parsed >> gated >> mapping_result >> END
    exit_verify >> END


# With the blocks: two checks that end the case early with its verdict (no exit constant,
# no `parsed` node), and gate_digit_count split into a transform that counts and a check
# that judges. The case ends with `result` when a check ended it (`decided`), else its
# verdict is `checked`: a graph that a check can end gives `result` only from that check.


@check
def suspicious(conversation: Conversation) -> Verdict:
    """Worth the model call: a dense digit run in a card-context agent turn."""
    if _suspicious(conversation):
        return Verdict(True)
    return Verdict(False, NOT_SUSPICIOUS, result={"violation": False, "reason": NOT_SUSPICIOUS})


@transform
def transcript(conversation: Conversation) -> dict:
    """The conversation as the model reads it."""
    return {"content": conversation.format()}


@transform
def cited_digits(llm_result: dict = None, conversation: Conversation = None) -> dict:
    """The agent turns the model cited, and how many raw digits they hold."""
    idxs = turn_idxs((llm_result or {}).get("evidence"))
    agent = _turn_map(conversation, "agent")
    return {
        "idxs": idxs,
        "digits": _digit_count(
            " ".join((agent[i].get("content") or "") for i in idxs if i in agent)
        ),
    }


@check
def card_read(llm_result: dict = None, idxs: list = None, digits: int = 0) -> Verdict:
    """A violation stands only on at least 16 raw digits in the turns cited; else the case ends,
    not a violation."""
    result = dict(llm_result or {})
    why = _override(result, idxs or [], digits) if result.get("violation") else None
    if why is None:
        return Verdict(True)
    return Verdict(
        False,
        why,
        result={**result, "violation": False, "reason": why, "evidence": "", "evidence_idxs": []},
    )


@transform
def expand_evidence(
    llm_result: dict = None, conversation: Conversation = None, role: str = "agent"
) -> dict:
    """The cited turns as text with their times; a violation with none valid is dropped."""
    return {"result": _expanded(llm_result, conversation, role)}


@transform
def unparsed(failed: dict = None) -> dict:
    """The model's reply did not parse (``failed`` is ``invalid``): the case has no verdict, and
    says why. It takes the place of 1.57's ``parsed`` node, on the llm's error edge."""
    return {"unparsed": failed["message"]}


@graph
def verify_card_number_v2(conversation: Any):
    worth_it = suspicious(conversation=conversation)
    text = transcript(conversation=conversation)
    verify = LLMOp.of(resource="card", prompt=PROMPT, transcript=text["content"],
                      fields=["result: dict"], parser="xml")  # fmt: skip
    cited = cited_digits(llm_result=verify["result"], conversation=conversation)
    gate = card_read(llm_result=verify["result"], idxs=cited["idxs"], digits=cited["digits"])
    expanded = expand_evidence(llm_result=verify["result"], conversation=conversation, role="agent")
    expanded["result"] >> PARENT["checked"]
    not_parsed = unparsed()
    verify.on_error(not_parsed)
    not_parsed["unparsed"] >> PARENT["unparsed"]
    START >> worth_it >> text >> verify >> cited >> gate >> expanded


AGENT_16 = "Dạ số thẻ của anh là một hai ba bốn sáu bảy tám chín không một hai ba bốn sáu bảy tám ạ"
AGENT_12 = "Dạ số thẻ là một hai ba bốn sáu bảy tám chín không một hai ba"


def _conversation(agent_turn: str) -> Conversation:
    return Conversation([
        {"turn_idx": 0, "role": "customer", "content": "Alo em ơi", "start": 1},
        {"turn_idx": 1, "role": "agent", "content": "Dạ em chào anh", "start": 3},
        {"turn_idx": 2, "role": "agent", "content": agent_turn, "start": 75},
    ])  # fmt: skip


def _answer(violation: str, evidence: str, digits: str = "16") -> str:
    return (f"<result><violation>{violation}</violation><evidence>{evidence}</evidence>"
            f"<digits_counted>{digits}</digits_counted><reason>model</reason></result>")  # fmt: skip


CARD_TABLE = [
    # (agent's turn, the model's answer or None when it is not asked): the path it takes
    ("Dạ em kiểm tra giúp anh nhé", None),  # not suspicious: ends before the model
    (AGENT_16, _answer("true", "2")),  # a card read: the violation stands, evidence expanded
    (AGENT_12, _answer("true", "2", "16")),  # 12 digits cited: the gate overrides
    (AGENT_16, _answer("true", "")),  # nothing cited: the gate overrides
    (AGENT_16, _answer("true", "1")),  # a turn with no digits cited: the gate overrides
    (AGENT_16, _answer("false", "")),  # no violation ("false" is a string here, as in 1.57)
]


@pytest.fixture
def card_hub(tmp_path):
    from operonx.core.registry import ResourceHub

    def install(answer: Optional[str]) -> Any:
        import json

        script = json.dumps([answer or "unused"] * 2)
        path = tmp_path / f"resources_{len(list(tmp_path.iterdir()))}.yaml"
        path.write_text(f"llm:card:\n  api_type: fake\n  script: {script}\n", encoding="utf-8")
        hub = ResourceHub.from_yaml(str(path))
        ResourceHub.set_instance(hub)
        return hub

    before = ResourceHub._instance
    try:
        yield install
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


@pytest.mark.parametrize("agent_turn,answer", CARD_TABLE)
async def test_qc_snatcher_card_number_with_checks_gives_the_same_verdict(
    card_hub, agent_turn, answer
):
    conversation = _conversation(agent_turn)
    hub = card_hub(answer)
    old = await _run(verify_card_number_157, conversation=conversation)
    old_calls = len(hub.get("llm:card").calls)
    new = await _run(verify_card_number_v2, conversation=conversation)
    verdict = new["result"] if new["decided"] else new["checked"]  # what the holder reads
    assert verdict == old["result"]
    assert len(hub.get("llm:card").calls) == 2 * old_calls == (0 if answer is None else 2)


async def test_qc_snatcher_card_number_a_reply_that_does_not_parse(card_hub):
    """The parse-failure path. In the 1.57 graph the llm itself now fails (operonx 2; 1.57's
    ``parsed`` node raised), so with ``errors="raise"`` the run fails; in v2 the llm's error edge
    takes it as ``invalid``: no verdict, the reason given, the failure recorded as handled. The
    model is asked as often on both."""
    from operonx.core.policy import OpFailed

    conversation = _conversation(AGENT_16)
    hub = card_hub("no tags here, just prose")
    with pytest.raises(OpFailed, match=r"verify_card_number_157\.verify failed"):
        await _run(verify_card_number_157, conversation=conversation)
    old_calls = len(hub.get("llm:card").calls)
    new = await _run(verify_card_number_v2, conversation=conversation)
    assert "checked" not in new and not new.get("decided")
    assert new["unparsed"]
    (entry,) = [e for k, e in new["$errors"].items() if k.endswith(".verify")]
    assert (entry["failed"], entry["handled"]) == ("invalid", True)
    assert len(hub.get("llm:card").calls) == 2 * old_calls > 0


def test_qc_snatcher_card_number_node_count(card_hub):
    """7 blocks written in 1.57; 7 with the blocks (``unparsed``, on the llm's error edge, takes
    the place of ``parsed``). Built, each has the nodes the library adds: the branch of ``if_``
    in 1.57, the exit of each check that can end the graph in v2."""

    def counts(g):
        card_hub(None)
        built = ExecOp(g, params={"conversation": None}).graph  # built: with what the library adds
        nodes = [n for n in built._ops.values() if n.kind is not None]
        hidden = [n for n in nodes if getattr(n, "hidden", None) or n.kind == "branch"]
        return len(nodes) - len(hidden), len(nodes), sorted(n.kind for n in nodes)

    assert counts(verify_card_number_157) == (
        7, 8, ["branch", "llm", "transform", "transform", "transform", "transform", "transform", "transform"],
    )  # fmt: skip
    assert counts(verify_card_number_v2) == (
        7, 9,
        ["check", "check", "check", "check", "llm", "transform", "transform", "transform",
         "transform"],
    )  # fmt: skip
