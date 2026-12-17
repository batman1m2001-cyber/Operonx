"""gen.yaml read and checked: each problem one line with its place and its fix; the
requirements cut into items for `req:` to point at; the vocabulary and the work packets
small enough to hand a session whole."""

from __future__ import annotations

import statistics
import textwrap
from pathlib import Path

import pytest

from operonx.gen import load
from operonx.gen.emit import owned_nodes
from operonx.gen.outline import outline, tokens
from operonx.gen.packets import packet
from operonx.gen.schema import SECTIONS, STEP_KINDS, explain

pytestmark = pytest.mark.unit

SPECS = Path(__file__).parent / "specs"

REQ = """\
# Thing

## 1. Input

Read a number.

## 2. Output

Print it doubled.

### 2.1 Format

As JSON.
"""

GOOD = """\
project: thing
program: thing.py
requirements: REQ.md
graphs:
  double:
    req: [1, 2]
    in: {n: int}
    out: {result: str}
    steps:
      - a: {transform: twice, in: {n: n}, out: {m: int}, req: [2]}
      - b: {transform: show, in: {m: a.m}, out: {result: str}, req: [2.1]}
commands:
  run: {args: {--n: int!}, graph: double, req: [1]}
"""


def problems(tmp_path: Path, spec: str, req: str = REQ) -> list:
    (tmp_path / "REQ.md").write_text(req, encoding="utf-8")
    (tmp_path / "gen.yaml").write_text(textwrap.dedent(spec), encoding="utf-8")
    return load(tmp_path / "gen.yaml").problems


def test_a_good_spec_has_no_problem(tmp_path):
    assert problems(tmp_path, GOOD) == []
    loaded = load(tmp_path / "gen.yaml")
    assert loaded.uncovered == [] and loaded.unexplained == []


@pytest.mark.parametrize(
    "old, new, line, says",
    [
        ("req: [2]}", "req: [2], colour: red}", 10, "no field `colour`"),
        (
            "in: {n: n}, out: {m: int}",
            "in: {n: b.result}, out: {m: int}",
            10,
            "move this step after it",
        ),
        ("req: [1, 2]", "req: [1, 2.2]", 6, "did you mean 2.1"),
        ("graph: double,", "graph: doubel,", 13, "double"),
        ("program: thing.py\n", "", 1, "`program: <entry>.py`"),
        (
            "out: {result: str}\n    steps",
            "out: {total: str}\n    steps",
            8,
            "not given by its last step",
        ),
        ("- b: {transform: show,", "- yes: {transform: show,", 11, "quote it"),
        ("--n: int!", "--n: integer!", 13, "int"),
    ],
)
def test_each_problem_is_one_line_with_its_place_and_fix(tmp_path, old, new, line, says):
    assert old in GOOD
    found = problems(tmp_path, GOOD.replace(old, new))
    assert any(p.startswith(f"gen.yaml:{line}: ") and says in p for p in found), found


def test_connected_nodes_must_fit_their_types(tmp_path):
    spec = GOOD.replace(
        "graphs:\n",
        """\
resources:
  store:main: {api_type: sqlite, path: data/t.db}
stores:
  nums:
    resource: store:main
    tables: {nums: {n: int key}}
    reads: {by_n: {from: nums, where: [n], one: true}}
graphs:
""",
    ).replace(
        "out: {m: int}, req: [2]}",
        "out: {m: str}, req: [2]}\n      - row: {store: nums.by_n, in: {n: a.m}}",
    )
    found = problems(tmp_path, spec)
    assert any(
        "step row: n wants int, gets str from a.m; declare a.m as int" in p for p in found
    ), found


def test_a_resource_its_config_refuses_is_found_before_writing(tmp_path):
    spec = GOOD.replace(
        "graphs:\n", "resources:\n  llm:fast: {api_type: vllm, base_url: http://x/v1}\ngraphs:\n"
    )
    found = problems(tmp_path, spec)
    assert any(p.startswith("gen.yaml:5: llm:fast: ") and "api_key" in p for p in found), found


