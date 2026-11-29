# Claude Code as an `llm:` resource

A product built on operonx names its model in `resources.yaml`. Today that model must be an API (OpenAI-type,
Anthropic, Gemini, Azure, Databricks). This plan adds one more type: **a Claude Code session**, signed in the way the
VS Code extension is, with no API key. A graph does not know the difference.

```yaml
llm:
  drafter:                 # a Claude Code session
    api_type: claude-code
    model: sonnet
  drafter_api:             # any API, as today
    api_type: openai
    base_url: https://...
    model: ...
```

```python
answer = LLMOp.of(resource="drafter", system=..., user=...)   # unchanged
```

## Why here

The same thing is hand-built in three places already:

| Where | How it reaches a Claude Code session |
|---|---|
| mr-finance `scripts/claude_bridge.py` | a side process on a port that pretends to be an OpenAI API |
| operonx-studio (`assistant.py`, `app.py`, `chat.py`) | `claude -p` started from eight places, each setting up the sign-in directory itself |
| callbot console | not at all: only an OpenAI-type API through its own HTTP call |

Every later product (an assistant chat, a "draft this from a document" step, a news search) needs it again. The hub
is the one place all of them already go through (`create_llm`).

## What the type does

One call = one headless `claude -p` process:

- the system messages become the session's whole system prompt; the rest of the conversation is the prompt, on stdin;
- no tools, no MCP, no settings files, an empty working directory: it is a model, not an agent;
- a clean environment, so the sign-in is used and no `ANTHROPIC_*` key of the host leaks in;
- `generate` returns the answer with its token counts; `stream` yields the text as it is written;
- the cost Claude Code reports is kept as **notional** (what the call would cost on the API; the subscription bills
  nothing per call), never added to real spend;
- at most `parallel` processes at once (default 2), the rest wait;
- `response_format` with a JSON schema is passed as `--json-schema`.

What it refuses, with a clear error instead of a wrong answer: a call that passes `tools=` (use an API type for
agents that call tools), and `n > 1`. `temperature`, `top_p` and the penalties are ignored, as the CLI has no such
settings; the guide says so.

## Signing in

A Claude Code session needs a person to sign in once, in a browser. On a server there is no browser, so the type
ships the same link flow the studio uses today:

1. **start** — runs `claude auth login` with the browser turned off, reads the sign-in link it prints, returns it;
2. the person opens the link on their own machine, signs in, and is shown a code;
3. **finish** — the code is handed to the waiting process; the sign-in is stored in the resource's own directory.

```python
from operonx.providers.llms import claude_code

claude_code.status("drafter", account="lan")        # {"signed_in": False, "email": None, "source": None}
login = await claude_code.start_login("drafter", account="lan")   # login.url -> show it, open it in a new tab
await login.finish(code)                             # {"signed_in": True, "email": "...", "source": "own"}
await claude_code.logout("drafter", account="lan")
```

A product's web page (callbot's Settings, the studio) calls these three and draws the link and the code box. From a
terminal: `operonx claude status|login|logout <resource> [--account <name>]`.

### Many people, each on their own account

Several people use a product at the same moment, and each may have their own Claude subscription. So a sign-in
belongs to an **account** (any name the product gives: its user id), not only to the resource:

```python
answer = LLMOp.of(resource="drafter", account=who, system=..., user=...)   # who: a graph input
```

| Sign-in | Where it lives | Who uses it |
|---|---|---|
| a person's own | `~/.operonx/claude/<resource>/<account>/` | that person's calls only |
| the shared one (no account named) | `~/.operonx/claude/<resource>/_shared/` | anyone with no sign-in of their own |
| the machine's login | wherever Claude Code keeps it | the last fallback, only when `machine_login: true` |

A call looks them up in that order and uses the first that is signed in. Each directory is its own Claude Code
home, so two people's calls run side by side as two processes on two accounts and never see each other's sign-in,
history or limits. The `parallel` limit counts per sign-in, so one person's long draft does not hold up another's.
Two people can be in the middle of signing in at once; a person starting again replaces only their own attempt.
The run records which kind of sign-in answered (`own`, `shared`, `machine`), never the e-mail.

Rules:

- Sign-in directories are outside the project, mode 700. An account name is checked (letters, digits, `-`, `_`,
  `.`, `@`) before it becomes a directory name.
- **The machine's own login** (what VS Code on that box uses) is used only when `machine_login: true` (the default,
  so a developer's machine works with no step at all). A server for other people sets it to `false`.
- The link flow **never signs the machine's login in or out**. It only writes a directory of its own.
- `accounts: own` on the resource turns the shared sign-in and the machine's login off: every person must use
  their own. The default (`any`) allows the fallbacks.
- **Not signed in** → the call fails at once with `ClaudeCodeSignedOut` and one line saying how to sign in. No
  process is started, nothing is retried.
- A started sign-in that nobody finishes is ended after 10 minutes. The code is never logged.
- For a service many people use without subscriptions of their own, an API resource is the right choice; the guide
  says this in its first paragraph.

## Parts

- **C1 — the type.** `LLMType.CLAUDE_CODE`, `providers/llms/claude_code.py` (`ClaudeCodeConfig`, `ClaudeCodeLLM`),
  one branch in `create_llm`. Tests run against a stand-in `claude` script: no real call in the test suite.
- **C2 — signing in.** `status`, `start_login` / `finish`, `logout` in the same module, each per account;
  `ClaudeCodeSignedOut`; `account=` on `LLMOp`; `operonx claude …` in the CLI. Tests with the stand-in script (link
  printed, code accepted, code refused, timeout, two accounts at once, the lookup order).
- **C3 — the guide and the gate.** `operonx/guide/` page: the resource, the three-op pattern
  (read → `LLMOp` → check), signing in, when to use an API instead. Gate: one real call on haiku through the
  machine's login, by `LLMOp` in a graph, with the run showing tokens and the notional cost.
- **C4 — release 1.52.0.** Changelog, version bump. Merging publishes to PyPI.

## Not in this plan

- Tool calling through a Claude Code session (agents stay on API types).
- Moving the studio's eight `claude -p` call sites onto these helpers, and removing mr-finance's bridge: both become
  small follow-ups once 1.52.0 is out.
- The product side (callbot's drafting graphs and its Settings page): `docs/CONSOLE_MODEL_PLAN.md` in the callbot
  repository.
