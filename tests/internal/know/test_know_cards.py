"""The cards, recipes and map of ``operonx.know``: their parts, their sizes, and that what
they say about a kind is what the registry (``operonx.core.kinds``) says.

Sizes are in tokens, approximated as characters / 4 (``operonx.know.tokens``): a card as
shown (its generated parts written in) at most 400, the map at most 1,500.
"""

from __future__ import annotations

import ast
import re

import pytest
import yaml

from operonx import know
from operonx.core.kinds import KINDS, resolve_class

pytestmark = pytest.mark.unit

KIND_NAMES = [k.name for k in KINDS]
BY_NAME = {k.name: k for k in KINDS}
CATEGORIES = {k.resource_category for k in KINDS if k.resource_category}
#: The fixed parts of a card, in order (the first, what it is, is the text under the title).
PARTS = ["## Use when", "## Not when", "## Ports", "## Config", "## Example", "## Pitfalls",
         "## Neighbours"]  # fmt: skip
RECIPES = [
    "add an llm step", "add a check that ends a graph early", "add a branch and join it",
    "add a store and its operations", "call an outside API", "open an http endpoint",
    "open a websocket stream", "add a job over a list", "add a job that drains a queue",
    "run a job on a clock", "handle a failure", "share state in a run",
    "declare the project", "move a 1.57 project", "write a command-line program",
    "run a case through model stages", "start a project from a spec",
]  # fmt: skip
FENCE = re.compile(r"^```(\w+)([^\n]*)\n(.*?)^```\s*$", re.S | re.M)


def _source(kind: str) -> str:
    return know.card_path(kind).read_text(encoding="utf-8")


# -- what there is ----------------------------------------------------------------------


def test_one_card_per_kind_and_the_groups_hold_every_kind_once():
    assert sorted(p.stem for p in know.CARDS.glob("*.md")) == sorted(KIND_NAMES)
    grouped = [k for _, ks in know.GROUPS for k in ks]
    assert sorted(grouped) == sorted(KIND_NAMES) and len(grouped) == len(set(grouped))


def test_every_recipe_the_plan_names_is_there():
    assert sorted(know.recipes()) == sorted(RECIPES)


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_a_card_has_its_parts_in_order(kind):
    text = know.card(kind)
    title, first = text.split("\n\n", 2)[:2]
    assert title == f"# {kind}" and first.strip(), "a title, then what it is"
    at = [text.find(f"\n{part}") for part in PARTS]
    assert -1 not in at, [p for p, i in zip(PARTS, at) if i == -1]
    assert at == sorted(at)


@pytest.mark.parametrize("name", RECIPES)
def test_every_step_of_a_recipe_is_easy_or_hard(name):
    steps = [ln for ln in know.recipe(name).splitlines() if re.match(r"\d+\. ", ln)]
    assert len(steps) >= 3
    for step in steps:
        assert re.match(r"\d+\. \[(easy|hard)\] ", step), step


def test_every_file_is_ascii_so_any_console_prints_it():
    for path in [know.MAP, *know.CARDS.glob("*.md"), *know.RECIPES.glob("*.md")]:
        path.read_bytes().decode("ascii")
    know.render_map().encode("ascii")


# -- sizes (tokens = characters / 4) ----------------------------------------------------


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_a_card_as_shown_is_400_tokens_or_less(kind):
    assert know.tokens(know.card(kind)) <= 400


def test_the_map_is_1500_tokens_or_less():
    assert know.tokens(know.render_map()) <= 1500


def test_tokens_is_characters_over_four():
    assert know.tokens("x" * 400) == 100


# -- the registry is the one source -----------------------------------------------------


