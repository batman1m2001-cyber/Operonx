"""``operonx map``: each file's top-level definitions with their lines, read from the AST; the
project is never imported."""

from __future__ import annotations

import json
import sys
import textwrap

import pytest

import operonx
from operonx.cli import main as cli
from operonx.cli.map import OP_DECORATORS, main

pytestmark = pytest.mark.unit

APP = """\
import argparse
from operonx import START, END, Store, graph, transform
from operonx.core.ops import if_
from operonx.providers.ops import EmbeddingOp

from helpers import helper

raise SystemExit("the project was imported")

NOTES = Store("notes", "Notes.", resource="store:main")


@transform
def rank(entries, embedding, *, top_k=3):
    return {"ranked": entries[:top_k]}


@NOTES.reads
def load_side(db, key: str) -> dict:
    return {}


@graph
def search(query, top_k):
    side = load_side(key=query)
    emb = EmbeddingOp.of(resource="embed:bge", text=query)
    ranked = rank(entries=side["rows"], embedding=emb["embedding"], top_k=top_k)
    br = if_(ranked["ok"], helper).else_(rank)
    START >> side >> emb >> ranked >> br >> END
    len(query)


class Holder:
    pass


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers()
    sub.add_parser("ingest")
    sub.add_parser("search")
    return 0


if __name__ == "__main__":
    main()
"""

HELPERS = """\
def helper(x, *rest, **options):
    return x
"""

RESOURCES = """\
store:main: {api_type: sqlite, path: secret-path.db}
embed:bge: {api_type: openai, api_key: SECRET-VALUE}
"""

EXPECTED = """\
app.py (46 lines)
  L13-15  transform rank(entries, embedding, *, top_k)
  L18-20  NOTES.reads load_side(db, key)
  L23-30  graph search(query, top_k)
    uses: load_side, EmbeddingOp, rank, if_, helper
  L33-34  class Holder
  L37-42  main: commands ingest, search
broken.py: cannot parse (line 2)
helpers.py (2 lines)
  L1-2  def helper(x, *rest, **options)
resources.yaml: store:main, embed:bge
operonx.toml: [project] name = sample
"""


@pytest.fixture
def project(tmp_path):
    (tmp_path / "app.py").write_text(APP, encoding="utf-8")
    (tmp_path / "helpers.py").write_text(HELPERS, encoding="utf-8")
    (tmp_path / "broken.py").write_text("x = 1\ndef broken(:\n    pass\n", encoding="utf-8")
    (tmp_path / "resources.yaml").write_text(RESOURCES, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text('[project]\nname = "sample"\n', encoding="utf-8")
    for skipped in ("tests", ".venv/lib", "scratch", "__pycache__", "assets"):
        (tmp_path / skipped).mkdir(parents=True)
        (tmp_path / skipped / "hidden.py").write_text("def hidden():\n    pass\n")
    return tmp_path


def test_the_outline_of_a_project(project, capsys):
    assert main([str(project)]) == 0
    out = capsys.readouterr().out
    assert out == EXPECTED
    assert "hidden" not in out and "SECRET" not in out and "secret-path" not in out


def test_the_project_is_never_imported(project, capsys):
    """app.py raises at import; the map runs and no module of the project is loaded."""
    assert main([str(project)]) == 0
    assert "app" not in sys.modules and "helpers" not in sys.modules
    assert "graph search" in capsys.readouterr().out


def test_one_file_only(project, capsys):
    assert main([str(project), "--file", "helpers.py"]) == 0
    assert (
        capsys.readouterr().out == "helpers.py (2 lines)\n  L1-2  def helper(x, *rest, **options)\n"
    )
    assert main(["--file", str(project / "app.py")]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].endswith("app.py (46 lines)") and "helpers" not in out


def test_json_is_the_same_outline(project, capsys):
    assert main([str(project), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [f["path"] for f in data["files"]] == ["app.py", "broken.py", "helpers.py"]
    app, broken, _ = data["files"]
    assert broken == {
        "path": "broken.py",
        "lines": 3,
        "items": [],
        "error": "cannot parse (line 2)",
    }
    search = next(i for i in app["items"] if i["name"] == "search")
    assert search == {
        "kind": "graph",
        "name": "search",
        "start": 23,
        "end": 30,
        "params": ["query", "top_k"],
        "uses": ["load_side", "EmbeddingOp", "rank", "if_", "helper"],
    }
    assert data["resources"] == ["store:main", "embed:bge"] and data["project"] == "sample"


def test_long_lines_are_cut_and_aliases_followed(tmp_path, capsys):
    params = ", ".join(f"parameter_{i}" for i in range(20))
    (tmp_path / "wide.py").write_text(
        textwrap.dedent(
            f"""\
            import operonx as ox
            from operonx import check as gate


            @gate
            def ok(x):
                return True


            @ox.graph
            def wide({params}):
                return ox.LLMOp.of(x=ok(x=parameter_0))
            """
        ),
        encoding="utf-8",
    )
    assert main([str(tmp_path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1] == "  L5-7  check ok(x)"
    assert lines[2].startswith("  L10-12  graph wide(parameter_0, ") and lines[2].endswith(", ...)")
    assert len(lines[2]) <= 110
    assert lines[3] == "    uses: LLMOp, ok"


def test_the_op_decorators_are_operonx_exports():
    assert set(OP_DECORATORS) | {"graph"} <= set(operonx.__all__)


def test_it_is_a_subcommand_of_operonx(project, capsys):
    assert "map" in cli.DELEGATED
    assert cli.main(["map", str(project)]) == 0
    assert capsys.readouterr().out == EXPECTED
