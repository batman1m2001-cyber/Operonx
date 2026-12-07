"""The run and score stores' formats are a contract (``docs/contracts/stores.md``):
other programs read them without importing operonx. This test fails on any change
to a format, so a change is made on purpose.

When it fails because you changed a store:

1. If a reader written for the old format would misread the new one (a column or
   key removed, renamed, or given another meaning), bump
   ``operonx.telemetry.formats.STORE_FORMAT_VERSION``. Adding one does not.
2. Rewrite the saved copy::

       uv run python -c "import json; from operonx.telemetry.formats import describe; \
       open('tests/internal/telemetry/golden/store_formats.json', 'w', newline='\n').write(\
       json.dumps(describe(), indent=2, sort_keys=True) + '\n')"

3. Update ``docs/contracts/stores.md`` and say it in ``CHANGELOG.md``.
"""

from __future__ import annotations

import json
from pathlib import Path

from operonx.telemetry.formats import STORE_FORMAT_VERSION, describe

GOLDEN = Path(__file__).parent / "golden" / "store_formats.json"


def test_the_store_formats_are_the_saved_ones():
    saved = json.loads(GOLDEN.read_text(encoding="utf-8"))
    now = describe()
    for part in sorted(set(saved) | set(now)):
        assert now.get(part) == saved.get(part), (
            f"the {part!r} format changed: see this test's docstring for what to do"
        )


def test_the_version_is_the_saved_one():
    assert (
        json.loads(GOLDEN.read_text(encoding="utf-8"))["store_format_version"]
        == STORE_FORMAT_VERSION
    )