def test_the_map_has_one_line_per_kind_from_the_registry_and_the_three_rules():
    shown = know.render_map()
    for kind in KIND_NAMES:
        assert know.kind_line(kind) in shown
    assert BY_NAME["llm"].description in shown
    for rule in ("One kind per block", "Glue belongs to the block", "A REST route is not a flow"):
        assert rule in shown


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_a_card_types_no_fact_the_registry_owns(kind):
    """Ports, verbs, tier, resource category and built-on are written in when the card
    is shown, never typed in its file."""
    text = _source(kind)
    assert text.count(know.FACTS) == 1
    assert "## Ports" not in text and "## Neighbours" not in text
    for label in ("Verbs:", "Tier:", "Built on:", "Ports:", "verbs:", "built on:"):
        assert label not in text, label
    shown = know.card(kind)
    k = BY_NAME[kind]
    assert f"verbs: {', '.join(k.verbs) or '-'}" in shown
    if k.resource_category:
        assert f"`{k.resource_category}:<name>`" in shown
    if k.status == "planned":
        assert "PLANNED" in text and "PLANNED" in shown


def _classes():
    """Each class's short name: ``(kind, KindClass)``."""
    out = {}
    for kind in KINDS:
        for kc in kind.classes:
            out[kc.name.rpartition(".")[2]] = (kind, kc)
    return out


def _out_ports(kind, kc, verb):
    cls = resolve_class(kc.name)
    if cls is None:
        return None
    ports = cls.static_ports()
    if ports is None and kind.verbs:
        ports = cls.static_ports(verb or kind.class_verbs(kc)[0])
    return None if ports is None else set(ports["out"])


def _examples(path):
    for m in FENCE.finditer(path.read_text(encoding="utf-8")):
        yield m.group(1), m.group(2), m.group(3)


PAGES = sorted(know.CARDS.glob("*.md")) + sorted(know.RECIPES.glob("*.md"))


@pytest.mark.parametrize("page", PAGES, ids=[f"{p.parent.name}/{p.stem}" for p in PAGES])
def test_what_an_example_says_of_a_block_the_registry_has(page):
    """A verb, a resource category, and an output read off a block (``x["port"]``) in an
    example are the registry's."""
    _check_page(page)


@pytest.mark.parametrize(
    "bad",
    [
        'x = CacheOp.of(resource="cache:main", verb="peek", key="k")',
        'x = CacheOp.of(resource="kache:main", verb="get", key="k")',
        'x = CacheOp.of(resource="cache:main", verb="get", key="k")\ny = x["found"]',
        'x = OcrOp.of(resource="ocr:r", image=b"")\ny = x["words"]',
    ],
)
def test_the_registry_check_fails_on_a_verb_category_or_port_it_does_not_have(bad, tmp_path):
    page = tmp_path / "bad.md"
    page.write_text(f"# bad\n\n```python\n{bad}\n```\n", encoding="utf-8")
    with pytest.raises(AssertionError):
        _check_page(page)


def _field_outputs(fields) -> set:
    """The outputs an llm block's ``fields=`` list adds: ``"a.b as c: str"`` gives ``c``,
    ``"a.b: str"`` gives ``b`` (``operonx.providers.parsing.ExtractField``)."""
    if not isinstance(fields, (ast.List, ast.Tuple)):
        return set()
    out = set()
    for item in fields.elts:
        if isinstance(item, ast.Constant) and isinstance(item.value, str):
            path = item.value.split(":")[0].strip().rstrip("?")
            out.add(path.split(" as ")[-1].strip().rstrip("?").split(".")[-1])
    return out


def _check_page(page):
    classes = _classes()
    for lang, info, body in _examples(page):
        if lang == "yaml" and "file=gen.yaml" not in info:  # resources.yaml
            for key in yaml.safe_load(body) or {}:
                assert key.split(":")[0] in CATEGORIES, (page.name, key)
            continue
        if lang != "python":
            continue
        made = {}  # variable -> (kind, class, verb)
        for node in ast.walk(ast.parse(body)):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    v = kw.value
                    if kw.arg == "resource" and isinstance(v, ast.Constant) and ":" in v.value:
                        assert v.value.split(":")[0] in CATEGORIES, (page.name, v.value)
            if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)):
                continue
            func = node.value.func
            if not (isinstance(func, ast.Attribute) and func.attr == "of"):
                continue
            name = getattr(func.value, "id", None)
            if name not in classes:
                continue
            kind, kc = classes[name]
            verb = next((kw.value.value for kw in node.value.keywords if kw.arg == "verb"), None)
            if verb is not None:
                assert verb in kind.class_verbs(kc), (page.name, name, verb)
            fields = next((kw.value for kw in node.value.keywords if kw.arg == "fields"), None)
            for target in node.targets:
                if isinstance(target, ast.Name):
                    made[target.id] = (kind, kc, verb, _field_outputs(fields))
        for node in ast.walk(ast.parse(body)):
            if (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Name)
                and node.value.id in made
                and isinstance(node.slice, ast.Constant)
            ):
                *block, extra = made[node.value.id]
                outs = _out_ports(*block)
                if outs is not None:
                    outs = set(outs) | extra
                    assert node.slice.value in outs, (page.name, node.value.id, node.slice.value)


