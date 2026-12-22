"""Skills: the file's format, the lint rules, and what an agent makes of them."""

from __future__ import annotations

import hashlib
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

import pytest
from operonx import END, START, graph, op
from pydantic import BaseModel

from operonx_agents import Agent, Model, RunContext, SkillError, Skills, tool
from operonx_agents.skills import collecting
from operonx_agents.skills.parse import parse_skill
from tests.skills_agent import TOY, check_refund_rules, lookup_order, refund, support


@tool
def give(x: str) -> dict:
    """Gives y."""
    return {"y": x}


@tool
def need(y: str) -> str:
    """Needs y."""
    return y


@tool
def vague(x: str) -> dict:
    """Its result is built at run time."""
    return dict(z=x)


def write(root: Path, name: str, steps: str = "", body: str = "Do it.", **meta: str) -> Path:
    """A skill's folder; ``meta`` are frontmatter lines."""
    keys = {"name": name, "description": "Does a thing.", **meta}
    front = "\n".join(f"{k}: {v}" for k, v in keys.items() if v is not None)
    text = f"---\n{front}\n---\n\n{body}\n" + (f"\n## Steps\n{steps}\n" if steps else "")
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_bytes(text.encode("utf-8"))
    return folder


def agent(root: Path, tools=(give, need), ops=(), **kw) -> Agent:
    return Agent(name="a", model=Model("m"), tools=list(tools), skills=Skills(root, ops=ops), **kw)


def problems(root: Path, **kw) -> list:
    """What construction raises, as ``(rule, line)``; the message must also
    name the file and the line."""
    with pytest.raises(SkillError) as err:
        agent(root, **kw)
    for p in err.value.problems:
        assert p.fix and str(p).startswith(f"{p.file}:{p.line}: [{p.rule}]")
        assert str(p) in str(err.value)
    return [(p.rule, p.line) for p in err.value.problems]


def read(folder: Path):
    skill, found = parse_skill(folder, "SKILL.md")
    assert found == [], [str(p) for p in found]
    return skill


class TestFormat:
    def test_the_toy_skills(self):
        by = {s.name: s for s in Skills(TOY)}
        r = by["refund_order"]
        assert (r.kind, r.tools) == ("procedure", ("lookup_order", "refund"))
        assert r.inputs == {"order_id": "str", "reason": "str?"}
        assert [(s.n, s.target, s.name) for s in r.steps] == [
            (1, "lookup_order", "order"),
            (2, "check_refund_rules", None),
            (3, "refund", None),
        ]
        assert r.steps[0].label == "fetch the order"
        assert "## Steps" not in r.body and r.body.startswith("Refund only paid")
        assert by["late_delivery"].kind == "guide"
        assert list(by["late_delivery"].files) == ["policy.md"]

    def test_crlf_and_a_bom_read_the_same_and_hash_the_same(self, tmp_path):
        folder = write(tmp_path, "s", "1. `give` — go", inputs="{x: str}")
        raw = (folder / "SKILL.md").read_bytes()
        plain = read(folder)
        assert plain.hash == hashlib.sha256(raw).hexdigest()[:12]
        (folder / "SKILL.md").write_bytes(b"\xef\xbb\xbf" + raw.replace(b"\n", b"\r\n"))
        assert read(folder) == plain

    def test_any_dash_and_a_wrapped_label(self, tmp_path):
        steps = "1. `a` — one\n2. `b` – two\n3. `c` as see - three\n   and more\n4. `d`—four-five"
        got = read(write(tmp_path, "s", steps)).steps
        assert [s.label for s in got] == ["one", "two", "three and more", "four-five"]
        assert got[2].name == "see"

    def test_steps_that_name_no_target_are_prose(self, tmp_path):
        skill = read(write(tmp_path, "s", "1. Ask the customer\n2. Run `give`"))
        assert (skill.kind, skill.steps) == ("guide", ()) and "Ask the customer" in skill.body

    def test_a_steps_heading_in_a_code_block_is_not_one(self, tmp_path):
        body = "```\n## Steps\n1. `x` — y\n```"
        assert read(write(tmp_path, "s", body=body)).kind == "guide"

    def test_text_after_the_steps_stays_in_the_body(self, tmp_path):
        skill = read(write(tmp_path, "s", "1. `a` — one\n\n## After\nBye."))
        assert skill.body == "Do it.\n\n## After\nBye." and len(skill.steps) == 1

    @pytest.mark.parametrize(
        "steps, line",
        [
            ("1. `give` — go\n2. then ask", 8),
            ("1. `give`", 7),
            ("1. `give` — go\n3. `need` — on", 8),
            ("1. `give` — go\n- `need` — on", 8),
            ("1. `give` as my-name — go", 7),
            ("First:\n1. `give` — go", 7),
        ],
    )
    def test_a_step_line_that_cannot_be_read(self, tmp_path, steps, line):
        write(tmp_path, "s", steps, body="", inputs="{x: str}")
        found = problems(tmp_path)
        assert [r for r, _ in found] == ["S3"]
        text = (tmp_path / "s" / "SKILL.md").read_text("utf-8").split("\n")
        assert text[found[0][1] - 1] == steps.split("\n")[line - 7]


