# Ontology at 1,000 object types: zones

Status: **Z-A, Z-B, Z-C DONE** (Z-C after two failed gates, see Z-C as built); **Z-D gate FAILED, fallback Z5 taken** (its tools and navigation merged, see Z-D as built); **Z-E DONE** (studio #310); **Z-F DONE** (#383, operonx-ontology 0.3.0 on PyPI): **plan complete** (written 2026-12-03; phases as built at the end). Follows [ONTOLOGY_BUILD_PLAN.md](ONTOLOGY_BUILD_PLAN.md)
(operonx-ontology 0.2.0 on PyPI; the admin app of B4 is on main, unreleased).

The owner's target: one ontology holding **1,000 object types**, as the next milestone and not the
last. This plan makes the package and the studio hold that many. It does not write the 1,000 types
(§7).

## 0. Where 0.2.0 stands at 1,000 types

Measured on a generated bank, no model call ([scale.py](https://github.com/batman1m2001-cyber/Operonx/blob/main/packages/operonx-ontology/benchmarks/scale.py),
run from `packages/operonx-ontology` with `env -u VIRTUAL_ENV uv run python benchmarks/scale.py 30 300 1000`;
the plan was first written from a rougher probe with the same shape, numbers within 2×):

| Object types (links) | 30 (43) | 300 (418) | 1,000 (1,389) |
|---|---|---|---|
| `load()` | 0.08 s | 0.63 s | 2.2 s |
| `context(question, 1500)` | 5 ms | 74 ms | **630 ms** |
| object types `context` writes in full | 8 | 9 | 9 |
| `describe` + `query` tool schemas | 448 tokens | 3,951 | **13,260** |
| `describe()` with no object | 1,377 tokens | 14,595 | **49,354** |
| one file | 819 lines | 7,516 | **24,913** |

Four things break, and nothing else was found:

| # | What breaks | Evidence |
|---|---|---|
| 1 | The model cannot be handed the tools. | Both tool schemas list every type name as an `enum`: 13,260 tokens, over the in-house model's 8,192 window before a word of the question. |
| 2 | The model cannot look around. | `describe()` returns one line per type: 49,354 tokens. `context` ends with "… and 9xx more", which names nothing. |
| 3 | `context` is quadratic. | `Spec.hops_from` scans every link on each call and `block` calls it per type: 5 → 74 → 630 ms. |
| 4 | Nobody can own or review the file. | One YAML file of 24,913 lines; one flat list of names in the studio map. |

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
- **Past 1,000.** `load()` is the first thing to grow (2.2 s at 1,000, in a straight line). A cache of
  the parsed tree is the known answer and is not built until a number asks for it.

## Z-A as built

`benchmarks/scale.py` and `benchmarks/run.py --inside N`.

- **The bank.** Six divisions (retail, corporate, treasury, risk, operations, shared), 25 departments,
  groups of nine types on average (111 groups at 1,000), every type with a key,
  status, amount, date and up to three more properties, bound to a table of its own. Each type in a
  group links to the group's head; half as many links again cross groups, a third of them into
  `shared`. Group nouns include `claim`, `agent`, `premium` and `policy` on purpose: they are what
  makes the ACME questions hard to place among bank types.
- **ACME inside.** `bank(n, acme=True)` adds the six ACME types as zone `insurance`, so `n` counts
  them. Its queries return the same rows inside the bank as alone (checked on `holder.name`).
- **Two writers.** `flat()` gives the one file 0.2.0 reads; `write_dir()` gives the zones directory of
  §1 (143 `zone.yaml`, 112 `types.yaml` at 1,000: 111 groups and `insurance`), which nothing reads until Z-C.
- The §0 table is now this script's output; the first probe is removed.

| ACME, arm C, `inhouse`, 3 repeats | r1 | r2 | r3 |
|---|---|---|---|
| alone (6 types) | 19/44 | 19/44 | 19/44 |
| inside 1,000 types | 0/44 | 0/44 | 0/44 |

- **Inside 1,000, every question fails before the model writes a token:** vLLM answers 400, "prompt
  contains at least 8193 input tokens". The tool schemas alone are 13,260 tokens (fault 1).
- **Alone is 19/44, not 20/44.** One question ("agents and the policy they have sold that have had a
  claim…") was right 3/3 on 2026-12-03 00:07 and wrong 3/3 today. Its context and tool schemas are
  byte-identical between the code of that run (40280284) and main (md5 `ae732b96` / `3ad0fc93`): the
  model now writes `policy.` where it wrote `policies_sold.`, so the change is on the model side.
  **The Z-C and Z-D gates compare against today's 19/44.**

## Z-B as built

Gate met: at 1,000 types `context` takes 20 ms (mean of the three bank questions, the first one
building the index; 2.5 ms after that) and `describe()` 2 ms. Before: 630 ms and 245 ms.

| types | context_ms before → after | describe_all_ms before → after |
|---|---|---|
| 30 | 4.9 → 1.6 | 0.4 → 0.0 |
| 300 | 73.6 → 5.8 | 20.7 → 0.6 |
| 1,000 | 630 → 20 | 245 → 2 |

- **`Spec` indexes** (`model.py`), each a `cached_property` built on first use (a `Spec` never
  changes): the steps out of each type (`hops_from` was a scan of every link per call), the type a
  word names (`_names_type`), the types that own each property name (`_elsewhere`), the actions on
  each type (`actions_on`, new; `block` scanned every action).
- **`context.py`:** `score` reads a word → {type: weight} index built once per spec instead of
  splitting every description on every question; `_words` is cached (names and descriptions repeat
  across types). `block` and `outline` are cached per spec. `render` stops adding up blocks once the
  whole ontology cannot fit (it built all 1,000 first), and keeps a set beside its order list
  (two `not in list` scans were quadratic).
- **Byte-identical:** 1,503 outputs compared before and after with `cmp`: `describe` with no
  argument, of every type and of an unknown one, `context` at budgets 300/1,500/4,000 for every
  ACME and BIRD question on the four `examples/*.yaml`, a bank of 300 for six questions, and
  `resolve` of seven paths (errors included) from eight types per ontology. Scores are sums of
  halves, so adding them per word instead of per type gives the same floats.
- Not touched: `load()` (2.2 s at 1,000, §7) and what the output says (Z-D).

## Z-C as built

**Gate not met.** `onto.zone("insurance")` inside the 1,000-type bank, inhouse model, 3 runs:
**14, 15, 15 / 44** (33.3% ± 1.3%). ACME alone today: 19, 19, 19. Needed: within 1 (≥ 18).
Not adjusted; Z-D not started.

Per question, against today's alone runs (`$S/za/acme_C_r*.json`):

| question | alone | zone | what the model wrote in the zone |
|---|---|---|---|
| b4236934056f, 39301bf92f7e, 66ee72a95208 | 3/3 | 0/3 | `party.name`, `policy.policy_number`, `claim.*` from Party, not `policies_sold.` / `claims.` |
| ecee6bdd5000 | 3/3 | 0/3 | `catastrophe_id` instead of `catastrophe.name` |
| 5b813c2c3d79 | 3/3 | 0/3 | `total_loss` instead of `loss` |
| 6da3f7fcefcd | 0/3 | 2/3 | (the other way) |

What differs between the two contexts (same budget; 4,602 chars in the zone vs 3,309 alone):
the head names the ontology "bank" (not "acme_insurance"), and Z5's one-link-away rule adds three
bank types as full blocks (CorporatePremiumDocument, OperationsOrderHistory, RiskLimitEvent), their
steps on Claim/Coverage/Catastrophe and their names in the tool enums. Nothing else changes.

Built (all tests pass, byte-identical to Z-B on the 1,503 snapshot outputs):

- **Directory load** (`loader.parse_path`/`parse_dir`): `ontology.yaml` at the top, `zone.yaml`
  (`description`, `owner`, inherited), one folder per zone; every problem carries its file, line and
  column. Duplicate type names name both files; Z3 (a link in its `from` type's zone, an action in
  its `on` type's zone) is checked, and skipped for a type already reported twice.
- **`Spec.zones` / `zone_of` / `in_zone()`**; a one-file ontology has none and may not write them.
- **`onto.zone(path)`** (Z5 view), **`check(zone=)`** (a zone's own objects and links only),
  **CLI** `check DIR [db] --zone PATH`, **admin** reloads a directory when any YAML in it changes.
- **Bank at 1,000** written as 143 zones loads in 2.28 s; planted errors each point at their file.
- `benchmarks/run.py --inside 1000 --zone insurance`.

Options for the owner (each needs a gate rerun, inhouse $0):

1. Neighbours as one-line outlines (name + the step), not full blocks, and not in the enums.
2. No neighbours in the view: links leaving the zone show only as steps.
3. Keep the zone view as is and name the head after the zone, not the ontology.

**Option 1 built (owner's pick), gate FAILED again: 14, 14, 14 / 44.** Neighbours are one line each
under "Other zones, one step away:" and out of the tool enums (`Spec.outside`). The same five
questions are lost. Ablation on those five (inhouse, 2 runs each, the rest of the prompt fixed):

| what the model sees | right |
|---|---|
| ACME alone | 10/10 |
| ACME alone, head named "bank" | 6/10 |
| zone, head "acme_insurance", no steps out, no tail | 10/10 |
| zone, head "acme_insurance", steps out, no tail | 6/10 |
| zone, head "acme_insurance", tail, no steps out | 2/10 |
| zone, no steps out, no tail, head "insurance" / "bank" | 8/10 / 6/10 |

The inhouse model answers the same way every run (± 0), and these five flip on any change to the
prompt, the ontology's name included. Owner decides: hide other zones from what the model sees
(steps and tail) and name the head after the zone, or change how the gate is measured.

**Final (owner's pick): gate MET, 19, 19, 19 / 44**, the same as ACME alone. A zone view is named
after its zone and shows the model only its own types: no step into another zone in a block or an
outline, no other zone's types in `describe()` or the tool enums. The links stay in the view, so a
query that steps into another zone still runs. The insurance context differs from ACME alone only
in its head ("Ontology insurance" for "Ontology acme_insurance"). This replaces Z5's "one link
away" for what a model sees; Z-D's describe navigation is where other zones get found.

## Z-D as built

**Gate not met; the fallback is taken.** ACME inside the 1,000-type bank, whole ontology, inhouse,
3 runs, needed within 2 of ACME alone:

| build | inside 1,000 | ACME alone | needed |
|---|---|---|---|
| the three changes of §3 | 13, 13, 13 / 44 | 19, 19, 19 | ≥ 17 |
| plus plurals in the word score (`policies` → `policy`) | 14, 14, 14 / 44 | 20, 20, 19 | ≥ 18 |

Why, from the runs (the model answers the same way every run):

- **The word score cannot pick ACME's types out of 1,000.** "How many policies do we have?" scored
  every type 0 (`policies` did not match `Policy`), so the context opened on the first types in file
  order. With plurals matched, generated look-alikes (`CorporatePremiumDocument`, `OperationsClaim…`)
  still outscore `Party` and `Premium` on about 18 questions, which then lack the block they need.
- **Some prompts pass 8,192 tokens** on the inhouse model and get a 400.
- **The zones tail misleads:** "insurance (6 types)" led the model to `query(object="insurance")`.

Per §3 the fallback is Z5 alone: an agent is given a zone (`onto.zone("insurance")`: 19/44, Z-C).
The plurals change is not kept: it did not pass the gate and it reordered blocks below 60 types.

What is merged, because a whole ontology must still be usable by a model, even if not as well as a
zone:

- **No `enum` of type names past 60** (`tools.ENUM_MAX`). Tool schemas: **341 tokens** at 300 and at
  1,000 types (13,260 before); a wrong name says "(N of them: describe finds them)".
- **`describe` navigates past 60:** no argument lists the top zones (138 tokens at 1,000; 49,354
  before), a zone lists its child zones and own types, other words list the 10 best-scoring types
  with their zone, and a miss suggests the closest name.
- **`context` ends with the top zones** instead of "… and N more" when the ontology has zones and
  does not fit.
- **Below 60 types nothing changes:** the 1,503 Z-B snapshot outputs are byte-identical except
  `describe("Nope")` on the 300-type bank (it no longer lists 300 names). `zone("insurance")`'s
  context for all 44 questions and its tool schemas are byte-identical to main, so Z-C's 19/44 holds.
- `benchmarks/run.py --inside N` loads the bank as a directory (zones), as an agent would.

```
before (1,000 types)                       after
describe+query schemas   13,260 tokens  →  341
describe()               49,354 tokens  →  138: "corporate (190 types): Products and services for companies." …
describe("claim payment") error         →  10 best types, "Claim: A claim made on a policy. … [zone insurance]"
context tail             "… and 9xx more" → "Zones (describe one to see what is in it): …"
```

If a whole-ontology agent is wanted later, the measured gap is choosing types, not fitting them:
§4's embedding index is the next thing to measure, and it costs credit.

## Z-E as built

Studio #310, `ontology.js` and `studio.css` only. Gate met: layout check **0 findings at
1280/800/400** in six views of the generated bank (top, a department, a group, a leaf, a 40-type
leaf, a type picked) and on the shop demo, whose map is **pixel-identical to main** at all three
widths. Screenshots are in the PR (`docs/data_hub/zones_*.png` in the studio repo).

```mermaid
flowchart LR
  spec["/spec"] --> many{"more than one zone?"}
  many -- no --> map["drawMap: the one-file map, unchanged"]
  many -- yes --> tree["zoneTree + pack: circles sized by types"]
  tree --> level{"focus is a leaf?"}
  level -- no --> zmap["zoneMap: one level, rim tags, link-count lines"] --> zside["zoneSide: owner, inside, links to other zones"]
  level -- yes --> leaf["drawMap(spec, types, zone): + dashed tags to other zones"] --> tside["detail: zone path, Links to / Linked from"]
```

As §5 says, with these differences, each found on the screenshots:

- **Fit, not a 56 px floor.** With the floor, the top level zoomed until `insurance` (6 types) was
  56 px, and the six big zones fell off the frame with one tag showing. Now a zone fits its own
  circle in the frame, the top fits its children, and a child is never under **30% of its biggest
  sibling's radius** (set in `pack`, before placing, so circles still never overlap).
- **Link counts show on hover**, on the line between two circles; at rest only the line's width
  tells the count (`1 + 0.6·log2 n`). Ten numbers at once on the top level were noise.
- **A type's dashed neighbours**: at most 6 (3 per band, the nearer band first), then "+N more in
  the panel" under the bottom band.
- **Search** ranks an exact name first, then names that start with the query: "AuditRea" picked
  `CorporateAuditReason` before `AuditReason` until then.
- Long names in the side panel: a link row wraps its zone path under the type, and a folded zone
  path ends in "…" with the full path on hover (the layout check flagged both at 1280 and 400).

The 40-type leaf was a copy of the bank with 22 types added to one group: no tags overlap; names
over 24 characters end in "…" with the full name on hover. Interactions were driven in Playwright
(in, out, hover, a dashed tag jumping to another zone, a drag that does not click, search) with no
page errors. pytest 762 passed, node tests 230 passed.

## Z-F as built

Gate met before publishing: the 0.3.0 wheel (`uv build --wheel`) installed with `pip` into a new
`python -m venv`, nothing else in it, loads the generated bank as a directory: **1,000 types, 143
zones, 2.4 s**. `zone("insurance")` holds the six ACME types, and
`python -m operonx_ontology check bank/ acme.db --zone insurance` reports 0 problems. The same check
from PyPI after the merge (`pip install operonx-ontology==0.3.0` in a new venv): the same 1,000 types,
143 zones, 2.4 s, 0 problems. No other project depends on operonx-ontology, so none was bumped.

- **Chapter 01, "Many types: a directory of zones".** The shop split into two zones as files
  (`ontology.yaml`, a `zone.yaml`, two `types.yaml`), the three ownership rules (unique type names,
  a link in its `from` type's zone, an action in its `on` type's zone), `o.zone(path)` and
  `check(zone=...)` in one tested snippet, the `--zone` command, and what `describe` and `context`
  do past 60 types. The snippet asserts the zone's context leaves out the other zone's type and that
  its query still steps across.
- **Chapter 02, "A large business: one zone at a time".** Zones first, from the business's own
  division, with `shared` for types every zone uses; steps 1–6 per zone; `check --zone` after each
  edit and the whole directory at the end; open questions to each zone's owner; a duplicate name is
  a question for the owners, never a rename.
- The guide index and the package README name zones; CHANGELOG gives 0.3.0 its entries (Z-B–Z-F,
  and the admin app and chapter 02 that were waiting since 0.2.0).
- Package tests, guide snippets included: 93 passed, 2 skipped.

```
operonx_ontology/guide/
  README.md                    + zones in the two chapter lines
  01-ontology.md               + Many types: a directory of zones
  02-build-from-documents.md   + A large business: one zone at a time
```

