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
from operonx.gen.schema import EXAMPLE, SECTIONS, STEP_KINDS, explain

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
        (
            "- a: {transform: twice, in: {n: n}, out: {m: int}",
            "- a: {check: twice, in: {n: n}, out: {m: int, reason: str}",
            10,
            "`reason` is the check's own output",
        ),
        ("--n: int!", "--n: path!", 13, "--n is a path and graph double gives `n` to a"),
        ("graph: double,", "graph: double, exit: {failed: 2, says: x},", 13, "`message:`"),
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
    words, _, example = text.partition("## A whole spec")
    assert tokens(words) <= 760 and tokens(text) <= 1500
    for section in SECTIONS.values():
        for f in section:
            assert f.name in words
    for kind in STEP_KINDS.values():
        assert f"- {kind.name}: <{kind.target}>" in words
    assert EXAMPLE.strip() in example


EXAMPLE_REQ = (
    "# Reviews\n\n## 1. Words\n\nA review.\n\n## 2. Ingest\n\nBuild.\n\n### 2.1 Texts\n\n"
    + "Texts.\n\n## 3. Score\n\nScore.\n\n"
    + "".join(f"### 3.{n} Part\n\nPart {n}.\n\n" for n in range(1, 5))
    + "## 4. Report\n\nSum.\n"
)


def test_the_example_explain_ends_with_passes_gen(tmp_path):
    (tmp_path / "REQUIREMENTS.md").write_text(EXAMPLE_REQ, encoding="utf-8")
    (tmp_path / "gen.yaml").write_text(EXAMPLE, encoding="utf-8")
    loaded = load(tmp_path / "gen.yaml")
    assert loaded.problems == [] and loaded.uncovered == []
    assert loaded.spec.lint_root == ["assets"]
    assert loaded.spec.commands["score"].run.message == "the store is not built: run ingest"


def test_every_packet_of_the_slice_fits_a_small_session():
    loaded = load(SPECS / "casescore" / "gen.yaml")
    assert loaded.problems == [] and loaded.uncovered == [] and loaded.unexplained == []
    sizes = [tokens(packet(loaded.spec, n)) for n, _, _ in owned_nodes(loaded.spec)]
    assert len(sizes) == 26
    assert max(sizes) < 800 and statistics.median(sizes) < 500


LONG = (
    """\
# Long

## 1. Rules

The first paragraph says what the rules are for, at some length, so the section is long enough
to be cut: """
    + "words " * 120
    + """

- the first rule, on one line
- the second rule,
  on two lines
  - a nested point of the second

| case | answer |
|---|---|
| a | yes |
| b | no |
"""
)


def test_a_long_item_is_cut_into_paragraphs_list_items_and_rows(tmp_path):
    (tmp_path / "REQ.md").write_text(LONG, encoding="utf-8")
    ol = outline(tmp_path / "REQ.md")
    pieces = [i for i in ol.items if i.piece]
    assert [p.id for p in pieces] == ["1.p1", "1.p2", "1.p3", "1.p4", "1.p5", "1.p6"]
    assert [p.title[:12] for p in pieces[1:]] == [
        "- the first ", "- the second", "| case | ans", "| a | yes |", "| b | no |"
    ]  # fmt: skip
    assert (
        ol.excerpt("1.p3")
        == "## 1. Rules\n(...)\n- the second rule,\n  on two lines\n  - a nested point of the second"
    )
    assert "1.p1" not in [i.id for i in ol.wanting()]
    shown = ol.render()
    assert "p2 L" in shown and "1.p2 " not in shown  # listed under the item, compactly


def test_pieces_cover_their_item_line_by_line(tmp_path):
    spec = GOOD.replace("req: [1, 2]", "req: [1.p1, 1.p2, 1.p3, 1.p4, 1.p5]")
    for old in ("[2]", "[2.1]", "[1]"):
        spec = spec.replace(f"req: {old}", "req: [1.p1]")
    assert problems(tmp_path, spec, LONG) == []
    assert [u.split(" (")[1].split(",")[0] for u in load(tmp_path / "gen.yaml").uncovered] == [
        "lines L16"
    ]