class TestRules:
    @pytest.mark.parametrize(
        "text, line",
        [
            ("no frontmatter", 1),
            ("---\nname: s\n", 1),
            ("---\ndescription: d\n---\n", 1),
            ("---\nname: s\n---\n", 1),
            ("---\nname: other\ndescription: d\n---\n", 2),
            ("---\nname: s\ndescription: a: b\n---\n", 3),
            ("---\nname: s\ndescription: d\ninputs: {x: text}\n---\n## Steps\n1. `g` — x", 4),
            ("---\nname: s\ndescription: d\ninputs: {x: str}\n---\nNo steps.", 4),
            ("---\nname: s\ndescription: d\ntools: refund\n---\n", 4),
        ],
    )
    def test_s1_the_frontmatter(self, tmp_path, text, line):
        (tmp_path / "s").mkdir()
        (tmp_path / "s" / "SKILL.md").write_text(text, "utf-8")
        found = [p for p in problems(tmp_path) if p[0] == "S1"]
        assert found == [("S1", line)]

    def test_s1_a_name_that_is_no_tool_name_and_bytes_that_are_no_text(self, tmp_path):
        write(tmp_path / "a", "two words")
        assert problems(tmp_path / "a") == [("S1", 2)]
        (tmp_path / "b" / "s").mkdir(parents=True)
        (tmp_path / "b" / "s" / "SKILL.md").write_bytes(b"---\nname: \xff\n---\n")
        assert problems(tmp_path / "b") == [("S1", 2)]

    def test_s2_a_long_description(self, tmp_path):
        write(tmp_path, "s", description="|\n  one\n  two")
        assert problems(tmp_path) == [("S2", 3)]

    def test_s3_a_target_that_names_nothing_or_a_skill(self, tmp_path):
        write(tmp_path / "a", "s", "1. `nothing` — go")
        assert problems(tmp_path / "a") == [("S3", 9)]
        write(tmp_path / "b", "s", "1. `t` — go")
        write(tmp_path / "b", "t")
        with pytest.raises(SkillError, match="a step cannot run a skill"):
            agent(tmp_path / "b")

    def test_s4_tools_the_agent_lacks_or_the_skill_does_not_list(self, tmp_path):
        write(tmp_path / "a", "s", "1. `refund` — go", tools="[refund]")
        assert problems(tmp_path / "a") == [("S4", 10)]
        write(tmp_path / "b", "s", "1. `need` — go", tools="[give]", inputs="{y: str}")
        assert problems(tmp_path / "b") == [("S4", 11)]
        write(tmp_path / "c", "s", tools="[refund]")
        assert problems(tmp_path / "c") == [("S4", 4)]

    def test_s4_a_name_that_is_a_tool_and_an_op(self, tmp_path):
        write(tmp_path, "s", "1. `check_refund_rules` — go", inputs="{order: dict}")
        clash = tool(check_refund_rules, description="Same name.")
        assert problems(tmp_path, tools=[clash], ops=[check_refund_rules]) == [("S4", 10)]

    def test_s5_a_step_whose_value_nobody_gives(self, tmp_path):
        write(tmp_path / "a", "s", "1. `need` — first\n2. `give` — then", inputs="{x: str}")
        assert problems(tmp_path / "a") == [("S5", 10)]
        write(tmp_path / "b", "s", "1. `give` — first\n2. `need` — then", inputs="{x: str}")
        agent(tmp_path / "b")

    def test_s5_reads_what_each_kind_of_target_returns(self, tmp_path):
        class M(BaseModel):
            y: str

        @dataclass
        class D:
            y: str

        class T(TypedDict):
            y: str

        def returning(type_):
            def first(x: str):
                """Gives something."""

            first.__annotations__["return"] = type_
            return tool(first)

        @op
        def first(x: str) -> dict:
            return {"y": x}

        write(tmp_path, "s", "1. `first` — first\n2. `need` — then", inputs="{x: str}")
        for type_ in (M, D, T):
            agent(tmp_path, tools=[returning(type_), need])
        agent(tmp_path, tools=[need], ops=[first])
        assert problems(tmp_path, tools=[returning(str), need]) == [("S5", 11)]

    def test_s5_is_a_note_when_the_code_does_not_say(self, tmp_path):
        write(tmp_path, "s", "1. `vague` — first\n2. `need` — then", inputs="{x: str}")
        agent(tmp_path, tools=[vague, need])
        with collecting() as seen:
            agent(tmp_path, tools=[vague, need])
        assert seen.problems == []
        ((_, bound),) = seen.agents
        (note,) = bound.skills[0].notes
        assert "needs 'y'" in note and "`vague`" in note

    def test_s5_builds_a_graph_only_while_collecting(self, tmp_path):
        write(tmp_path, "s", "1. `flow` — first\n2. `need` — then", inputs="{x: str}")
        agent(tmp_path, tools=[need], ops=[flow])
        with collecting() as seen:
            agent(tmp_path, tools=[need], ops=[flow])
        assert [p.rule for p in seen.problems] == ["S5"]

    def test_s6_names_that_are_taken(self, tmp_path):
        write(tmp_path / "a", "give")
        assert problems(tmp_path / "a") == [("S6", 2)]
        write(tmp_path / "b", "load_skill")
        assert problems(tmp_path / "b") == [("S6", 2)]
        write(tmp_path / "c", "one")
        folder = write(tmp_path / "c", "two")
        text = (folder / "SKILL.md").read_text("utf-8")
        (folder / "SKILL.md").write_text(text.replace("name: two", "name: one"), "utf-8")
        assert problems(tmp_path / "c") == [("S1", 2), ("S6", 2)]


