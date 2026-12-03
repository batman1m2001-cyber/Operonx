"""Zones (docs/ONTOLOGY_ZONES_PLAN.md, Z-C): a directory ontology, one folder per zone."""

import sqlite3

import pytest
from test_admin import call

import operonx_ontology as onto
from operonx_ontology import OntologyError, QueryError
from operonx_ontology.__main__ import main
from operonx_ontology.admin import ontology_admin_app

FILES = {
    "ontology.yaml": "ontology: shop\ndescription: A small shop.\n",
    "sales/zone.yaml": "description: Selling.\nowner: Sales team\n",
    "sales/orders/zone.yaml": "description: Orders and their lines.\n",
    "sales/orders/types.yaml": """\
objects:
  Order:
    key: id
    properties: {id: int, customer_id: int, status: {enum: [pending, shipped]}}
    bind: {table: orders}
links:
  customer: {from: Order, to: Customer, via: customer_id, inverse: orders}
actions:
  cancel:
    on: Order
    rules: [{rule: "status == 'pending'", message: only a pending order}]
""",
    "party/zone.yaml": "description: People and companies.\nowner: Data office\n",
    "party/types.yaml": """\
objects:
  Customer:
    key: id
    properties: {id: int, name: str}
    bind: {table: customers}
""",
    "stock/types.yaml": """\
objects:
  Item:
    key: id
    properties: {id: int, name: str}
""",
}


def write(root, files):
    for rel, text in files.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    return root


@pytest.fixture
def shop(tmp_path):
    root = write(tmp_path / "shop", FILES)
    db = tmp_path / "shop.db"
    with sqlite3.connect(db) as c:
        c.execute("create table customers (id int, name text)")
        c.execute("create table orders (id int, customer_id int, status text)")
        c.executemany("insert into customers values (?,?)", [(1, "Ann"), (1, "Bo")])
        c.executemany("insert into orders values (?,?,?)", [(7, 1, "pending"), (8, 9, "lost")])
    return root, db


def problems(root, files):
    with pytest.raises(OntologyError) as exc:
        onto.load(write(root, {**FILES, **files}))
    return [str(p) for p in exc.value.problems]


def test_a_directory_loads_with_its_zones(shop):
    o = onto.load(shop[0])
    s = o.spec
    assert (s.name, s.description) == ("shop", "A small shop.")
    assert list(s.objects) == ["Customer", "Order", "Item"]
    assert s.zone_of == {"Customer": "party", "Order": "sales.orders", "Item": "stock"}
    assert s.zones["sales.orders"].parent == "sales"
    assert s.zones["sales.orders"].owner == "Sales team"  # inherited
    assert s.zones["party"].owner == "Data office"
    assert s.zones["stock"].description == ""  # a folder without zone.yaml is a zone
    assert s.in_zone("sales") == ["Order"]


def test_one_file_has_no_zones():
    o = onto.load("ontology: x\nobjects:\n  A: {key: id, properties: {id: int}}\n")
    assert o.spec.zones == {} and o.spec.zone_of == {}
    with pytest.raises(QueryError, match="no zones"):
        o.zone("a")


def test_zones_are_not_written_in_one_file():
    text = "ontology: x\nzones: {}\nobjects:\n  A: {key: id, properties: {id: int}}\n"
    with pytest.raises(OntologyError, match="unknown field 'zones'"):
        onto.load(text)


def test_a_duplicate_name_names_both_files(tmp_path):
    (p,) = problems(tmp_path / "o", {"stock/more.yaml": "objects:\n  Customer: {key: id}\n"})
    assert "more.yaml, line 2" in p and "party/types.yaml, line 2" in p
    assert "names are unique across the ontology" in p


def test_a_link_lives_with_its_from_type(tmp_path):
    link = "links:\n  buyer: {from: Order, to: Customer, via: customer_id}\n"
    (p,) = problems(tmp_path / "o", {"party/links.yaml": link})
    assert "party/links.yaml, line 2" in p
    assert "written in zone party but its from type Order lives in sales.orders" in p


def test_an_action_lives_with_its_type(tmp_path):
    (p,) = problems(tmp_path / "o", {"stock/acts.yaml": "actions:\n  ship: {on: Order}\n"})
    assert "stock/acts.yaml, line 2" in p and "its on type Order lives in sales.orders" in p


def test_zone_yaml_holds_only_description_and_owner(tmp_path):
    (p,) = problems(tmp_path / "o", {"party/zone.yaml": "description: x\nowners: y\n"})
    assert "party/zone.yaml, line 2" in p and "did you mean 'owner'?" in p


def test_only_the_top_names_the_ontology(tmp_path):
    (p,) = problems(tmp_path / "o", {"party/types.yaml": "ontology: other\n"})
    assert "party/types.yaml, line 1" in p and "only ontology.yaml at the top" in p


def test_bad_zone_folder_and_missing_head(tmp_path):
    (p,) = problems(tmp_path / "o", {"Party/types.yaml": "objects: {}\n"})
    assert "zone folder 'Party'" in p
    write(tmp_path / "bare", {"a/types.yaml": "objects: {}\n"})
    with pytest.raises(OntologyError, match="ontology.yaml at its top"):
        onto.load(tmp_path / "bare")