HOOKED = """\
project: thing
program: thing.py
requirements: REQ.md
graphs:
  double:
    req: [1]
    stage: M1
    in: {n: int}
    out: {result: str}
    steps:
      - a: {transform: twice, in: {n: n}, out: {result: str}, req: [2], stage: M2}
commands:
  run:
    req: [1, 2]
    stage: M1
    args: {--n: int!}
    graph: double
    inputs: {hook: run_inputs, req: [2.1]}
    after: run_done
"""


def test_a_hook_takes_its_own_req_else_its_commands(tmp_path):
    assert problems(tmp_path, HOOKED) == []
    spec = load(tmp_path / "gen.yaml").spec
    own = packet(spec, "run_inputs")
    assert "[REQ.md 2.1]" in own and "[REQ.md 1]" not in own
    inherited = packet(spec, "run_done")
    assert "[REQ.md 1]" in inherited and "[REQ.md 2]" in inherited
    bad = HOOKED.replace("{hook: run_inputs, req: [2.1]}", "{hook: run_inputs, req: [2.9]}")
    assert any("req 2.9" in p for p in problems(tmp_path, bad))


def test_status_names_each_node_stage_and_filters_by_it(tmp_path, capsys):
    from operonx.cli.main import main

    (tmp_path / "REQ.md").write_text(REQ, encoding="utf-8")
    (tmp_path / "gen.yaml").write_text(HOOKED, encoding="utf-8")
    assert main(["gen", str(tmp_path)]) == 0
    capsys.readouterr()
    assert main(["gen", "--status", "--json", "--stage", "M1", str(tmp_path)]) == 0
    import json

    st = json.loads(capsys.readouterr().out)
    assert st["stage"] == "M1"
    assert {r["node"]: r["stage"] for r in st["nodes"]} == {"run_inputs": "M1", "run_done": "M1"}
    assert main(["gen", "--status", "--stage", "M2", str(tmp_path)]) == 0
    assert "twice " in capsys.readouterr().out
    assert main(["gen", "--status", "--stage", "M7", str(tmp_path)]) == 2
    assert "the stages: M1, M2" in capsys.readouterr().err
    assert any(
        "stage is a label" in p
        for p in problems(tmp_path, HOOKED.replace("stage: M2", "stage: [M2]"))
    )


def test_a_packet_over_the_limit_is_named_with_its_largest_item(tmp_path, capsys):
    from operonx.cli.main import main

    big = REQ.replace("As JSON.", "As JSON. " + "Every detail of the format. " * 160)
    (tmp_path / "REQ.md").write_text(big, encoding="utf-8")
    (tmp_path / "gen.yaml").write_text(GOOD, encoding="utf-8")
    assert main(["gen", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "warning: packet show: " in out
    assert "its largest item 2.1 (" in out and "point to a finer item" in out


def test_a_missing_providers_extra_is_one_line(tmp_path, monkeypatch):
    import operonx.gen.spec as spec_mod

    def missing(fields):
        raise ModuleNotFoundError("No module named 'httpx'", name="httpx")

    monkeypatch.setattr(spec_mod, "llm_fields", missing)
    spec = GOOD.replace(
        "graphs:\n",
        "resources:\n  llm:fast: {api_type: vllm, base_url: http://x/v1, api_key: k, model: m}\ngraphs:\n",
    ).replace(
        "- b: {transform: show,",
        "- c: {llm: fast, prompt: {system: s, user: u}, fields: ['x as x: str']}\n      - b: {transform: show,",
    )
    with pytest.raises(spec_mod.SpecError, match=r"needs `httpx`.*operonx\[providers\]"):
        problems(tmp_path, spec)


def test_a_packet_says_where_a_graph_input_comes_from(tmp_path):
    (tmp_path / "REQ.md").write_text(REQ, encoding="utf-8")
    (tmp_path / "gen.yaml").write_text(GOOD, encoding="utf-8")
    text = packet(load(tmp_path / "gen.yaml").spec, "twice")
    assert "- n: int <- graph double's input `n`: `--n` of `thing.py run` (int)" in text