def test_uncovered_items_and_unexplained_nodes_are_listed(tmp_path):
    spec = GOOD.replace("req: [1, 2]", "req: [1]").replace(
        "out: {m: int}, req: [2]}", "out: {m: int}}"
    )
    spec = spec.replace("req: [2.1]}", "req: [L9]}")
    assert problems(tmp_path, spec) == []
    loaded = load(tmp_path / "gen.yaml")
    assert [u.split(" (")[0] for u in loaded.uncovered] == ["REQ.md 2.1 '2.1 Format'"]
    assert loaded.unexplained == ["gen.yaml:10: step a has no req:"]
    ignored = spec.replace("requirements: REQ.md", "requirements: {file: REQ.md, ignore: [2.1]}")
    assert problems(tmp_path, ignored) == [] and load(tmp_path / "gen.yaml").uncovered == []


def test_the_outline_numbers_headings_and_the_title_is_item_0(tmp_path):
    (tmp_path / "REQ.md").write_text(REQ, encoding="utf-8")
    ol = outline(tmp_path / "REQ.md")
    assert [i.id for i in ol.items] == ["0", "1", "2", "2.1"]
    assert ol.by_id["2"].children == ["2.1"]
    assert ol.excerpt("2").splitlines() == [
        "## 2. Output",
        "",
        "Print it doubled.",
        "",
        "### 2.1 Format",
        "",
        "As JSON.",
    ]
    assert ol.excerpt("L5") == "Read a number."
    assert ol.covered_by("2") == {"2", "2.1"}
    text = ol.render()
    assert text.splitlines()[0].startswith("REQ.md: 13 lines")
    assert "2.1" in text and "L11-13" in text


def test_a_document_with_no_heading_is_cut_into_line_blocks(tmp_path):
    body = "\n".join(
        f"Line {n} of the ticket." + ("\n" if n % 10 == 0 else "") for n in range(1, 91)
    )
    (tmp_path / "ticket.txt").write_text(body, encoding="utf-8")
    ol = outline(tmp_path / "ticket.txt")
    ids = [i.id for i in ol.items]
    assert all(i.startswith("L") for i in ids) and len(ids) >= 2
    covered = set()
    for i in ol.items:
        covered |= set(range(i.first, i.last + 1))
    assert covered >= {n for n, line in enumerate(ol.lines, 1) if line.strip()}


def test_line_ranges_cover_a_block_line_by_line(tmp_path):
    spec = GOOD.replace("requirements: REQ.md", "requirements: {file: ticket.txt}")
    for old in ("[1, 2]", "[2]", "[2.1]", "[1]"):
        spec = spec.replace(f"req: {old}", "req: [L1-2]")
    (tmp_path / "ticket.txt").write_text(
        "Read a number.\nPrint it doubled.\n\nAs JSON.\n", encoding="utf-8"
    )
    assert problems(tmp_path, spec) == []
    assert [u.split("(")[1].split(",")[0] for u in load(tmp_path / "gen.yaml").uncovered] == [
        "lines L4"
    ]


def test_the_vocabulary_is_small_and_names_every_field():
    text = explain()
    assert tokens(text) <= 620
    for section in SECTIONS.values():
        for f in section:
            assert f.name in text
    for kind in STEP_KINDS.values():
        assert f"- {kind.name}: <{kind.target}>" in text


def test_every_packet_of_the_slice_fits_a_small_session():
    loaded = load(SPECS / "casescore" / "gen.yaml")
    assert loaded.problems == [] and loaded.uncovered == [] and loaded.unexplained == []
    sizes = [tokens(packet(loaded.spec, n)) for n, _, _ in owned_nodes(loaded.spec)]
    assert len(sizes) == 26
    assert max(sizes) < 800 and statistics.median(sizes) < 500
