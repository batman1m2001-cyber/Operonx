"""The sheet (``operonx know --sheet``): one page, at most 2,500 tokens, that is enough for
ordinary work, placed in every project's AGENTS.md by ``operonx init`` and ``operonx gen``.

Its signatures, ports and resources.yaml fields are read from the code when it is shown;
its rules and its example are the only hand-written lines (``operonx/know/sheet.md``). The
example is a whole program: it is written to a project, passes ``operonx check`` and runs
on fake models, its re-ask, its fallback and its failure handler each taken once.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from operonx import guide, know
from operonx.core.kinds import KINDS
from operonx.gen.schema import STEP_KINDS
from operonx.know import sheet

pytestmark = pytest.mark.unit

#: A name the sheet writes for "an object of this class" (`X.call`, `job.run_sync`).
PLACEHOLDERS = {
    "X": "Outside",
    "S": "Store",
    "e": "ExecOp",
    "job": "operonx.app.jobs.job.Job",
    "run": "operonx.app.jobs.record.JobRun",
    "hub": "ResourceHub",
    "b": "operonx.core.ops.base.BaseOp",
    "br": "BranchOp",
    "": "operonx.core.ops.flow.branch_op.Branch",  # `.if_(...)`, `.else_(...)`, `.build()`
}
#: Names the sheet writes that stand for the reader's own code.
OWN = {"def", "f", "g", "h", "x", "y", "a", "c", "nxt", "Verdict | bool", "T"}


def _api() -> str:
    """The sheet up to its example."""
    return sheet.render().split("## Example", 1)[0]


# -- size and parts ---------------------------------------------------------------------


def test_the_sheet_is_2500_tokens_or_less():
    assert know.tokens(sheet.render()) <= sheet.LIMIT == 2500


def test_the_rules_are_6_to_10_lines_and_short():
    text = sheet.rules()
    numbered = [ln for ln in text.splitlines() if re.match(r"\d+\. ", ln)]
    assert 6 <= len(numbered) <= 10
    assert len(text.strip().splitlines()) == len(numbered) + 2  # the title, a blank line
    assert know.tokens(text) <= 350


def test_the_hand_written_file_is_ascii_and_small():
    """Everything but the marks is hand-written: the rules, the example and a few words."""
    raw = sheet.SHEET.read_text(encoding="utf-8")
    raw.encode("ascii")
    sheet.render().encode("ascii")
    assert know.tokens(sheet._MARK.sub("", raw)) <= 1500


def test_the_example_is_a_small_program():
    files = sheet.example()
    assert set(files) == {"operonx.toml", "resources.yaml", ".env.example", "notes.py"}
    assert 35 <= len(files["notes.py"].splitlines()) <= 50


# -- made from the code -----------------------------------------------------------------


def test_every_mark_is_filled():
    text = sheet.render()
    assert not re.search(r"\{\{\s*\w", text)


def test_it_is_made_from_the_code_at_call_time(monkeypatch):
    from operonx import Retry

    before = inspect.signature(Retry)
    added = inspect.Parameter("patience", inspect.Parameter.KEYWORD_ONLY, default=7, annotation=int)
    monkeypatch.setattr(Retry, "__signature__", before.replace(
        parameters=[*before.parameters.values(), added]), raising=False)  # fmt: skip
    assert "patience: int = 7" in sheet.render()


def _names_in(span: str):
    """``(head, rest)`` for each call or decorator written in a backticked span."""
    for m in re.finditer(r"(?:^|[^\w.])(\.?)((?:\w+\.)*\w+)\(", span):
        dotted = m.group(2)
        if m.group(1):  # `.if_(...)`: a member of the placeholder ""
            yield "", dotted.split(".")
        else:
            head, *rest = dotted.split(".")
            yield head, rest
    for m in re.finditer(r"@((?:\w+\.)*\w+)", span):
        head, *rest = m.group(1).split(".")
        yield head, rest


def test_every_name_on_the_sheet_exists():
    """Each call and decorator the sheet writes, outside its example (which runs), is a name
    its import line gives, a public name, or a member of one."""
    api = _api()
    imports = next(ln for ln in api.splitlines() if ln.startswith("from operonx import"))
    space: dict = {}
    exec(imports.replace("; ", "\n"), space)  # the import line itself imports
    spans = re.findall(r"`([^`]+)`", api)
    checked = 0
    for span in spans:
        for head, rest in _names_in(span):
            if head in OWN or head.isupper() and head not in space:
                continue  # the reader's own names: `def f(...)`, `T`
            if head in space:
                obj = space[head]
            elif head in PLACEHOLDERS:
                obj = sheet.resolve(PLACEHOLDERS[head])[1]
            else:
                obj = sheet.resolve(head)[1]
            for part in rest:
                assert hasattr(obj, part), f"`{span}`: {head}.{'.'.join(rest)}"
                obj = getattr(obj, part)
            checked += 1
    assert checked >= 30
    # and the run's record has every field a rule reads from it
    record = sheet.resolve(PLACEHOLDERS["run"])[1]
    fields = {f.name for f in dataclasses.fields(record)} | set(vars(record))
    for name in re.findall(r"`run\.(\w+)`", api):
        assert name in fields, name


def test_every_kind_is_shown_or_named_to_look_up():
    api = _api()
    shown = set(sheet.shown_kinds())
    rare = re.search(r"^Other kinds \(([^)]*)\): `operonx know <kind>`", api, re.M)
    named = {k.strip() for k in rare.group(1).split(",")}
    assert shown | named == {k.name for k in KINDS} and not shown & named
    assert {"transform", "check", "llm", "embed", "store", "graph"} <= shown


def test_every_kind_gen_explain_uses_is_on_the_sheet():
    """The vocabulary of `operonx gen --explain` (a step's kinds): each a line, or a "see"."""
    api = _api()
    for kind in STEP_KINDS:
        assert kind in sheet.shown_kinds() or re.search(rf"Other kinds \([^)]*\b{kind}\b", api)


def test_every_resource_category_is_shown_or_named_to_look_up():
    api = _api()
    part = api.split("## resources.yaml", 1)[1]
    shown = set(re.findall(r"^- (\w+): ", part, re.M))
    others = re.search(r"Others \(([^)]*)\)", part).group(1)
    named = {c.strip() for c in others.split(",")}
    cats = {k.resource_category for k in KINDS if k.resource_category}
    assert cats <= shown | named


def test_the_maps_first_line_names_the_sheet():
    assert "operonx know --sheet" in know.render_map().splitlines()[0]


def test_the_cli_prints_it(capsys):
    from operonx.cli.know import main

    assert main(["--sheet"]) == 0
    assert capsys.readouterr().out == sheet.render()


# -- the example runs -------------------------------------------------------------------


def _env(root: Path) -> dict:
    env = {**os.environ, "OPERONX_RUNS_DIR": str(root / ".operonx" / "runs")}
    for var in ("VIRTUAL_ENV", "PYTHONPATH", "NT_URL", "NT_KEY", "NT_BIG_KEY"):
        env.pop(var, None)
    env.update(PYTHONDONTWRITEBYTECODE="1", FORGE_LOCAL="1")
    return env


def _run(argv, root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *argv], cwd=root, env=_env(root), capture_output=True, text=True,
        timeout=300,
    )  # fmt: skip


