"""`[[serve]]` was removed in operonx 2: a manifest that still has one is refused,
naming the file and what to write instead; one without it loads as before."""

from __future__ import annotations

import pytest

from operonx.app.manifest import Manifest, ManifestError

pytestmark = pytest.mark.unit

WITH_SERVE = """
[project]
name = "old"

[[serve]]
name = "score"
kind = "http"
path = "/score"
graph = "scorer:score_flow"
"""

WITHOUT = """
[project]
name = "new"
app = "app.main:APP"

[[graph]]
name = "score_flow"
entry = "scorer:score_flow"

[tracing]
sinks = ["local"]
"""


def _load(tmp_path, text, name="operonx.toml"):
    path = tmp_path / name
    path.write_text(text)
    return Manifest.from_file(path)


def test_a_serve_block_is_refused_with_what_to_write_instead(tmp_path):
    with pytest.raises(ManifestError) as caught:
        _load(tmp_path, WITH_SERVE)
    text = str(caught.value)
    assert "operonx.toml" in text and "removed in operonx 2" in text
    assert "ServiceOp(" in text and "@operon" in text and "[project] app" in text


def test_a_manifest_without_serve_blocks_loads(tmp_path):
    m = _load(tmp_path, WITHOUT)
    assert m.serves == () and [g.name for g in m.graphs] == ["score_flow"]
