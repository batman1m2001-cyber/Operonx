# Requirements: scoring recorded cases

A neutral stand-in for a requirements document, numbered as a real one is, so the spec beside it
can point into it. Each case is a recorded conversation; the program decides whether it breaks one
rule, with a store of examples and three models.

---

## 1. Words used here

A case file is one recorded conversation. A turn is one entry of it. An example is a phrasing kept in
the store, on the `positives` side (a breach) or the `carveouts` side (not one).

## 2. The command line

`cases.py <command>`: `ingest`, `ingest --check`, `search`, `score`, `report`. Each ends with an
exit status: 0 done, 1 not current (for `--check`), 2 failed or not started.

### 2.1 Settings

Every address, key, timeout and retry number comes from an environment variable with a default.

## 3. The outside services

### 3.1 The model service

Three models: `fast`, `careful` and `strong`; `strong` falls back to `careful`.

### 3.2 The embedding service

Vectors for texts, at most 8 texts a request.

### 3.3 In the test setting

A fake service stands in for both.

## 4. The store

### 4.1 The examples

A file of cards, each with positives and carveouts; its version is a hash of its bytes.

### 4.2 `ingest`

Every example embedded and written; the old store kept when anything fails.

### 4.3 `ingest --check`

0 when the store holds this version of the examples, 1 otherwise; nothing sent.

### 4.4 Searching

Cosine score to 6 decimals; the top k of one side, ties by id; printed as JSON.

## 5. Scoring one case

### 5.1 The case file

The case id is in its metadata, else the file name.

### 5.2 Corrections

A table of corrections applied to every turn first.

### 5.3 The transcript

One line per turn with text, numbered.

### 5.4 The gates

Three rules, no model: out of scope, a silent agent, an answering machine.

### 5.5 The screen

Short cases only: a model says whether the case is to be skipped.

### 5.6 The scan

A model names a breach, its category and the turns that show it; none ends the case.

### 5.7 The filter

Examples retrieved for the evidence; a model may clear the case.

### 5.8 The judge

Examples retrieved again; the strong model agrees or not; the severity and the result.

### 5.9 Soften

A model rewrites the reason; its failure never fails the case.

## 6. Retrieval, pools, context

### 6.1 Retrieve

Embed the query, take 10 of each side.

### 6.2 Rendering a pool

Each example in a slot, three lines.

### 6.3 Context

The turns around the evidence, merged when they overlap.

## 7. Prompts

One template per stage, split into a system and a user message.

## 8. Reading answers

### 8.1 JSON answers

A fenced or bare object holding `result`.

### 8.2 The screen's answer

An XML element.

### 8.3 True and false

Only `true` is true.

### 8.4 Turn indexes

Whole numbers from a list or a text.

### 8.5 Cited slots

Slots turned back into example ids.

## 9. When things fail

### 9.1 One request

Retried on a timeout, 429 or 5xx, with a doubling wait.

### 9.2 An answer that cannot be parsed

Asked once more.

### 9.3 The judge's fallback

The careful model answers when the strong one failed.

### 9.4 What a failed stage does

The case fails with the stage's name; soften only records it.

### 9.5 Before a batch starts

A store that is not current stops the batch with status 2.

### 9.6 Case files

A broken file is a failed case; one without a code is skipped.

## 10. The output of one case

One JSON file per case with its result, its evidence and each stage's answer.

## 11. The batch

### 11.1 Input

A folder or a list file.

### 11.2 Running

In parallel up to the concurrency; `--resume` skips cases already scored.

### 11.3 The run record

Counts, failures, skips and each model's usage.

## 12. The report

Counts by result and exit, the share flagged, the cost by model.

## 13. Not asked for

Nothing else.

## 14. What is given

Prompts, the examples, the corrections, sample cases, the fake service.