def _fakes(root: Path, fast: list, big: list) -> None:
    """The example's resources, its two models scripted (`api_type: fake`)."""
    once = {"max_attempts": 1}
    (root / "resources.yaml").write_text(json.dumps({
        "store:main": {"api_type": "sqlite", "path": "data/notes.db"},
        "llm:fast": {"api_type": "fake", "script": fast, "retry": once},
        "llm:big": {"api_type": "fake", "script": big, "retry": once},
    }), encoding="utf-8")  # fmt: skip


def test_the_example_passes_check_and_runs_on_fakes(tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    for rel, text in sheet.example().items():
        (root / rel).write_text(text, encoding="utf-8")
    (root / "data").mkdir()
    (root / "data" / "notes.txt").write_text("buy milk and eggs today\nhi\n", encoding="utf-8")

    got = _run(["-m", "operonx.cli.main", "check", "."], root)  # its own resources.yaml
    assert got.returncode == 0, got.stdout + got.stderr
    assert "ok    lint" in got.stdout and "ok    build" in got.stdout

    def tags(fast: list, big: list) -> dict:
        _fakes(root, fast, big)
        got = _run(["notes.py", "tag", "--input", "data/notes.txt"], root)
        assert got.returncode == 0, got.stdout + got.stderr
        out = json.loads(got.stdout.strip().splitlines()[-1])
        by_id = {t["id"]: t for t in out["tags"]}
        assert by_id["1"] == {"id": "1", "tag": None, "error": None}  # the check said no
        return by_id["0"], out["usage"]

    said, usage = tags(["not json", '{"tag": "home"}'], ['{"tag": "work"}'])
    assert said["tag"] == "home" and usage["requests"] == 2  # unparsed: asked again
    said, _ = tags([{"status": 400}], ['{"tag": "work"}'])
    assert said["tag"] == "work"  # the fallback
    said, _ = tags([{"status": 400}], [{"status": 400}])
    assert said["tag"] is None and said["error"] == "refused"  # the handler's value


# -- in AGENTS.md -----------------------------------------------------------------------


def test_init_and_gen_put_the_sheet_in_agents_md(tmp_path):
    from operonx.cli.gen import main as gen
    from operonx.cli.init import init_project

    root = tmp_path / "demo"
    init_project(root, toolchain="pip")
    agents = root / "AGENTS.md"
    text = agents.read_text(encoding="utf-8")
    block = guide.agents_block(toolchain="pip")
    assert block in text and text.count(guide.AGENTS_BEGIN) == 1
    body = sheet.render().split("\n", 1)[1].strip("\n")
    assert re.sub(r"^## ", "### ", body, flags=re.M) in block
    assert "### The three rules" not in text  # the map is no longer written there

    begin, end = text.index(guide.AGENTS_BEGIN), text.index(guide.AGENTS_END)
    stale = text[:begin] + guide.AGENTS_BEGIN + "\nold guidance\n" + text[end:]
    agents.write_text(stale, encoding="utf-8")
    assert gen([str(root)]) == 0
    assert agents.read_text(encoding="utf-8") == text  # regenerated: the sheet again
