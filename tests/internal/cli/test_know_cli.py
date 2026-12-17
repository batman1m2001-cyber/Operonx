"""``operonx know``: the map, a card, a recipe, the list; an unknown name is answered with
the nearest, and exit 1."""

from __future__ import annotations

import pytest

from operonx import know
from operonx.cli import main as cli
from operonx.cli.know import main

pytestmark = pytest.mark.unit


def test_no_words_prints_the_map(capsys):
    assert main([]) == 0
    assert capsys.readouterr().out == know.render_map()


def test_a_kind_prints_its_card(capsys):
    """The card, then the options of its block (`LLMOp`) the card does not name."""
    assert main(["llm"]) == 0
    out = capsys.readouterr().out
    assert out == know.lookup("llm")[1]
    assert out.startswith(know.card("llm")) and "`LLMOp` the card does not name" in out


def test_a_recipe_by_its_words(capsys):
    assert main(["add", "an", "llm", "step"]) == 0
    assert capsys.readouterr().out == know.recipe("add an llm step")


def test_list_names_every_kind_and_recipe(capsys):
    assert main(["--list"]) == 0
    out = capsys.readouterr().out
    for kind in know.names()["kinds"]:
        assert kind in out
    for name in know.recipes():
        assert name in out


def test_an_unknown_name_suggests_the_nearest_and_exits_1(capsys):
    assert main(["stor"]) == 1
    assert "operonx know store" in capsys.readouterr().out


def test_it_is_a_subcommand_of_operonx(capsys):
    assert "know" in cli.DELEGATED
    assert cli.main(["know", "cache"]) == 0
    assert capsys.readouterr().out == know.card("cache")
