# Ontology at 1,000 object types: zones

Status: **NOT STARTED** (written 2026-12-03). Follows [ONTOLOGY_BUILD_PLAN.md](ONTOLOGY_BUILD_PLAN.md)
(operonx-ontology 0.2.0 on PyPI; the admin app of B4 is on main, unreleased).

The owner's target: one ontology holding **1,000 object types**, as the next milestone and not the
last. This plan makes the package and the studio hold that many. It does not write the 1,000 types
(§7).

## 0. Where 0.2.0 stands at 1,000 types

Measured on a generated bank, no model call ([probe.py](ontology_zones_plan/probe.py), run from
`packages/operonx-ontology` with `env -u VIRTUAL_ENV uv run python ../../docs/ontology_zones_plan/probe.py 1000`):

| Object types (links) | 30 (45) | 300 (450) | 1,000 (1,500) |
|---|---|---|---|
| `load()` | 0.07 s | 0.75 s | 2.5 s |
| `context(question, 1500)` | 4 ms | 90 ms | **797 ms** |
| object types `context` writes in full | 16 | 17 | 16 |
| `describe` + `query` tool schemas | 516 tokens | 4,016 | **13,067** |
| `describe()` with no object | 757 tokens | 7,676 | **25,913** |
| one file | 529 lines | 5,254 | **17,504** |

Four things break, and nothing else was found:

| # | What breaks | Evidence |
|---|---|---|
| 1 | The model cannot be handed the tools. | Both tool schemas list every type name as an `enum`: 13,067 tokens, over the in-house model's 8,192 window before a word of the question. |
| 2 | The model cannot look around. | `describe()` returns one line per type: 25,913 tokens. `context` ends with "… and 9xx more", which names nothing. |
| 3 | `context` is quadratic. | `Spec.hops_from` scans every link on each call and `block` calls it per type: 4 → 90 → 797 ms. |
| 4 | Nobody can own or review the file. | One YAML file of 17,504 lines; one flat list of names in the studio map. |

`load()` grows in a straight line and stays; `tools()` takes 2 ms.

## 1. Decisions

These are settled. An implementer does not reopen them; a decision that turns out wrong is
reported to the owner with the evidence, not worked around.

| # | Decision | Why |
|---|---|---|
| Z1 | **A zone is a folder.** An ontology is either one file (as today, one zone) or a directory. Folders nest to any depth; a zone's path is its folders joined by dots (`retail.lending.loan`). | Division → department → group is the owner's picture, and a folder tree is the one structure every editor, diff and code owner file already understands. |
| Z2 | **Type names stay unique across the whole ontology.** A type has one home zone; its address `retail.lending.loan.Loan` is for people (owner, studio, error messages). Queries, paths and tools keep the short name `Loan`. Two types with one name is a load error naming both files. | Paths already use dots (`claim_on.status`), so dotted type names would make every path ambiguous. A second `Customer` is the conflict an ontology exists to surface: it belongs in `shared`. |
| Z3 | **A link lives in the zone of its `from` type; an action in the zone of its `on` type.** Anything else is a load error. | Each link and action then has exactly one owner, with no ownership field to maintain. |
| Z4 | **No private types and no per-zone permissions.** Every type can be linked from any zone. Row access stays `scoped()`. | Nothing has asked for it; visibility rules are the costly part of every namespace system. |
| Z5 | **An agent is given a zone, not the ontology.** `onto.zone("retail.lending")` is an `Ontology` holding that zone's types and the types one link away. A whole-ontology agent finds its way with `describe`. | A lending agent then sees about 50 types and everything measured at that size (ACME 20/44) still holds. No agent needs 1,000 types in its prompt. |
| Z6 | **Speed is fixed by indexing, with the output unchanged.** | Fault 3 is a missing index, not a design problem. |
| Z7 | **The studio shows one level at a time.** A circle is a zone, a name tag is a type, never mixed. | The owner's review of the mock (§5). |
| Z8 | Every gate that needs a model runs on `inhouse` ($0). No paid run is part of this plan. | Owner's rule. |

### The directory format (Z1–Z3)