def test_a_zone_view(shop):
    o = onto.load(shop[0], sources={"default": shop[1]})
    v = o.zone("sales")
    assert list(v.spec.objects) == ["Customer", "Order"]  # Customer is one link away
    assert list(v.spec.links) == ["customer"] and list(v.spec.actions) == ["cancel"]
    assert v.spec.description == "Selling."
    assert "Item" not in v.context("items")
    rows = v.query({"object": "Order", "select": ["id", "customer.name"]}).rows
    assert rows[0] == (7, "Ann")
    assert len(o.zone("party").spec.objects) == 2  # Order points at Customer
    assert list(o.zone("party").spec.actions) == []
    with pytest.raises(QueryError, match="did you mean sales"):
        o.zone("sale")


def test_other_zones_are_not_shown(shop):
    from operonx_ontology.tools import read_tools

    o = onto.load(shop[0], sources={"default": shop[1]})
    v = o.zone("sales")
    assert v.spec.outside == ["Customer"] and o.spec.outside == []
    text = v.context("orders")
    assert text.startswith("Ontology sales: Selling.")
    assert "Customer" not in text and ".customer" not in text
    describe, query = read_tools(v)
    assert query.schema["properties"]["object"]["enum"] == ["Order"]
    assert describe.fn() == "Order: id, customer_id, status"
    assert v.query({"object": "Order", "select": ["customer.name"]}).rows[0] == ("Ann",)


def test_check_a_zone(shop):
    o = onto.load(shop[0], sources={"default": shop[1]})
    every = {p.where for p in o.check()}
    assert every == {
        "objects.Customer.key",
        "objects.Order.properties.status",
        "links.customer",
    }
    assert {p.where for p in o.check(zone="party")} == {"objects.Customer.key"}
    sales = {"objects.Order.properties.status", "links.customer"}
    assert {p.where for p in o.check(zone="sales")} == sales
    assert {p.where for p in o.zone("sales").check()} == sales
    assert o.check(zone="stock") == []


def test_cli_checks_a_directory_and_a_zone(shop, capsys):
    root, db = shop
    assert main(["check", str(root), str(db), "--zone", "party"]) == 1
    out = capsys.readouterr().out
    assert "1 problem(s) in zone party of" in out
    assert main(["check", str(root), str(db), "--zone", "nope"]) == 1
    assert "no zone 'nope'" in capsys.readouterr().out


def test_admin_serves_a_directory(shop):
    root, db = shop
    app = ontology_admin_app(root, {"default": db})
    status, spec = call(app, "GET", "/spec")
    assert status == 200 and spec["zone_of"]["Order"] == "sales.orders"
    assert spec["zones"]["sales.orders"]["owner"] == "Sales team"
    (root / "party" / "more.yaml").write_text("objects:\n  Order: {key: id}\n")
    status, spec = call(app, "GET", "/spec")  # any file of the tree changing reloads it
    (p,) = spec["problems"]
    assert p["file"].endswith("sales/orders/types.yaml") and "party/more.yaml" in p["message"]


def big(tmp_path, n=70):
    """A shop with ``n`` more stock types: past tools.ENUM_MAX (docs/ONTOLOGY_ZONES_PLAN.md §3)."""
    many = "".join(f"  Part{i}: {{key: id, properties: {{id: int}}}}\n" for i in range(n))
    many += "  LateFee: {description: A fee for a late payment., key: id, properties: {id: int}}\n"
    return onto.load(write(tmp_path / "big", {**FILES, "stock/more.yaml": "objects:\n" + many}))


def test_describe_navigates_past_sixty_types(tmp_path):
    from operonx_ontology.tools import read_tools

    describe, query = read_tools(big(tmp_path))
    assert "enum" not in describe.schema["properties"]["object"]
    assert "enum" not in query.schema["properties"]["object"]
    assert describe.fn() == (
        "party (1 types): People and companies.\nsales (1 types): Selling.\nstock (72 types)"
    )
    assert describe.fn("sales") == "sales.orders (1 types): Orders and their lines."
    assert describe.fn("sales.orders").startswith("Order: id, customer_id, status")
    assert describe.fn("Order").startswith("Order\n  key id")
    assert describe.fn("late payment fee") == "LateFee: A fee for a late payment. [zone stock]"
    with pytest.raises(QueryError, match="no object type, zone or match for 'Ordr'; did you mean"):
        describe.fn("Ordr")
    with pytest.raises(QueryError, match=r"did you mean 'Order'\? \(74 of them: describe finds"):
        query.fn("Ordr", ["id"])


def test_context_ends_with_zones_when_it_does_not_fit(tmp_path):
    text = big(tmp_path, 400).context("orders", budget=300)
    assert text.endswith(
        "Zones (describe one to see what is in it):\n"
        "  party (1 types): People and companies.\n  sales (1 types): Selling.\n"
        "  stock (402 types)"
    )
    assert "… and" not in text and text.index("Order\n  key id") < text.index("Zones")


def test_plurals_score_their_type():
    from operonx_ontology.context import score

    one = "{key: id, properties: {id: int}}"
    kinds = "".join(f"  {n}: {one}\n" for n in ("Policy", "Loss", "Other"))
    o = onto.load("ontology: x\nobjects:\n" + kinds)
    s = score(o.spec, "how many policies and losses")
    assert s["Policy"] > 0 and s["Loss"] > 0 and s["Other"] == 0
