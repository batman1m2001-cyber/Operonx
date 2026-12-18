"""Every example in a card or a recipe (operonx/know) runs, as the guide's do.

The harness is the guide's (`operonx.guide.testing.run_page`): a ```yaml file=...
fence is written, a ```python fence is run in its own process, ``norun`` skips one. A
page that needs a package operonx does not depend on says so (``<!-- requires: ... -->``)
and runs only where it is installed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from operonx import know
from operonx.guide.testing import requires, run_page

pytestmark = pytest.mark.slow

PAGES = sorted(know.CARDS.glob("*.md")) + sorted(know.RECIPES.glob("*.md"))

#: Pages whose example is marked ``norun``: it needs a server the tests do not have.
NOT_RUN = {
    "cards/embed.md",  # an embedding server
    "cards/rerank.md",  # a rerank server
    "cards/http.md",  # the API outside
    "cards/auth.md",  # the token server
}


def _id(page: Path) -> str:
    return f"{page.parent.name}/{page.name}"


@pytest.mark.parametrize("page", PAGES, ids=[_id(p) for p in PAGES])
def test_every_example_runs(page: Path, tmp_path: Path, fake_llm):
    for module in requires(page):
        pytest.importorskip(module, reason=f"{page.name} needs {module}")
    ran = run_page(page, tmp_path, llm_url=fake_llm)
    if page.parent.name == "cards":
        assert ran or _id(page) in NOT_RUN, f"{_id(page)} has no example that runs"
    assert not (ran and _id(page) in NOT_RUN), f"{_id(page)} runs now: take it off NOT_RUN"