```
bank/
  ontology.yaml              ontology: bank            ← the only file with `ontology:`
                             description: ...
  shared/
    zone.yaml                description: Types every division uses.
                             owner: Data Office
    party.yaml               objects: {Customer: ..., Branch: ...}
  retail/
    zone.yaml                owner: Retail Banking     ← inherited by every zone below
    lending/
      loan/
        zone.yaml            description: A loan and the records around it.
        loan.yaml            objects: {Loan: ..., LoanSchedule: ...}
                             links:   {schedule_of: {from: LoanSchedule, to: Loan, ...},
                                       borrower:    {from: Loan, to: Customer, ...}}   ← crosses zones: fine
                             actions: {approve_loan: {on: Loan, ...}}
```

- `load("bank/")` reads the tree; `load("bank.yaml")` works as today and every existing file stays valid.
- A folder name is a zone name: lowercase letters, digits, `_`.
- `zone.yaml` is optional and holds only `description` and `owner`. `owner` is free text, inherited downward.
- Every other `*.yaml` holds `objects`, `links`, `actions` (any of them) and no `ontology:` key. How a zone's
  types are split over files is the writer's choice; the zone is the folder.
- A `Problem` names its file as well as its line.
- The format inside `objects`, `links` and `actions` does not change.

## 2. Phases

