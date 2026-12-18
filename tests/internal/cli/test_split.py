"""``operonx split``: a one-file command-line program laid out by flow, by AST and text only,
checked by building its graphs before and after."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from operonx.cli import split as split_mod
from operonx.cli.split import main

pytestmark = pytest.mark.unit

PROGRAM = '''"""Notes: two flows over one store."""

import argparse
import json
import os
import sys

from operonx import END, START, Store, graph, transform

PREFIX = "n:"

NOTES = Store("notes", "Notes kept.", resource="store:main", tables=["notes"],
              schema="create table if not exists notes (k text primary key, v text);")


@NOTES.writes(idempotent=True)
def keep(db, key: str, text: str) -> int:
    db.execute("insert or replace into notes values (?, ?)", (key, text))
    return 1


@NOTES.reads
def look(db, key: str) -> str:
    row = db.execute("select v from notes where k = ?", (key,)).fetchone()
    return row[0] if row else ""


def clean(text):
    return text.strip().lower()


# the key a note is kept under
def key_of(text):
    return PREFIX + clean(text)


@transform
def prepare(text: str) -> dict:
    return {"key": key_of(text), "text": clean(text)}


@transform
def shape(key: str) -> dict:
    return {"key": clean(key)}


@graph
def add(text):
    p = prepare(text=text)
    k = keep(key=p["key"], text=p["text"])
    START >> p >> k >> END


@graph
def find(key):
    s = shape(key=key)
    got = look(key=s["key"])
    START >> s >> got >> END


def main(argv=None):
    ap = argparse.ArgumentParser(prog="notes.py")
    ap.add_argument("command", choices=["add", "find"])
    args = ap.parse_args(argv)
    flow = add if args.command == "add" else find
    print(json.dumps({"graph": flow.__name__}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def _project(tmp_path: Path, program: str = PROGRAM, newline: str = "\n") -> Path:
    root = tmp_path / "notes"
    root.mkdir()
    (root / "operonx.toml").write_text('[project]\nname = "notes"\n')
    (root / "resources.yaml").write_text("store:main: {api_type: sqlite, path: data/notes.db}\n")
    (root / "notes.py").write_bytes(program.replace("\n", newline).encode("utf-8"))
    return root


def _text(root: Path, rel: str) -> str:
    return (root / rel).read_text(encoding="utf-8")


def test_a_program_is_laid_out_by_flow_and_still_builds(tmp_path, capsys):
    root = _project(tmp_path, newline="\r\n")
    original = (root / "notes.py").read_bytes()

    assert main([str(root)]) == 0
    out = capsys.readouterr().out
    for rel in (
        "notes.py",
        "src/add.py",
        "src/find.py",
        "src/_shared/stores.py",
        "src/_shared/common.py",
    ):
        assert f"{rel}: " in out, out
    assert "build: 2 of 2 graph(s) build, as before" in out
    assert sorted(p.relative_to(root).as_posix() for p in (root / "src").rglob("*.py")) == [
        "src/_shared/common.py",
        "src/_shared/stores.py",
        "src/add.py",
        "src/find.py",
    ]
    assert (root / ".operonx" / "split" / "notes.py.orig").read_bytes() == original

    # the line ends of the entry are kept, in every file written
    for p in [root / "notes.py", *(root / "src").rglob("*.py")]:
        data = p.read_bytes()
        assert data.count(b"\r\n") == data.count(b"\n"), p

    entry = _text(root, "notes.py")
    assert entry.startswith('"""Notes: two flows over one store."""\n\nimport argparse\n')
    assert "import os" not in entry  # unused: dropped
    assert "from operonx import" not in entry
    assert "from src.add import add\nfrom src.find import find\n" in entry
    assert "def main(argv=None):" in entry and 'if __name__ == "__main__":' in entry
    assert "def clean" not in entry and "NOTES" not in entry

    add = _text(root, "src/add.py")
    assert "from operonx import END, START, graph, transform\n" in add
    assert "from src._shared.common import clean\n" in add
    assert "from src._shared.stores import keep\n" in add
    assert 'PREFIX = "n:"' in add  # a constant one flow uses goes with it
    assert "# the key a note is kept under\ndef key_of(text):" in add  # the comment survives
    assert add.index("def prepare") < add.index("def add")
    assert "import os" not in add and "import json" not in add

    find = _text(root, "src/find.py")
    assert "from src._shared.stores import look\n" in find
    assert "PREFIX" not in find and "key_of" not in find

    stores = _text(root, "src/_shared/stores.py")
    assert "from operonx import Store\n" in stores
    assert "NOTES = Store(" in stores and "def keep" in stores and "def look" in stores
    assert "from src." not in stores  # the lowest layer

    common = _text(root, "src/_shared/common.py")
    assert "def clean(text):" in common and "import" not in common

    # the split program imports and runs: its __main__ still works
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    ran = subprocess.run(
        [sys.executable, "notes.py", "find"],
        cwd=root,
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert ran.returncode == 0, ran.stderr
    assert '"graph": "find"' in ran.stdout
    assert split_mod._built(root) == {"add": (True, ""), "find": (True, "")}


def _large() -> str:
    """One graph of eight blocks, 30 lines each: its file would be past 250 lines."""
    pad = "".join(f"    v{i} = text\n" for i in range(26))
    blocks, wires = "", ""
    for n in range(8):
        helper = "only3" if n == 3 else "tidy"
        blocks += f"\n\n@transform\ndef step{n}(text: str) -> dict:\n{pad}"
        blocks += '    return {"text": ' + helper + "(text)}\n"
        source = "text" if n == 0 else f's{n - 1}["text"]'
        wires += f"    s{n} = step{n}(text={source})\n"
    chain = " >> ".join(f"s{n}" for n in range(8))
    head = '"""Big: one long flow."""\n\nimport sys\n\n'
    head += "from operonx import END, START, graph, transform\n\n\n"
    head += "def tidy(text):\n    return text.strip()\n\n\n"
    head += "def only3(text):\n    return tidy(text).lower()\n"
    tail = f"\n\n@graph\ndef big(text):\n{wires}    START >> {chain} >> END\n\n\n"
    tail += "def main(argv=None):\n    print(big.__name__)\n    return 0\n\n\n"
    tail += 'if __name__ == "__main__":\n    sys.exit(main())\n'
    return head + blocks + tail


def test_a_large_graph_becomes_a_folder_by_stage(tmp_path, capsys):
    root = _project(tmp_path, _large())
    assert main([str(root)]) == 0
    out = capsys.readouterr().out
    assert "over 250 lines" not in out and "1 of 1 graph(s) build, as before" in out
    made = sorted(p.relative_to(root / "src").as_posix() for p in (root / "src").rglob("*.py"))
    assert made[:2] == ["big/__init__.py", "big/common.py"] and len(made) >= 4
    assert "big/step0.py" in made  # a stage file is named after its first block
    graph_file = _text(root, "src/big/__init__.py")
    assert "def big(text):" in graph_file and "def step0" not in graph_file
    assert "from src.big.step0 import" in graph_file
    assert "def tidy(text):" in _text(root, "src/big/common.py")  # every stage uses it
    with3 = next(r for r in made if "def step3" in _text(root, f"src/{r}"))
    assert "def only3(text):" in _text(root, f"src/{with3}")  # one stage alone uses it
    assert "from src.big.common import tidy" in _text(root, f"src/{with3}")
    assert "from src.big import big" in _text(root, "notes.py")


def test_dry_run_writes_nothing(tmp_path, capsys):
    root = _project(tmp_path)
    before = sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))
    assert main([str(root), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "src/add.py: " in out and "dry run: nothing written" in out
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*")) == before
    assert (root / "notes.py").read_text() == PROGRAM


@pytest.mark.parametrize(
    "change, said",
    [
        (('PREFIX = "n:"\n', 'PREFIX = "n:"\nprint(PREFIX)\n'), "a top-level expr statement"),
        (
            ("    return text.strip().lower()", "    global PREFIX\n    return text.strip()"),
            "uses global PREFIX",
        ),
        (('PREFIX = "n:"\n', 'PREFIX = "n:"\nPREFIX = "m:"\n'), "PREFIX is bound twice"),
        (("import json\n", "import json\nfrom os.path import *\n"), "from os.path import *"),
        (('PREFIX = "n:"\n', 'PREFIX = "n:"; OTHER = 1\n'), "two statements on one line"),
    ],
)
def test_what_cannot_be_placed_is_refused_and_nothing_written(tmp_path, capsys, change, said):
    program = PROGRAM.replace(*change)
    assert program != PROGRAM
    root = _project(tmp_path, program)
    assert main([str(root)]) == 2
    err = capsys.readouterr().err
    assert said in err and "notes.py:" in err, err
    assert not (root / "src").exists() and not (root / ".operonx").exists()
    assert (root / "notes.py").read_text() == program


def test_a_program_already_laid_out_is_refused(tmp_path, capsys):
    root = _project(tmp_path)
    (root / "src").mkdir()
    (root / "src" / "flow.py").write_text("X = 1\n")
    assert main([str(root)]) == 2
    assert "already laid out" in capsys.readouterr().err
    assert (root / "notes.py").read_text() == PROGRAM


def test_a_failed_check_restores_the_original(tmp_path, capsys, monkeypatch):
    root = _project(tmp_path)
    original = (root / "notes.py").read_bytes()
    monkeypatch.setattr(split_mod, "_built", lambda root: {})
    monkeypatch.setattr(split_mod, "_verify", lambda *a: "the graphs do not build as before")
    assert main([str(root)]) == 1
    assert "the graphs do not build as before" in capsys.readouterr().err
    assert (root / "notes.py").read_bytes() == original
    assert not (root / "src").exists()


def test_split_is_a_subcommand():
    from operonx.cli.main import DELEGATED

    assert DELEGATED["split"][0] == "operonx.cli.split"
