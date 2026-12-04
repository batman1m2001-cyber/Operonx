# Ontology: what a household's wealth tool needs

Status: **written 2026-12-04**; H1–H6 on branch `feat/ontology-household-gaps`, not released (the version
bump and PyPI wait for the owner). Follows [ONTOLOGY_ZONES_PLAN.md](ONTOLOGY_ZONES_PLAN.md)
(operonx-ontology 0.3.0 on PyPI).

mr-finance (one household's wealth tool) tried 0.3.0 on its sample household: `draft` found the 11 tables,
a hand-written file loaded 12 types in 6 zones and answered on the data. Six things were missing. Its plan
(mr-finance `docs/ONTOLOGY_PLAN.md`, phase O-0) is to improve the library, not work around it.

## 1. Decisions

| # | Decision | Why |
|---|---|---|
| H1 | **An action param may be optional**: `until: {type: date, optional: true}`. Absent, it is `None` in the rules (`params.until == None`, or `is None`) and `None` to `run`. Object properties do not take `optional` (a column is always there; its value may be null). | `remember(about, text, said, refers_to?, until?)`. Passing `None` (not leaving it out) keeps `run`'s signature one shape. |
| H2 | **`context()` shows a param as a property is shown**: `kind: str [alias|habit]`, an optional one `until?: date`. | The model never saw the allowed values. |
| H3 | **A project registers its own rule functions at load**: `load(path, functions={"has_money": fn})`. A rule naming an unknown function is still a load error, listing the built-in and the registered ones. A registered name may not shadow a built-in. **`matches(text, pattern)`** is built in: `re.search`, the pattern a string literal checked at load (it compiles; no repeat inside a repeat, the shape that backtracks exponentially); a text over 10,000 characters is refused, never cut. A function that raises refuses the call with the error, it does not crash `check`. | The never-list (money, card and ID numbers) is the project's to write. Nothing is ever `eval`'d: a rule still only calls names it was given. Cutting a long text would let padding hide a number. |
| H4 | **`exists(Type, value)`**: whether a row of `Type` has that key, through the caller's scope. `exists(Type, None)` is False. | An `alias` memory must point at an account the caller sees. |
| H5 | **Composite keys**: `key: [goal_id, account_id, asset_id]`. Queries, `count()`, `check()` (no key, repeated key), actions (the key is a list or a dict, given to `run` as a tuple in key order) and `exists` take one. A link may start at such a type (`via` a column of it) but not end at one, and a `bind` link touches none: a load error says so. | `earmarks` and `market_series` have composite primary keys. Links *into* them have no single column to join on; nothing asks for one. |
| H6 | **`draft` names what it did not link**: the header lists each `*_id` column it found no table for; `draft(..., links={"transactions.counter_id": "accounts"})` (CLI `--link COLUMN=TABLE`) links it. A declared composite primary key drafts as `key: [...]`. | `counter_id` and `tx_id` name no table by their name; only a person knows. |

## 2. Phases

- [x] H1 optional action params (`Param`, tools' `required`, `run` gets `None`)
- [x] H2 `context()` shows a param's enum and whether it is optional
- [x] H3 `functions=` at load (`load`, `Ontology`, `parse*`, admin app, CLI `--functions`); `matches`
- [x] H4 `exists(Type, value)`
- [x] H5 composite keys (model, loader, query, check, actions, tools, context, draft)
- [ ] H6 `draft` lists the `*_id` columns it left; `links=` / `--link`
- [ ] guide chapter 01 and CHANGELOG for each; tests for each

Not here: links into a composite-key type; `count()` of a composite-key type on MySQL (it concatenates
the key with `||`, which MySQL reads as `or`); the release (ask the owner).
