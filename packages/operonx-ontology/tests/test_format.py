"""O0: the format loads, and a bad file says what is wrong and on which line."""

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import operonx_ontology as onto
from operonx_ontology import OntologyError

EXAMPLES = Path(__file__).parents[1] / "examples"

GOOD = """\
ontology: shop
objects:
  Customer:
    key: id
    properties: {id: int, name: str, tier: {enum: [gold, silver]}}
    bind: {table: customer}
  Order:
    key: id
    properties: {id: int, customer_id: int, total: decimal}
    bind: {table: orders}
links:
  customer: {from: Order, to: Customer, via: customer_id, inverse: orders}
actions:
  refund:
    on: Order
    params: {amount: decimal}
    rules:
      - "params.amount <= total"
      - "customer.tier == 'gold' or total < 100"
      - {rule: "count(customer.orders) < 50", message: too many orders}
    run: {python: "shop.actions:refund"}
"""


def problems(text: str):
    with pytest.raises(OntologyError) as err:
        onto.load(textwrap.dedent(text))
    return err.value.problems


@pytest.mark.parametrize("name", ["insurance", "acme", "mr_finance"])
def test_the_examples_load(name):
    o = onto.load(EXAMPLES / f"{name}.yaml")
    assert o.spec.objects
    assert o.spec.links


def test_a_good_file_loads_with_its_links_both_ways():
    s = onto.load(GOOD).spec
    assert s.name == "shop"
    assert s.objects["Customer"].properties["tier"].enum == ["gold", "silver"]
    assert s.objects["Order"].properties["total"].type == "decimal"
    ref = s.resolve("Order", "customer.tier")
    assert (ref.target, ref.prop, ref.many) == ("Customer", "tier", False)
    back = s.resolve("Customer", "orders.total")
    assert (back.target, back.prop, back.many) == ("Order", "total", True)
    assert s.actions["refund"].rules[2].message == "too many orders"


def test_a_path_that_does_not_exist_names_what_does():
    s = onto.load(GOOD).spec
    with pytest.raises(KeyError, match="did you mean 'customer'"):
        s.resolve("Order", "custmer.name")
    assert s.resolve("Order", "Order.TOTAL").prop == "total"  # type name leads; case folded


def test_an_unknown_field_is_named_on_its_line_with_a_suggestion():
    (p,) = problems(
        """\
        ontology: shop
        objects:
          Customer:
            key: id
            propertes: {id: int}
        """
    )
    assert p.line == 5
    assert "unknown field 'propertes'" in p.message and "did you mean 'properties'" in p.message


def test_every_problem_is_listed_at_once_each_on_its_line():
    ps = problems(
        """\
        ontology: shop
        objects:
          Customer:
            key: idd
            properties: {id: int, name: strng}
          Order:
            key: id
            properties: {id: int}
        links:
          customer: {from: Order, to: Custmer, via: customer_id}
        """
    )
    text = "\n".join(map(str, ps))
    assert "line 5" in text and "unknown type 'strng'" in text and "did you mean 'str'" in text
    assert len(ps) == 1  # the type error stops validation before the semantic checks
    ps = problems(
        """\
        ontology: shop
        objects:
          Customer:
            key: idd
            properties: {id: int}
          Order:
            key: id
            properties: {id: int}
        links:
          customer: {from: Order, to: Custmer, via: customer_id}
        """
    )
    by_line = {p.line: p.message for p in ps}
    assert "key 'idd'" in by_line[4]
    assert "no object type 'Custmer'" in by_line[10] and "'Customer'" in by_line[10]


def test_a_rule_that_reads_a_missing_path_or_a_bare_to_many_is_refused():
    bad = GOOD.replace('"params.amount <= total"', '"params.amont <= totl"')
    ps = problems(bad)
    assert any("no parameter 'amont'" in p.message for p in ps)
    bad = GOOD.replace('"params.amount <= total"', '"customer.orders.total > 0"')
    ps = problems(bad)
    assert any("to-many" in p.message and "count()" in p.message for p in ps)
    line = GOOD.splitlines().index('      - "params.amount <= total"') + 1
    assert [p.line for p in ps] == [line]


def test_a_rule_cannot_call_or_import_anything():
    bad = GOOD.replace('"params.amount <= total"', "\"__import__('os').system('x')\"")
    (p,) = problems(bad)
    assert "is not allowed" in p.message


def test_run_is_module_function_as_a_string_or_the_0_1_mapping():
    old = '{python: "shop.actions:refund"}'
    assert onto.load(textwrap.dedent(GOOD)).spec.actions["refund"].run == "shop.actions:refund"
    new = onto.load(textwrap.dedent(GOOD.replace(old, "shop.actions:refund")))
    assert new.spec.actions["refund"].run == "shop.actions:refund"
    (p,) = problems(GOOD.replace(old, "refund"))
    assert "run: module:function" in p.message


def test_a_link_takes_via_or_bind_and_via_must_be_a_property():
    ps = problems(GOOD.replace("via: customer_id", "via: buyer"))
    assert any("via 'buyer' is not a property of Order" in p.message for p in ps)
    ps = problems(GOOD.replace("via: customer_id, ", ""))
    assert any("exactly one of via" in p.message for p in ps)


def test_not_yaml_and_not_a_mapping_are_said_plainly():
    (p,) = problems("ontology: [unclosed\n")
    assert p.message.startswith("not YAML") and p.line
    (p,) = problems("- a\n- b\n")
    assert "must be a mapping" in p.message


def test_the_error_message_lists_every_problem_with_the_file():
    with pytest.raises(OntologyError) as err:
        onto.load("ontology: x\nobjects:\n  A: {key: id, properties: {id: nope}}\n")
    assert "1 problem in <ontology>" in str(err.value)
    assert "line 3" in str(err.value)


def test_the_core_imports_nothing_from_operonx():
    code = (
        "import sys, operonx_ontology as o; "
        "o.load(sys.argv[1]); "
        "bad = sorted(m for m in sys.modules if m.split('.')[0] in ('operonx', 'operonx_agents')); "
        "print(bad); sys.exit(1 if bad else 0)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code, str(EXAMPLES / "acme.yaml")], capture_output=True, text=True
    )
    assert out.returncode == 0, out.stdout + out.stderr


def test_version_matches_pyproject():
    text = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert f'version = "{onto.__version__}"' in text
