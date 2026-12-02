"""Every snippet in this package's guide (operonx_ontology/guide/*.md) runs."""

from __future__ import annotations

from pathlib import Path

import pytest

# One child interpreter per snippet. Run with -m slow.
pytestmark = pytest.mark.slow

GUIDE = Path(__file__).resolve().parents[1] / "operonx_ontology" / "guide"
PAGES = sorted(GUIDE.glob("[0-9]*.md"))


@pytest.mark.parametrize("page", PAGES, ids=[p.name for p in PAGES])
def test_every_snippet_on_the_page_runs(page: Path, tmp_path: Path):
    from operonx.guide.testing import run_page

    assert run_page(page, tmp_path), f"{page.name} has no runnable snippet"


def test_the_guide_is_registered():
    text = (GUIDE.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert 'ontology = "operonx_ontology.guide"' in text
