# Skills for agents

Status: **built.** Written 2026-12-21; the library's stages (1 to 3) are in operonx 2.1.0 and operonx-agents 0.6.0.
The studio's stage (4) lives in the studio's repository.

## Why

An agent is more than its tools: it knows ways of doing things ("refund an order", "close the month").
Today those ways live as prose inside `instructions`, where nothing can list them, check them, trace
them or draw them. The owner wants skills to be managed with care: one agent has many skills; a skill
may be a chain of steps, like ops in a workflow; a convention must make the steps parseable.

## Where things stand

- **There are no skills in the library now.** `operonx.agents` had them (`dffe94cb`: `SKILL.md`
  loading, keyword matching, the body injected into the user message each turn). They went with
  `operonx.agents` itself (`f47825d6`), and `operonx-agents` never took them over.
- The old way had two known faults (`docs/roadmap/track3_agents.md`): keyword matching picks the wrong
  skill, and a body injected per turn changes the prompt every turn and breaks the cache.
- What `operonx-agents` already gives that skills can stand on:
  - an `Agent` has `instructions` and `tools`; a `@graph` or `@op` can be a tool, and its run is a step
    of the agent's run, recorded under the tool's step (`tools/tool.py`, `_invoker`);
  - `Agent.describe()` gives the studio's agent card its model, tools and policy;
  - the IR (v3) already names a job's steps and what each runs: skills can follow the same shape.

## Two kinds of skill, one file format

| | Guide skill | Procedure skill |
|---|---|---|
| What it is | how to do something, in words the model reads | fixed steps, each one runs an op, a graph or a tool |
| How the agent uses it | sees the skill's name and one line; calls `load_skill` to read the body when it needs it | calls it as one tool; the steps run in order as a graph |
| What the trace shows | which skill was loaded, at which turn | every step, its inputs, outputs, time and failure |
| Drawn in the studio | a skill under the agent | a skill under the agent, with its steps |

A skill is a procedure when its file has a `## Steps` section and every step names a target. Otherwise
it is a guide.

### The file

One folder per skill, so a skill can carry reference files:

```text
skills/
  refund_order/
    SKILL.md
    policy.md          # read through load_skill("refund_order", "policy.md")
```

```markdown
---
name: refund_order
description: Refund an order when the customer asks and the order qualifies.
tools: [lookup_order, refund]        # what the skill may call; the agent must own them
inputs: {order_id: str, reason: str} # procedure skills only: the tool's arguments
---

Refund only paid orders younger than 30 days. Say what was refunded.

## Steps
1. `lookup_order` — fetch the order
2. `check_refund_rules` — the order qualifies, or the reason it does not
3. `refund` — pay the money back
```

The folder and the `name` / `description` frontmatter are Claude Code's own skill format, on purpose:
one convention for the agents a project builds and for the studio's Claude Code (whose skills come in
through Boosts, `operonx-studio-desk/docs/CLAUDE_BOOSTS_PLAN.md`). operonx adds `tools`, `inputs` and
`## Steps`; Claude Code ignores keys it does not know.

Rules for a step line: `<n>. \`<target>\` — <what it does>`. The target is, in this order of lookup:
an op or graph of the project (by its registry name), or a tool the agent owns. The text after the
dash is the step's label in traces and in the studio.

### Lint (`operonx skills lint`)

| Rule | Fails when |
|---|---|
| S1 | the frontmatter lacks `name` or `description`, or `name` differs from the folder name |
| S2 | `description` is over one line (the index carries it on every turn) |
| S3 | a step's target names nothing: no op, graph or tool by that name |
| S4 | a step's target is a tool the agent does not own, or one not in `tools:` |
| S5 | the steps do not connect: a step needs an input no earlier step or `inputs:` gives |
| S6 | two skills of one agent share a name |

S5 reads the ports from the IR, as the B rules do.

## How it runs

```python
support = Agent(
    name="support",
    model=Model("qwen3.7-plus"),
    instructions="You resolve order problems.",
    tools=[lookup_order, refund],
    skills=Skills("skills/", only=["refund_order", "late_delivery"]),
)
```

- **The index** (name and one line per skill) goes at the end of the system prompt, once: the prompt
  stays the same across turns, so the cache holds.
- **Guide skills:** the agent gets one tool, `load_skill(name, file=None)`. Its answer is the body (or
  the named file). The trace records the load.
- **Procedure skills:** each becomes a tool named after the skill, whose arguments are `inputs:`. Its
  run is a graph built from the steps (each step an op, wired by name, as S5 checked), run as a step of
  the agent's run, so every step is traced under it.
- A skill changes nothing about policy: a step that calls `refund` still asks when the policy says ask.

## Seen and managed

- `operonx skills list` and `operonx skills show <name>`: every skill of the project, its kind, its
  agents and its steps.
- The IR gives each agent node a `skills` list: `{name, kind, description, steps: [{label, target,
  kind}]}`, as a job's `steps` already are.
- The studio, in the forms it already has for tools (no new panel, no new tab):
  - the agent op's line reads `2 tools · 3 skills`;
  - the opened agent card on the flow gets a **Skills** row between Tools and Memory, folding the same
    way; a procedure skill opens into its steps; a live run lights the step that runs;
  - the Details panel gets **SKILLS · n** under TOOLS · n, in the same form; a click opens the skill's
    file as a tab;
  - the Project Picture draws agent → skills → steps, as a job's steps.
- Each trace records the skill file's hash, so an eval can say which version of a skill it measured.

## Stages

1. **The format and lint.** The parser, `Skills(...)`, S1–S6, `operonx skills list/show/lint`. No
   change at run time. Tests on a toy project with both kinds.
2. **Guide skills at run time.** The index, `load_skill`, the trace record.
3. **Procedure skills.** The graph built from the steps, the tool, the steps in the trace.
4. **The IR and the studio.** The `skills` list on agent nodes; the agent card and the Picture.
   Mock: `operonx-studio-desk/docs/skills/mock.png` (A the flow, B the agent card, C one skill,
   D a run's trace, E the Project Picture).
5. **Later, only after real use:** skills that mix model steps and fixed steps (the trace marks each
   step followed or skipped, as a check, not a rule).

Each stage is its own pull request, with its tests.

## Not in this plan

- Skills a model writes for itself (the old learning-loop guide): later, if ever.
- The studio's Boosts (`operonx-studio-desk/docs/CLAUDE_BOOSTS_PLAN.md`): those are plugins for the
  studio's own Claude Code, not skills of the agents a project builds. They share the file format
  only; one boost there can help write these skills (edit, then `operonx skills lint`).

## Open questions

1. Where do skills live: one `skills/` folder per project, shared by name (proposed), or a folder per
   agent?
2. Which agent tries it first: an existing project's agent, or a new example?
3. Should a procedure skill be allowed to call another skill as a step?
