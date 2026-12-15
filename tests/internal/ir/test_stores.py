"""Stores and outside things declared in code (STORES_PLAN S1, S2): the marks, what a function reaches, the IR."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from operonx import Outside, Store
from operonx.ir.extract import extract_project
from operonx.ir.manifest import Manifest
from operonx.stores import declared, touched_by

pytestmark = pytest.mark.unit

_SEQ = itertools.count(1000)


def test_an_operation_is_marked_and_an_outside_decorator_returns_the_same_function():
    ledger = Store("t_ledger", "What  we\n own.", resource="store:t")
    api = Outside("t_api", "An API.")

    def balance(db):
        return 1

    ledger.reads(balance)
    ledger.writes(balance)
    ledger.reads(balance)  # twice is once
    assert touched_by(balance) == [("store", "t_ledger", "reads"), ("store", "t_ledger", "writes")]
    assert ledger.description == "What we own."
    (listed,) = [s for s in declared()["stores"] if s["name"] == "t_ledger"]
    assert listed["description"] == "What we own." and listed["resource"] == "store:t"

    def fetch():
        return []

    assert api.calls(fetch) is fetch
    assert touched_by(fetch) == [("outside", "t_api", "calls")]


def test_a_name_is_needed():
    with pytest.raises(TypeError):
        Store("  ")
    with pytest.raises(TypeError):
        Outside("api", description=3)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Store("x", resource="store:x").reads(3)  # type: ignore[type-var]


STORE = """
from operonx import Outside, Store

ledger = Store("ledger", "What we own and every change to it.", resource="store:main")
prices = Store("prices", resource="store:main")
unused = Store("unused", "Nothing touches it yet.", resource="store:main")
binance = Outside("binance", "The exchange's API.")

@ledger.reads
def balance(db, account):
    return 0

@ledger.writes
def add_transaction(db, row):
    return None

@prices.reads
async def latest(db, symbol):
    return 1.0

@binance.calls
def fetch_balances():
    return []

class Book:
    def close(self):
        # a method that reaches the store through an operation it calls
        return add_transaction(row=None)

def helper(account):
    # not marked itself: it reaches the store through what it calls
    return balance(account=account)
"""

FLOWS = """
import STOREMOD
from STOREMOD import Book, add_transaction, fetch_balances, helper
from operonx.core import END, START, graph, op

@op
def sync():
    rows = fetch_balances()
    for row in rows:
        add_transaction(row=row)
    return {"n": len(rows)}

@op
def report(account: str):
    return {"total": helper(account)}

class Bag:
    def add_transaction(self, row):
        return None

@op
async def quote(symbol: str):
    Bag().add_transaction(symbol)  # another thing's method of the same name: not the store's
    return {"price": await STOREMOD.latest(symbol=symbol)}

@op
def close_books():
    Book().close()
    return {"ok": True}

@op(writes="notes")
def plain(x: int):
    return {"y": [v for v in range(x)]}

@graph
def sync_binance():
    s = sync()
    START >> s >> END

@graph
def show(account, symbol, x):
    r = report(account=account)
    q = quote(symbol=symbol)
    c = close_books()
    p = plain(x=x)
    START >> r >> q >> c >> p >> END
"""


def _project(tmp_path: Path) -> Manifest:
    n = next(_SEQ)
    store, flows = f"st_{n}", f"fl_{n}"
    (tmp_path / f"{store}.py").write_text(STORE, encoding="utf-8")
    (tmp_path / f"{flows}.py").write_text(FLOWS.replace("STOREMOD", store), encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        f'[project]\nname="d"\n[[graph]]\nname="sync_binance"\nentry="{flows}:sync_binance"\n'
        f'[[graph]]\nname="show"\nentry="{flows}:show"\n',
        encoding="utf-8",
    )
    return Manifest.load(tmp_path)


def test_an_op_declares_nothing_and_the_ir_knows_what_it_touches(tmp_path):
    ir = extract_project(_project(tmp_path))
    nodes = {n["name"]: n for g in ir["graphs"] for n in g["nodes"]}

    assert nodes["s"]["writes"] == ["ledger"] and nodes["s"]["calls"] == ["binance"]
    assert "reads" not in nodes["s"]
    assert nodes["r"]["reads"] == ["ledger"]  # through a helper that is not marked
    assert nodes["q"]["reads"] == ["prices"]  # `module.function`, and an async one
    assert "writes" not in nodes["q"]  # a method that only shares a marked function's name
    assert nodes["c"]["writes"] == ["ledger"]  # a method of a class the op names
    assert (
        nodes["p"]["writes"] == ["notes"] and "calls" not in nodes["p"]
    )  # the old keyword is still read

    stores = {s["name"]: s for s in ir["stores"]}
    assert sorted(stores) == ["ledger", "notes", "prices", "unused"]
    assert stores["ledger"]["description"] == "What we own and every change to it."
    assert [w["graph"] for w in stores["ledger"]["writers"]] == ["sync_binance", "show"]
    assert [r["op"] for r in stores["ledger"]["readers"]] == ["show.r"]
    assert stores["unused"]["readers"] == [] and stores["unused"]["writers"] == []

    assert ir["outside"] == [
        {
            "name": "binance",
            "description": "The exchange's API.",
            "callers": [{"graph": "sync_binance", "op": "sync_binance.s"}],
        }
    ]


def test_another_projects_stores_are_not_listed(tmp_path):
    Store("elsewhere", "Declared by this test file, not by the project.")
    ir = extract_project(_project(tmp_path))
    assert "elsewhere" not in [s["name"] for s in ir["stores"]]


def test_a_library_is_not_followed(tmp_path):
    import json

    def uses_json():
        return json.dumps({})

    assert touched_by(uses_json, tmp_path) == []


def test_zones_are_what_the_manifest_names(tmp_path):
    from types import SimpleNamespace

    from operonx.ir.extract import extract_zones

    graphs = [
        {"name": n}
        for n in ("golden_batch", "golden_save", "cards", "ledger_flow", "ask_scan", "alone")
    ]
    manifest = SimpleNamespace(root=tmp_path)
    assert extract_zones(manifest, graphs) == []  # no file

    (tmp_path / "operonx.toml").write_text('[project]\nname = "p"\n', encoding="utf-8")
    assert extract_zones(manifest, graphs) == []  # no [zones]: nothing is grouped

    (tmp_path / "operonx.toml").write_text(
        '[project]\nname = "p"\n[zones]\nworkbench = ["golden_*", "cards"]\n'
        'money = ["ledger", "golden_save"]\neval = "ask_*"\nempty = ["nothing_*"]\n',
        encoding="utf-8",
    )
    assert extract_zones(manifest, graphs) == [
        {"name": "workbench", "flows": ["golden_batch", "golden_save", "cards"]},
        {
            "name": "money",
            "flows": ["ledger_flow"],
        },  # golden_save is the first zone's; `_flow` may be left out
        {"name": "eval", "flows": ["ask_scan"]},
        {"name": "empty", "flows": []},
    ]
