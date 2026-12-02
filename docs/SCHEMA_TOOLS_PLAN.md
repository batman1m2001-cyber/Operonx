# Schema tools: agents with tools on endpoints that have no tool calling

Status: **PLAN** (2026-12-02). Not started. Part of [ONTOLOGY_PLAN.md](ONTOLOGY_PLAN.md) (its benchmarks run on
the in-house model), but useful on its own: any agent with tools on `inhouse`.

## 0. The problem, measured

`operonx-agents` sends an agent's tools in the API's `tools=` field. The in-house endpoint (`inhouse`,
`google/gemma-4-E2B-it` on vLLM, production `http://192.168.1.32:8689/v1`) refuses every such request.
Measured 2026-12-02 with exactly what the runner sends (tools, no `tool_choice`):

```
400 "auto" tool choice requires --enable-auto-tool-choice and --tool-call-parser to be set
```

The same endpoint **enforces** `response_format: json_schema` ([AGENTS_V2_PLAN.md](AGENTS_V2_PLAN.md) §2c: in-enum
under a prompt demanding "banana", an invalid schema → 400). Its context is `max_model_len: 8192`
(`/v1/models`, same day).

So an agent with tools cannot run on `inhouse` today, though the endpoint can already be made to answer in an
exact JSON shape. This plan carries tool calls in that shape.

## 1. Declaration: on the resource, never on the agent or the tool

A tool is written once (`@tool`, `ToolSpec`, an op as a tool, MCP) and an agent lists it once. **How** a call
travels is a property of the endpoint, declared on its `llm:` block next to `structured_output`:

```yaml
llm:
  inhouse:
    api_type: openai
    base_url: ${LLM_API_URL}
    model: google/gemma-4-E2B-it
    structured_output: native   # json_schema is enforced (measured)
    tool_calling: schema        # tools travel inside that json_schema
  qwen3.7-plus:
    api_type: openai
    structured_output: tool
    tool_calling: api           # the default: the API's own tools= field
```

| Value | Meaning |
|---|---|
| `api` (default) | Today's behaviour, unchanged: `tools=` and `tool_choice=` on the request. |
| `schema` | No `tools=` is ever sent. The tool list goes in the system prompt and the answer is constrained by a `json_schema` that is either one tool call or the final answer. |
| `none` | The endpoint cannot carry tools. An agent with tools is refused at run start. |

The name is `api`, not `native`, on purpose: `structured_output: native` already means "json_schema", which is
the mechanism `schema` uses. Two different words for two different things.

## 2. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | `tool_calling` lives on `LLMConfig` (operonx core, next to `structured_output`); `Model.tool_calling()` reads it like `structured_output()`. Nothing on `Agent`, `Toolset` or a tool. | One tool definition, one agent definition; the endpoint decides the wire. |
| D2 | `tool_calling: schema` requires `structured_output: native`. Any other pairing is refused when the config loads, with the reason. | `schema` is only safe when the gateway enforces the schema. A 2B model's free-text JSON (`prompted`) fails silently; `tool` needs the API tools this endpoint lacks. |
| D3 | One transport per run. At run start the primary resource and every `fallback=` resource are resolved; if their `tool_calling` differ, the run is refused before any model call, naming both. | A fallback mid-run must not switch the wire under a conversation. `Model("inhouse", fallback=["qwen3.7-plus"])` is a documented pattern, so this case is real. |
| D4 | The stored conversation stays canonical: assistant `tool_calls: [{id, name, args}]` + `role: tool` messages, as today. `schema` is a wire format only, inside `Runner._call_model`: canonical → rendered text on the way out, JSON → `ModelResponse.tool_calls` on the way back. | Run states, sessions, resume, compaction, approvals, traces and the studio keep one shape. A session can move between an `api` and a `schema` resource across runs. |
| D5 | Wire format. The system prompt gets a deterministic **Tools** block (each tool's name, description, parameter schema; byte-stable for prompt caching). `response_format` is a `json_schema` `anyOf` of one branch per tool, `{"tool": {"const": "<name>"}, "args": <its parameters>}`, plus `{"final": <output schema, or string>}`. | The model can only emit a known tool with schema-valid arguments, or a final answer. |
| D6 | One tool call per turn under `schema`. | Small models; parallel calls can come later as a `calls` array if measured to help. |
| D7 | The last budgeted turn (today `tool_choice: "none"`) sends a schema with only the `final` branch. | Same budget semantics as `api`. |
| D8 | Past calls are rendered as the assistant's own JSON; results as a user message `Result of <name> (<id>): …`, errors marked. The `role: tool` form is used instead only if T0 measures that the parser-less endpoint accepts it. | Unknown today; measured, not guessed. |
| D9 | Validation is unchanged: tool arguments go through the tool's own validation in dispatch, the final answer through the output layer. A reply that is not one of the branches is re-asked (`REASK`), counted against `output_retries`. | No gateway is trusted alone (AGENTS_V2 §2c). |
| D10 | Visible everywhere: each model span carries `tool_calling`; `Agent.describe()` and the studio agent card show it per resource; the call ids are `sc-<turn>-<n>`. | Nobody has to guess which path ran. |
| D11 | `probe` learns two more requests: `api-tool` (tools with auto choice: a call, or a 400) and `schema-union` (the `anyOf`/`const` schema: a valid branch under a prompt that pushes outside it). It then also prints what to declare for `tool_calling`: `api` if a call came back, else `schema` if the union is honoured and json_schema is enforced, else `none`. | Declarations are measured, as for `structured_output`. |

## 3. Phases

| Phase | Work | Gate |
|---|---|---|
| **T0 Measure** ($0) | Add D11 to `probe`; run it on `inhouse` and one API model. Also measure: does vLLM accept `role: tool` messages without the parser (D8)? Token size of the Tools block for the eval agent, against 8192. | A filled table. If vLLM does not honour `anyOf` + `const`, switch D5 to two constrained steps (pick the tool by enum, then its args) and record why. |
| **T1 Declaration** | `LLMConfig.tool_calling` + D2 validator (operonx core); `Model.tool_calling()`; D3 and `none` checks at run start (operonx-agents). | Offline tests: each refused pairing gives its message; a mixed fallback is refused before any request. |
| **T2 Wire** | `operonx_agents/model/schema_tools.py` (render + parse) and the `schema` branch of `Runner._call_model`. Dispatch, policy, approvals untouched. | Offline tests with the scripted model: call round trip, final answer, last turn final-only, invalid reply re-asked, a parked approval resumes, compaction unchanged; the stored conversation is byte-identical in shape to an `api` run. |
| **T3 Live gate** ($0 on `inhouse`) | The package's support eval (`evals/`) on `inhouse` + `schema`, and on `qwen3.7-plus` + `api` as the reference. | Every case ends (completed or a named limit), no crash, no malformed call reaches dispatch. Pass rates of both reported side by side; the owner reads them. |
| **T4 Ship** | Guide page, CHANGELOG, studio agent card line (studio repo). Releases: operonx minor (T1 field) and operonx-agents minor. | Ask before merging either version bump: merging a bump publishes. |

## 4. Budget and risks

- `inhouse` costs $0. The `qwen3.7-plus` reference run in T3 is one pass of the eval, under $0.10.
- 8192 tokens of context: the Tools block plus the conversation must fit; T0 measures the block, and agents on
  `inhouse` need a `ContextPolicy` window under 8192.
- Constrained decoding with a large `anyOf` may be slower; T3 reports latency per turn next to `api`.