@op
def tail(x: str) -> dict:
    return {"other": x}


@graph
def flow(x: str):
    """A graph that gives `other`."""
    t = tail(x=x)
    START >> t >> END


class TestSkills:
    def test_a_missing_folder_names_the_absolute_path(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        with pytest.raises(SkillError) as err:
            Skills("nowhere")
        assert str(tmp_path / "nowhere") in str(err.value)

    def test_a_relative_path_is_from_the_current_directory(self, tmp_path, monkeypatch):
        write(tmp_path / "skills", "s")
        monkeypatch.chdir(tmp_path)
        a = Agent(name="a", model=Model("m"), skills="skills")
        assert a.describe()["skills"][0]["file"] == "skills/s/SKILL.md"

    def test_only(self, tmp_path):
        write(tmp_path, "a")
        write(tmp_path, "b")
        assert [s.name for s in Skills(tmp_path, only=["b"])] == ["b"]
        with pytest.raises(SkillError, match="'c'.*The skills there are a, b"):
            Skills(tmp_path, only=["c"])
        with pytest.raises(TypeError, match="list of names"):
            Skills(tmp_path, only="a")

    def test_one_skills_folder_or_an_empty_one_is_refused(self, tmp_path):
        with pytest.raises(SkillError, match="is one skill"):
            Skills(write(tmp_path / "x", "s"))
        (tmp_path / "empty").mkdir()
        with pytest.raises(SkillError, match="has a SKILL.md"):
            Skills(tmp_path / "empty")

    def test_ops_takes_ops_and_graphs(self):
        with pytest.raises(TypeError, match="@op and @graph"):
            Skills(TOY, ops=[refund])

    def test_the_files_are_read_once(self, tmp_path):
        folder = write(tmp_path, "s", body="Old.")
        a = agent(tmp_path)
        (folder / "SKILL.md").unlink()
        assert a.tools.get("load_skill")(name="s") == "Old."
        assert len(a.clone(name="b").tools) == 3


class TestAgent:
    def test_the_tools_it_makes(self):
        a = support()
        assert a.tools.names == ["lookup_order", "refund", "load_skill", "refund_order"]
        assert a.tools.get("load_skill").spec.readonly
        spec = a.tools.get("refund_order").spec
        assert (spec.idempotent, spec.readonly, spec.destructive) == (False, False, False)
        assert spec.description == (
            "Refund an order when the customer asks and the order qualifies.\n\n"
            "Refund only paid orders younger than 30 days. Say what was refunded."
        )
        assert list(spec.params_schema["properties"]) == ["order_id", "reason"]
        assert spec.params_schema["required"] == ["order_id"]

    def test_a_procedure_of_readonly_steps_is_readonly(self, tmp_path):
        write(tmp_path, "s", "1. `look` — go", inputs="{x: str}")

        @tool(readonly=True)
        def look(x: str) -> str:
            """Look."""
            return x

        spec = agent(tmp_path, tools=[look]).tools.get("s").spec
        assert spec.readonly and spec.idempotent and not spec.sequential

    def test_clone_never_doubles_the_skill_tools(self):
        a = support()
        assert a.clone(name="b").tools.names == a.tools.names
        assert a.clone(skills=None).tools.names == ["lookup_order", "refund"]
        assert a.clone(skills=None).skills_index == ""
        less = a.clone(skills=Skills(TOY, only=["late_delivery"]))
        assert less.tools.names == ["lookup_order", "refund", "load_skill"]
        assert a.clone(skills=less.skills, tools=[lookup_order]).tools.names == [
            "lookup_order",
            "load_skill",
        ]
        with pytest.raises(SkillError, match=r"\[S4\]"):
            a.clone(tools=[lookup_order])

    def test_no_guide_means_no_index_and_no_load_skill(self):
        a = support(skills=Skills(TOY, only=["refund_order"], ops=[check_refund_rules]))
        assert "load_skill" not in a.tools and a.skills_index == ""

    def test_skills_of_another_type(self):
        with pytest.raises(TypeError, match="skills= takes"):
            support(skills=[TOY])

    def test_collecting_records_and_leaves_the_broken_skill_out(self, tmp_path):
        write(tmp_path, "good")
        write(tmp_path, "bad", "1. `nothing` — go")
        with collecting() as seen:
            a = agent(tmp_path)
            agent(tmp_path)
            Skills(tmp_path / "nowhere")
        assert [p.rule for p in seen.problems] == ["S3", ""], "each problem once"
        assert a.tools.names == ["give", "need", "load_skill"]
        bad, good = a.describe()["skills"]
        assert bad["problems"][0]["rule"] == "S3" and bad["steps"][0]["kind"] is None
        assert good["problems"] == []
        with pytest.raises(SkillError):
            agent(tmp_path)

    def test_describe(self):
        d = support().describe()
        assert [t["name"] for t in d["tools"]] == ["lookup_order", "refund"]
        guide, procedure = d["skills"]
        assert (guide["name"], guide["kind"], guide["steps"]) == ("late_delivery", "guide", [])
        assert set(procedure) == {
            "name", "kind", "description", "file", "hash", "inputs", "steps",
        }  # fmt: skip
        assert procedure["steps"] == [
            {"label": "fetch the order", "target": "lookup_order", "kind": "function"},
            {
                "label": "the order qualifies, or the reason it does not",
                "target": "check_refund_rules",
                "kind": "op",
            },
            {"label": "pay the money back", "target": "refund", "kind": "function"},
        ]
        assert procedure["inputs"] == {"order_id": "str", "reason": "str?"}
        assert support(skills=None).describe()["skills"] == []

    def test_the_ir_draws_no_part_for_a_skill_tool(self):
        from operonx.ir.extract import _agent_info, _agent_parts

        a = support()
        parts = _agent_parts(a, _agent_info(a), None, "x", TOY, {})
        assert [p["name"] for p in parts] == ["m", "lookup_order", "refund"]

    async def test_a_procedure_called_directly_does_not_skip_the_rules(self):
        with pytest.raises(RuntimeError, match="policy"):
            await support().tools.get("refund_order")(RunContext(), order_id="A1")


class TestLoadSkill:
    @pytest.fixture
    def load(self):
        return support().tools.get("load_skill")

    def test_the_body_and_a_file(self, load):
        assert load("late_delivery").startswith("Look the order up")
        assert load("late_delivery", "SKILL.md") == load("late_delivery")
        assert "refunded in full" in load("late_delivery", "./policy.md")

    @pytest.mark.parametrize(
        "file",
        [
            "../refund_order/SKILL.md",
            "a/../../x",
            "..\\refund_order\\SKILL.md",
            "/etc/passwd",
            "\\\\host\\x",
            "C:/x",
            "c:x",
        ],
    )
    def test_a_path_out_of_the_folder_is_refused(self, load, file):
        with pytest.raises(Exception, match="outside the skill's folder"):
            load("late_delivery", file)

    def test_what_is_not_there(self, load):
        with pytest.raises(Exception, match="Its files: policy.md"):
            load("late_delivery", "other.md")
        with pytest.raises(Exception, match="No skill named 'x'. The skills: late_delivery"):
            load("x")

    def test_a_file_that_is_not_text(self, tmp_path):
        (write(tmp_path, "s") / "logo.png").write_bytes(b"\x89PNG\xff")
        with pytest.raises(Exception, match="not a text file"):
            agent(tmp_path).tools.get("load_skill")("s", "logo.png")

    def test_a_linked_folder_is_never_read(self, tmp_path):
        folder = write(tmp_path / "skills", "s")
        (tmp_path / "private").mkdir()
        (tmp_path / "private" / "k.txt").write_text("secret")
        if sys.platform == "win32":  # a junction needs no rights
            import _winapi

            _winapi.CreateJunction(str(tmp_path / "private"), str(folder / "dir"))
        else:
            os.symlink(tmp_path / "private", folder / "dir", target_is_directory=True)
        assert (folder / "dir" / "k.txt").is_file() and read(folder).files == {}

    def test_a_linked_file_out_of_the_folder_is_never_read(self, tmp_path):
        folder = write(tmp_path / "skills", "s")
        (tmp_path / "secret.txt").write_text("secret")
        try:
            os.symlink(tmp_path / "secret.txt", folder / "link.txt")
        except OSError:
            pytest.skip("this account cannot make symlinks")
        skill = read(folder)
        assert skill.files == {} and "link.txt" in skill.skipped
        with pytest.raises(Exception, match="leaves the skill's folder"):
            agent(tmp_path / "skills").tools.get("load_skill")("s", "link.txt")