def test_a_card_names_only_kinds_as_neighbours():
    for kind in KIND_NAMES:
        found = know.NEIGHBOURS.search(_source(kind))
        assert found, kind
        for n in found.group(1).split(","):
            assert n.strip() in BY_NAME, (kind, n)


# -- looking up -------------------------------------------------------------------------


def test_lookup_finds_a_kind_a_recipe_and_words_and_suggests_the_nearest():
    found, text = know.lookup("llm")  # the card, then the options of LLMOp it does not name
    assert found and text.startswith(know.card("llm")) and "`LLMOp` the card does not" in text
    assert know.lookup("add an llm step") == (True, know.recipe("add an llm step"))
    assert know.lookup("Call an outside API")[0]
    found, text = know.lookup("job")
    assert found and "add a job over a list" in text and "run a job on a clock" in text
    found, text = know.lookup("lmm")
    assert not found and "operonx know llm" in text
    assert know.lookup("") == (True, know.render_map())


def test_a_class_a_function_or_a_word_finds_the_page_that_teaches_it():
    """What a model asks after reading the code it is to write: ``operonx know Retry``."""
    assert know.lookup("EmbeddingOp")[1].startswith(know.card("embed"))
    assert know.lookup("retry") == (True, know.recipe("handle a failure"))
    assert know.lookup("cli") == (True, know.recipe("write a command-line program"))
    # a public name is answered from the code, and points at the page that teaches it
    for name, page in [
        ("Timeout", "handle a failure"),
        ("StoreConfig", "add a store and its operations"),
        ("bootstrap", "write a command-line program"),
    ]:
        found, text = know.lookup(name)
        assert found and f"How it is used: `operonx know {page}`" in text, name


def test_words_no_title_holds_find_the_page_whose_also_words_hold_them():
    """Round r5: `operonx know usage cost tokens of a job run embedding` found nothing, and
    B read the library's source for the run record's usage."""
    found, text = know.lookup("usage cost tokens of a job run embedding")
    assert found and text == know.recipe("add a job over a list")
    found, text = know.lookup("lmm")
    assert not found


def test_the_words_a_page_is_also_found_by_are_never_shown():
    for kind in KIND_NAMES:
        assert "<!-- also" not in know.card(kind), kind
    for name in know.recipes():
        assert "<!-- also" not in know.recipe(name), name


def test_every_lookup_the_map_and_the_recipes_name_is_found():
    pages = [know.render_map()] + [know.recipe(r) for r in know.recipes()]
    for text in pages:
        for name in re.findall(r"`operonx know ([A-Za-z0-9 .]+)`", text):
            if name.isupper():  # KIND, RECIPE, WORD: placeholders
                continue
            assert know.lookup(name)[0], name


def test_how_a_graph_shares_a_value_is_found_by_its_words():
    asked = ["reducers", "allow_race", "shared variable", "declare a variable shared by the graph"]
    for words in asked:
        found, text = know.lookup(words)
        assert found and text.startswith("# share state in a run"), words


def test_parent_names_declare_and_the_page_that_teaches_it():
    found, text = know.lookup("PARENT")
    assert found and "PARENT.declare" in text and "operonx know share state in a run" in text


def test_the_words_of_shared_state_take_no_other_question():
    found, text = know.lookup("environment variable")
    assert found and text.startswith("# write a command-line program")