One branch and one PR per phase; each finished phase gets its write-up at the end of this file
(what was built, the gate's numbers, a before/after tree or flow). §6 is how to work.

| Phase | What | Repo | Gate |
|---|---|---|---|
| Z-A | **The bench.** `benchmarks/scale.py` writes a bank of N types as a directory in the §1 format (zones three deep, links mostly inside a group, some across) and embeds the ACME ontology as zone `insurance` bound to `acme.db`. It prints the §0 table, and `benchmarks/run.py acme --arms C --inside N` runs the 44 ACME questions with the ACME types inside that bank. | Operon | the §0 table reproduced from the committed script; ACME alone and ACME inside 1,000, 3 repeats each on `inhouse`, recorded (inside 1,000 is expected to fail on the window: that is the baseline) |
| Z-B | **Indexes.** `Spec` builds once: steps per type, the type each name or alias means, each type's word set for `score`. | Operon | at 1,000 types `context` ≤ 30 ms and `describe` ≤ 5 ms; `context` and `describe` output byte-identical to before on the four `examples/*.yaml` for the benchmark questions; tests pass |
| Z-C | **Zones in the core.** The directory loader, `zone.yaml`, the Z2 and Z3 errors, `Spec.zones` (path → description, owner, parent), each type's zone, `onto.zone(path)`, `check(zone=...)`, and `python -m operonx_ontology check bank/ --zone retail.lending`. The admin app's `/spec` carries the zones and each type's zone; the contract stays `operonx-ontology/1` (only additions). | Operon | the generated bank loads; a planted duplicate name, a link written outside its `from` zone, and a bad `zone.yaml` key are each reported with file and line; every existing test passes unchanged; `onto.zone("insurance")` answers ACME within 1 of ACME alone |
| Z-D | **The whole ontology for a model.** See §3. | Operon | ACME inside 1,000 types, whole ontology, on `inhouse`: mean of 3 within 2 questions of ACME alone; tool schemas ≤ 700 tokens at any size |
| Z-E | **The studio zone map.** See §5. | studio | layout check 0 at 1280/800/400; shown on the generated bank and on one existing one-file project (which must look as it does today); screenshots in the PR |
| Z-F | **Guide and release.** Guide chapter 01 gains zones; chapter 02 builds one zone at a time. operonx-ontology 0.3.0. | Operon, then the projects | **merging the bump publishes: ask the owner first**; a clean `pip install` of 0.3.0 loads the generated bank |

Z-B and Z-C do not depend on each other. Z-D needs both. Z-E needs Z-C.

## 3. Z-D: what a model sees of 1,000 types

Three changes, each small:

1. **No `enum` of type names above 60 types.** Below that the schemas stay exactly as they are (so
   nothing measured so far moves). Above it, a wrong name already gets "no object type 'Lona'; did
   you mean 'Loan'?".
2. **`describe` navigates.** Its one argument takes a type, a zone, or words:

   ```
   describe()                  → the top zones, one line each: retail (216 types): Products for individuals.
   describe("retail.lending")  → its child zones, or its types one line each when it is a leaf
   describe("Loan")            → the block, as today
   describe("late payment fee")→ the 10 best-scoring types, one line each with their zone
   ```
   An ontology with one zone answers `describe()` as today.
3. **`context` ends with zones.** When the ontology does not fit the budget, the tail after the full
   blocks lists zones (`retail.lending (37 types): …`) instead of "… and N more", so the model can ask.

If the gate fails after these three, stop and report: the fallback is Z5 alone (agents are always
given a zone), which Z-C has already measured.

## 4. What is not built

| Left out | Why |
|---|---|
| Dotted type names, imports, aliases per zone | Z2 |
| Private types, zone permissions | Z4 |
| A zone field in a one-file ontology | one way to say it: the folder |
| An embedding index for `context` | the word score is measured first (Z-D); embeddings cost credit and a dependency |
| A zone editor in the studio | the file is the source; the assistant edits it (B4) |

## 5. Z-E: the studio zone map

The reference is [mock.html](ontology_zones_plan/mock.html) (open it in a browser; 1,054 generated
types). The owner reviewed it over several rounds; these are the rules that came out, and they are
the spec:

![top level](ontology_zones_plan/top.png)
![a department](ontology_zones_plan/department.png)
![a group, one type pointed at](ontology_zones_plan/group.png)
![a type picked: the side panel](ontology_zones_plan/type.png)

- **A circle is a zone; a name tag is a type.** Every zone circle has one tag on its rim
  (`lending · 37`). A type is only a tag: no dot, no circle, and link lines end at the tag's edge.
- **One level at a time**: the focused zone and its children. Grandchildren are drawn inside as
  faint shapes with no label and no pointer events (circles for zones, small blank tags for types),
  so no circle is empty.
- **Circles sit apart.** Lines between sibling zones carry the number of links they stand for;
  pointing at a zone lights its lines and dims the rest.
- **Click a circle or its tag to go in, the empty area to go out; drag moves the view.** No wheel
  zoom. A drag is not a click.
- **In a leaf zone**, a type's links leaving the zone show as dashed tags `Customer · shared.party`
  when the type is pointed at or picked; clicking one goes there. A link named after its target
  shows no name.
- **Crumbs** (`All zones › retail › lending › loan`) and a **search box** over type and zone names
  are always in the same place.
- **The side panel** is the mock's: for a type, its zone as crumbs, owner, properties (key marked),
  "Links to" and "Linked from" with the other zone's path; for a zone, owner, "37 types in 4
  groups", what is inside, and its links to other zones folded per zone.

What differs from the mock in the real build:

| Mock | Studio |
|---|---|
| d3 from a CDN | No library: the studio has none. Sibling circles are packed by a small function of its own in `ontology.js`; the move between levels is a plain interpolation of the view. |
| its own leaf drawing | The leaf zone is drawn by the map that exists (`drawMap` in `ontology.js`: an ellipse for few types, spread by links for many), changed to tags only and given the dashed neighbours. One drawing for one-file ontologies and for leaf zones. |
| every level fits the frame | A circle is never drawn under 56 px across; when a level does not fit, it overflows and drag reaches it. |
| generated data | `/spec` from Z-C. An ontology with one zone opens straight on its types, as today. |
| its own colours | `var()` tokens of the studio theme only; dark first; no blur; draw on change. |

Check a leaf zone of 40 types for overlapping tags before calling it done: the mock only had 7–11.

## 6. How to work (for whoever implements this)

- Read first: this file, `packages/operonx-ontology/operonx_ontology/{model,loader,context,tools,admin}.py`
  (about 1,000 lines), `guide/01-ontology.md`; for Z-E, `operonx_studio/static/ontology.js` (439 lines).
- Tests: `cd packages/operonx-ontology && env -u VIRTUAL_ENV uv run pytest tests/`.
- In-house runs: `source inhouse_env.sh` as in `benchmarks/run.py`'s docstring. Never print the key.
- `git pull origin main` before each commit; commit as the repository's usual author with no
  co-author line; one PR per phase; merge a verified PR at once, except a version bump (ask).
- Remove more than you add. No `print()` in the package. No new dependency.
- A gate that fails is reported with its numbers. It is not adjusted, and the next phase does not start.
- The studio phase goes on its own branch with screenshots, and a live studio is restarted only by the owner.

## 7. Outside this plan

- **Writing 1,000 types.** The assistant-built file failed its gate in B5 (5/44 against 20/44) and
  the rerun is still open. Z-F makes the assistant build one zone at a time, which is the size it was
  measured at; whether that is good enough is B5's gate, not this plan's.
- **Past 1,000.** `load()` is the first thing to grow (2.5 s at 1,000, in a straight line). A cache of
  the parsed tree is the known answer and is not built until a number asks for it.
