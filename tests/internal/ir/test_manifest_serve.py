"""What puts work into a graph is declared in Python (``ServiceOp``), not in ``operonx.toml``.

``[[serve]]`` was removed in operonx 2: the IR reads the file through core, which refuses
the block with what to write instead. A project that serves nothing declares nothing.
"""

from __future__ import annotations

import pytest

from operonx.ir import Manifest, ManifestError

pytestmark = pytest.mark.unit

BASE = """
[project]
name = "demo"

[[graph]]
name = "pipeline"
entry = "mod:build"
"""


def _write(tmp_path, body):
    (tmp_path / "operonx.toml").write_text(BASE + body, encoding="utf-8")
    return tmp_path


def test_absent_serve_is_fine(tmp_path):
    """A project that serves nothing declares nothing."""
    m = Manifest.load(_write(tmp_path, ""))
    assert m.serves == ()


def test_a_serve_block_is_refused(tmp_path):
    body = '\n[[serve]]\nkind = "http"\npath = "/x"\ngraph = "mod:build"\n'
    with pytest.raises(ManifestError, match=r"\[\[serve\]\] was removed in operonx 2.*ServiceOp\("):
        Manifest.load(_write(tmp_path, body))
