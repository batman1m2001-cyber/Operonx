"""``api_type: claude-code`` — a Claude Code session as a model, no API key.

    llm:drafter:
      api_type: claude-code
      model: sonnet

One call is one headless ``claude -p`` process: the system messages as its whole system prompt, the rest
of the conversation as the prompt, no tools, no MCP, no settings, an empty working directory. A photo
(``image_url``) or a PDF (``file``) in a message, as a ``data:`` URL, goes in as a content block; the
model reads it itself. It answers
with whatever sign-in it finds, looked up in this order:

1. the caller's own — ``<root>/<account>/``, when the call runs inside ``use_account("lan")``;
2. the shared one — ``<root>/_shared/``;
3. the machine's own login (what VS Code on the box uses), when ``machine_login`` is true.

``<root>`` is ``~/.operonx/claude`` (``home:`` on the resource, or ``OPERONX_CLAUDE_HOME``). Each directory
is its own Claude Code home, so two people's calls run as two processes on two accounts. Nobody signed in
raises :class:`ClaudeCodeSignedOut` before any process starts.

Signing in needs a browser, and a server has none: :func:`start_login` runs ``claude auth login`` with the
browser off and hands back the link it prints; the person opens it anywhere, and gives the code the page
shows to :meth:`Login.finish`. That only ever writes ``<root>/…``, never the machine's login.

The cost Claude Code reports is notional (what the call would cost on the API — a subscription bills
nothing per call): it rides on ``usage.notional_cost_usd`` and is never the op's ``cost_usd``.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import glob
import json
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, Iterator, List, Optional, Tuple

from operonx.providers.llms.base import BaseLLM

__all__ = [
    "ClaudeCodeLLM",
    "ClaudeCodeError",
    "ClaudeCodeSignedOut",
    "Login",
    "find_claude",
    "home_of",
    "logout",
    "own_status",
    "start_login",
    "status",
    "use_account",
]

SHARED = "_shared"
_reaping: set = set()  # the processes let go after their answer, until they have ended (ClaudeCodeLLM._let_go)
LOGIN_METHODS = {"claudeai": "--claudeai", "console": "--console", "sso": "--sso"}
#: seconds a started sign-in waits for its code before it is ended
LOGIN_WAIT_S = 600
_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,119}$")
_account: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "operonx_claude_account", default=None
)
#: signed-in directories, remembered for a while: {path: (until, email)}. A signed-out one is asked again.
_known: Dict[str, Tuple[float, Optional[str]]] = {}
_KNOWN_S = 300.0
#: one gate per sign-in, so one person's long call never holds up another's
_gates: Dict[Tuple[str, int], asyncio.Semaphore] = {}


class ClaudeCodeError(RuntimeError):
    """The Claude Code process did not start, did not answer, or answered with an error."""


class ClaudeCodeSignedOut(ClaudeCodeError):
    """No sign-in this call may use is signed in. Nothing was started."""


@contextlib.contextmanager
def use_account(account: Optional[str]) -> Iterator[None]:
    """Calls made inside run on *account*'s own sign-in when it has one::

        with claude_code.use_account(user_id):
            await draft.run(...)

    It follows the tasks and threads started inside it. None: no account, the shared sign-in.
    """
    token = _account.set(_checked(account))
    try:
        yield
    finally:
        _account.reset(token)


def _checked(account: Optional[str]) -> Optional[str]:
    if account is None or account == "":
        return None
    account = str(account)
    if account == SHARED or not _ACCOUNT_RE.match(account) or ".." in account:
        raise ValueError(
            f"Claude Code account {account!r}: letters, digits and . _ @ - only (it names a directory)"
        )
    return account


def find_claude() -> Optional[str]:
    """The ``claude`` binary: ``OPERONX_CLAUDE_BIN``, then PATH, then the newest VS Code extension's own."""
    explicit = os.environ.get("OPERONX_CLAUDE_BIN")
    if explicit:
        return explicit if Path(explicit).is_file() else None
    found = shutil.which("claude")
    if found:
        return found

    def version(path: str) -> List[int]:
        m = re.search(r"claude-code-(\d+)\.(\d+)\.(\d+)", path)
        return [int(g) for g in m.groups()] if m else [0, 0, 0]

    shipped: List[str] = []
    for base in (
        "~/.vscode-server/extensions",
        "~/.vscode/extensions",
        "~/.cursor-server/extensions",
    ):
        shipped += glob.glob(
            os.path.expanduser(f"{base}/anthropic.claude-code-*/resources/native-binary/claude")
        )
    return max(shipped, key=version) if shipped else None


def _binary() -> str:
    found = find_claude()
    if found is None:
        raise ClaudeCodeError(
            "claude not found: install Claude Code (or its VS Code extension) on this machine, or set "
            "OPERONX_CLAUDE_BIN"
        )
    return found


def _root(root: Optional[Any] = None) -> Path:
    raw = root or os.environ.get("OPERONX_CLAUDE_HOME") or "~/.operonx/claude"
    return Path(str(raw)).expanduser()


def home_of(account: Optional[str] = None, root: Optional[Any] = None) -> Path:
    """The sign-in directory of *account* (None: the shared one)."""
    return _root(root) / (_checked(account) or SHARED)


def _env(home: Optional[Path]) -> Dict[str, str]:
    """A clean environment: the sign-in is used, and no key or Claude session of the host leaks in."""
    env = {
        "HOME": os.path.expanduser("~"),
        "PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
    }
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    if home is not None:
        env["CLAUDE_CONFIG_DIR"] = str(home)
    return env


async def _auth_status(home: Optional[Path]) -> Dict[str, Any]:
    """``claude auth status --json`` for *home* (None: the machine's login). {} when it cannot be read."""
    if home is not None and not home.is_dir():
        return {}
    try:
        proc = await asyncio.create_subprocess_exec(
            _binary(), "auth", "status", "--json", env=_env(home),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        out, _ = await asyncio.wait_for(proc.communicate(), 20)
        return json.loads(out.decode() or "{}")
    except (ClaudeCodeError, OSError, ValueError, asyncio.TimeoutError):
        return {}


async def _signed_in(home: Optional[Path], fresh: bool = False) -> Tuple[bool, Optional[str]]:
    key = str(home) if home is not None else ""
    seen = _known.get(key)
    if seen and not fresh and seen[0] > time.monotonic():
        return True, seen[1]
    got = await _auth_status(home)
    if got.get("loggedIn"):
        _known[key] = (time.monotonic() + _KNOWN_S, got.get("email"))
        return True, got.get("email")
    _known.pop(key, None)
    return False, None


async def own_status(
    account: Optional[str] = None, *, root: Optional[Any] = None, fresh: bool = True
) -> Dict[str, Any]:
    """That one directory's sign-in: ``{"signed_in", "email"}`` (*account* None: the shared one)."""
    signed, email = await _signed_in(home_of(account, root), fresh)
    return {"signed_in": signed, "email": email}


async def _pick(
    account: Optional[str],
    root: Optional[Any],
    machine_login: bool,
    accounts: str,
    fresh: bool = False,
) -> Tuple[Optional[str], Optional[Path], Optional[str]]:
    """``(source, home, email)`` of the sign-in a call would use; source None: none is signed in."""
    if account:
        home = home_of(account, root)
        signed, email = await _signed_in(home, fresh)
        if signed:
            return "own", home, email
    if accounts == "own":
        return None, None, None
    home = home_of(None, root)
    signed, email = await _signed_in(home, fresh)
    if signed:
        return "shared", home, email
    if machine_login:
        signed, email = await _signed_in(None, fresh)
        if signed:
            return "machine", None, email
    return None, None, None


async def status(
    account: Optional[str] = None,
    *,
    root: Optional[Any] = None,
    machine_login: bool = True,
    accounts: str = "any",
    fresh: bool = True,
) -> Dict[str, Any]:
    """The sign-in a call by *account* would run on:
    ``{"signed_in", "email", "source"}``, source ``own`` / ``shared`` / ``machine`` / None."""
    source, _, email = await _pick(_checked(account), root, machine_login, accounts, fresh)
    return {"signed_in": source is not None, "email": email, "source": source}


class Login:
    """A sign-in that waits for its code. ``url`` is the page the person opens."""

    def __init__(self, proc: Any, url: str, home: Path, method: str) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.url = url
        self.method = method
        self.home = home
        self.started = time.time()
        self._proc = proc
        self._timer = asyncio.get_running_loop().call_later(
            LOGIN_WAIT_S, lambda: asyncio.ensure_future(self.cancel())
        )

    @property
    def ended(self) -> bool:
        return self._proc.returncode is not None

    async def finish(self, code: str) -> Dict[str, Any]:
        """Hand over the code the sign-in page showed. ``{"signed_in", "email", "error"}``; the code is
        never kept, and never part of the error."""
        code = str(code or "").strip()
        if not code or len(code) > 2000 or "\n" in code:
            return {
                "signed_in": False,
                "email": None,
                "error": "Paste the code the sign-in page showed",
            }
        if self.ended:
            return {
                "signed_in": False,
                "email": None,
                "error": "That sign-in has ended — start again",
            }
        said = b""
        try:
            self._proc.stdin.write(code.encode() + b"\n")
            await self._proc.stdin.drain()
            said, _ = await asyncio.wait_for(self._proc.communicate(), 60)
        except (asyncio.TimeoutError, OSError):
            pass
        rc = self._proc.returncode
        await self.cancel()
        signed, email = await _signed_in(self.home, fresh=True)
        if rc == 0 and signed:
            return {"signed_in": True, "email": email, "error": None}
        lines = [ln for ln in (said or b"").decode(errors="replace").splitlines() if ln.strip()]
        why = (lines[-1] if lines else "the sign-in did not finish").replace(code, "…")[:300]
        return {"signed_in": False, "email": None, "error": why}

    async def cancel(self) -> None:
        self._timer.cancel()
        if self._proc.returncode is None:
            self._proc.kill()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._proc.wait(), 5)


async def start_login(
    account: Optional[str] = None, *, root: Optional[Any] = None, method: str = "claudeai"
) -> Login:
    """Start a sign-in into *account*'s own directory (None: the shared one) and return it with its link.

    Never the machine's login. The caller keeps the :class:`Login` until ``finish`` or ``cancel``; left
    alone it ends itself after ten minutes.
    """
    if method not in LOGIN_METHODS:
        raise ValueError(f"method is one of {', '.join(LOGIN_METHODS)}")
    home = home_of(account, root)
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(home, 0o700)
    env = _env(home)
    env["BROWSER"] = "true"  # never a browser on this machine: the person opens the link
    proc = await asyncio.create_subprocess_exec(
        _binary(), "auth", "login", LOGIN_METHODS[method], env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT, start_new_session=True,
    )  # fmt: skip
    seen = b""
    url = None
    end = time.monotonic() + 20
    try:
        while url is None and time.monotonic() < end:
            chunk = await asyncio.wait_for(proc.stdout.read(4096), max(0.1, end - time.monotonic()))
            if not chunk:
                break
            seen += chunk
            m = re.search(rb"https://\S+", seen)
            if m and m.end() < len(seen):  # whole: something follows it
                url = m.group(0).decode()
    except asyncio.TimeoutError:
        pass
    if url is None:
        if proc.returncode is None:
            proc.kill()
        tail = seen.decode(errors="replace").strip()[-300:]
        raise ClaudeCodeError("The sign-in did not start" + (f": {tail}" if tail else ""))
    _known.pop(str(home), None)
    return Login(proc, url, home, method)


async def logout(account: Optional[str] = None, *, root: Optional[Any] = None) -> Dict[str, Any]:
    """Sign *account*'s own directory out (None: the shared one). Never the machine's login."""
    home = home_of(account, root)
    if home.is_dir():
        proc = await asyncio.create_subprocess_exec(
            _binary(), "auth", "logout", env=_env(home), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        try:
            await asyncio.wait_for(proc.wait(), 30)
        except asyncio.TimeoutError:
            proc.kill()
    return await own_status(account, root=root)


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # the content-parts form
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return str(content or "")


_DATA_URL = re.compile(r"^data:([^;,]+);base64,(.*)$", re.S)


def _media(part: Any) -> Optional[Dict[str, Any]]:
    """A content part that is not text, as a Claude content block; None for a text part.

    ``image_url`` (a photo) and ``file`` (a PDF, OpenAI's ``file_data``) come as ``data:`` URLs."""
    if not isinstance(part, dict):
        return None
    kind = part.get("type")
    if kind == "image_url":
        raw = part.get("image_url")
        url, block = (raw.get("url") if isinstance(raw, dict) else raw), "image"
    elif kind == "file":
        url, block = (part.get("file") or {}).get("file_data"), "document"
    else:
        return None
    m = _DATA_URL.match(str(url or ""))
    if not m:
        raise ClaudeCodeError(
            f"a claude-code resource reads a {kind} part only as a data: URL (base64)"
        )
    return {
        "type": block,
        "source": {"type": "base64", "media_type": m.group(1), "data": m.group(2)},
    }


def _blocks(turns: List[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """The conversation as Claude content blocks when it holds a photo or a PDF; None when it is text only."""
    if not any(
        _media(p) for m in turns if isinstance(m.get("content"), list) for p in m["content"]
    ):
        return None
    out: List[Dict[str, Any]] = []
    for m in turns:
        if len(turns) > 1:
            out.append({"type": "text", "text": f"[{m.get('role')}]"})
        parts = m.get("content") if isinstance(m.get("content"), list) else [m.get("content")]
        for p in parts:
            block = _media(p)
            text = _text([p] if isinstance(p, dict) else p)
            out.append(block or {"type": "text", "text": text})
    return [b for b in out if b["type"] != "text" or b["text"]]


def _split(messages: Any) -> Tuple[str, str, bool]:
    """(the system prompt, the prompt, media): every system message, then the conversation as labelled turns.

    A conversation with a photo or a PDF in it (*media*) is one ``stream-json`` user message of content
    blocks (``claude -p --input-format stream-json``)."""
    messages = [dict(m) for m in messages or []]
    system = "\n\n".join(_text(m.get("content")) for m in messages if m.get("role") == "system")
    turns = [m for m in messages if m.get("role") != "system"]
    blocks = _blocks(turns)
    if blocks is not None:
        return (
            system,
            json.dumps({"type": "user", "message": {"role": "user", "content": blocks}}) + "\n",
            True,
        )
    if len(turns) == 1:
        return system, _text(turns[0].get("content")), False
    return (
        system,
        "\n\n".join(f"[{m.get('role')}]\n{_text(m.get('content'))}" for m in turns),
        False,
    )


def _result(out: bytes) -> Dict[str, Any]:
    """The call's result: the one JSON object, or the ``result`` event of a stream."""
    try:
        got = json.loads(out.decode() or "{}")
        return got if isinstance(got, dict) else {}
    except json.JSONDecodeError:
        pass
    for line in reversed(out.decode(errors="replace").splitlines()):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            return event
    return {}


def _schema(response_format: Any) -> Optional[str]:
    if isinstance(response_format, dict) and response_format.get("type") == "json_schema":
        schema = (response_format.get("json_schema") or {}).get("schema")
        if schema:
            return json.dumps(schema)
    return None


def _usage(got: Dict[str, Any]) -> Any:
    from openai.types import CompletionUsage
    from openai.types.completion_usage import PromptTokensDetails

    u = got.get("usage") or {}
    kinds = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    tokens_in = sum(int(u.get(k) or 0) for k in kinds)
    tokens_out = int(u.get("output_tokens") or 0)
    return CompletionUsage(
        prompt_tokens=tokens_in,
        completion_tokens=tokens_out,
        total_tokens=tokens_in + tokens_out,
        prompt_tokens_details=PromptTokensDetails(
            cached_tokens=int(u.get("cache_read_input_tokens") or 0)
        ),
        notional_cost_usd=got.get("total_cost_usd"),
    )


class ClaudeCodeLLM(BaseLLM):
    """Answers with a headless Claude Code session (see the module's docstring)."""

    async def account_status(
        self, account: Optional[str] = None, fresh: bool = True
    ) -> Dict[str, Any]:
        """The sign-in a call by *account* on this resource would use."""
        c = self.config
        return await status(
            account, root=c.home, machine_login=c.machine_login, accounts=c.accounts, fresh=fresh
        )

    def _refuse(self, n: Any, tools: Any, kwargs: Dict[str, Any]) -> None:
        if tools or kwargs.get("tool_choice"):
            raise ClaudeCodeError(
                "a claude-code resource answers in text and calls no tools: give the agent an API "
                "resource (openai, anthropic, …)"
            )
        if n and int(n) > 1:
            raise ClaudeCodeError("a claude-code resource gives one answer per call (n=1)")

    async def _start(self, messages: Any, response_format: Any, stream: bool):
        """``(process, gate, working directory, source)`` with the prompt already sent."""
        c = self.config
        source, home, _ = await _pick(_account.get(), c.home, c.machine_login, c.accounts)
        if source is None:
            who = _account.get()
            raise ClaudeCodeSignedOut(
                "Claude Code is not signed in"
                + (f" for {who!r}" if who else "")
                + ": sign in on the product's Settings page, or run `operonx claude login`"
            )
        system, prompt, media = _split(messages)
        cmd = [
            _binary(), "-p", "--model", c.model, "--tools", "", "--setting-sources=",
            "--strict-mcp-config", "--no-session-persistence",
            "--output-format", "stream-json" if stream or media else "json",
        ]  # fmt: skip
        if media:  # content blocks go in as stream-json, which answers as stream-json
            cmd += ["--input-format", "stream-json"]
        if stream or media:
            cmd += ["--verbose"]
        if stream:
            cmd += ["--include-partial-messages"]
        # always, even empty: left out, Claude Code adds its own agent prompt (about 3,000 tokens a call)
        cmd += ["--system-prompt", system]
        schema = _schema(response_format)
        if schema:
            cmd += ["--json-schema", schema]
        gate = _gates.setdefault(
            (str(home or ""), id(asyncio.get_running_loop())), asyncio.Semaphore(max(c.parallel, 1))
        )
        await gate.acquire()
        cwd = tempfile.mkdtemp(prefix="operonx-claude-")
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, cwd=cwd, env=_env(home), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                start_new_session=True, limit=16 * 1024 * 1024,
            )  # fmt: skip
        except OSError as exc:
            self._done(gate, cwd)
            raise ClaudeCodeError(f"claude -p did not start: {exc}") from None
        return proc, gate, cwd, source, prompt

    @staticmethod
    def _done(gate: asyncio.Semaphore, cwd: str) -> None:
        gate.release()
        shutil.rmtree(cwd, ignore_errors=True)

    @staticmethod
    def _stop(proc: Any) -> None:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()

    @classmethod
    def _let_go(cls, proc: Any, gate: asyncio.Semaphore, cwd: str) -> None:
        """The answer is in: the process is left to end by itself, in the background. ``claude -p`` takes about a
        second to exit after its ``result`` (measured 0.8–1.0 s on 2.1.x), which a caller should not wait for. Its
        place under ``parallel`` is given back only once it has ended."""

        async def reap() -> None:
            try:
                await asyncio.wait_for(proc.communicate(), 10)
            except Exception:  # noqa: BLE001 — it did not end by itself in time: it is stopped below
                pass
            finally:  # also when the loop is shutting down (cancelled): stopped and waited for, so nothing is left
                cls._stop(proc)
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await asyncio.wait_for(proc.wait(), 2)
                cls._done(gate, cwd)

        task = asyncio.get_running_loop().create_task(reap())
        _reaping.add(task)
        task.add_done_callback(_reaping.discard)

    @classmethod
    async def _ended(cls, proc: Any, gate: asyncio.Semaphore, cwd: str) -> Tuple[bytes, bytes]:
        """A process that ended without a result: the rest of what it wrote (stdout, stderr), then it is let go."""
        try:
            return await asyncio.wait_for(proc.communicate(), 10)
        except asyncio.TimeoutError:
            return b"", b""
        finally:
            cls._stop(proc)
            cls._done(gate, cwd)

    @staticmethod
    async def _result_line(proc: Any, timeout: float, each: Any = None) -> Dict[str, Any]:
        """Read the process's output until its ``result`` event (``json``: the one object; ``stream-json``: the last
        line) and stop there; {} when it ended without one. ``each`` sees every other event."""
        while True:
            line = await asyncio.wait_for(proc.stdout.readline(), timeout)
            if not line:
                return {}
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "result":
                return event
            if each is not None:
                each(event)

    def _failed(self, got: Dict[str, Any], err: bytes) -> ClaudeCodeError:
        why = str(got.get("result") or err.decode(errors="replace") or "no answer").strip()[:300]
        if re.search(r"not logged in|/login|authenticat|invalid api key|oauth", why, re.I):
            _known.clear()  # a sign-in went away under us: ask again next time
            return ClaudeCodeSignedOut(f"Claude Code is not signed in: {why}")
        return ClaudeCodeError(f"claude -p: {why}")

    async def generate(  # noqa: D102 — BaseLLM's
        self, messages, temperature=0.0, top_p=0.1, n=None, stop=None, max_tokens=None,
        frequency_penalty=None, presence_penalty=None, response_format=None, tools=None, **kwargs,
    ):  # fmt: skip
        from openai.types.chat import ChatCompletion, ChatCompletionMessage
        from openai.types.chat.chat_completion import Choice

        self._refuse(n, tools, kwargs)
        proc, gate, cwd, source, prompt = await self._start(messages, response_format, stream=False)
        timeout = self.config.timeout or 900.0
        got: Dict[str, Any] = {}
        try:
            proc.stdin.write(prompt.encode())
            await proc.stdin.drain()
            proc.stdin.close()
            got = await asyncio.wait_for(self._result_line(proc, timeout), timeout)
        except asyncio.TimeoutError:
            self._stop(proc)
            self._let_go(proc, gate, cwd)
            raise ClaudeCodeError(f"claude -p did not answer in {int(timeout)} s") from None
        except BaseException:  # the caller went away: nothing more to read
            self._stop(proc)
            self._let_go(proc, gate, cwd)
            raise
        if not got:  # ended with no result: what it said is the reason
            out, err = await self._ended(proc, gate, cwd)
            raise self._failed(_result(out), err or out)
        self._let_go(proc, gate, cwd)
        if got.get("is_error"):
            raise self._failed(got, b"")
        text = got.get("result") or ""
        if got.get("structured_output") is not None:
            text = json.dumps(got["structured_output"], ensure_ascii=False)
        return ChatCompletion(
            id=f"claude-code-{uuid.uuid4().hex[:12]}",
            object="chat.completion",
            created=int(time.time()),
            model=self.config.model,
            choices=[
                Choice(
                    index=0,
                    finish_reason="stop",
                    message=ChatCompletionMessage(role="assistant", content=text),
                )
            ],
            usage=_usage(got),
            system_fingerprint=f"claude-code:{source}",
        )

    async def stream(  # noqa: D102 — BaseLLM's
        self, messages, temperature=0.0, top_p=0.1, n=None, stop=None, max_tokens=None,
        frequency_penalty=None, presence_penalty=None, response_format=None, tools=None, **kwargs,
    ) -> AsyncGenerator[Any, None]:  # fmt: skip
        from openai.types.chat import ChatCompletionChunk
        from openai.types.chat.chat_completion_chunk import Choice, ChoiceDelta

        self._refuse(n, tools, kwargs)
        proc, gate, cwd, source, prompt = await self._start(messages, response_format, stream=True)
        chunk_id = f"claude-code-{uuid.uuid4().hex[:12]}"

        def chunk(delta: Any, finish: Any = None, usage: Any = None) -> Any:
            return ChatCompletionChunk(
                id=chunk_id,
                object="chat.completion.chunk",
                created=int(time.time()),
                model=self.config.model,
                choices=[]
                if delta is None
                else [Choice(index=0, delta=delta, finish_reason=finish)],
                usage=usage,
                system_fingerprint=f"claude-code:{source}",
            )

        timeout = self.config.timeout or 900.0
        result: Dict[str, Any] = {}
        sent = False
        handed = False
        try:
            proc.stdin.write(prompt.encode())
            await proc.stdin.drain()
            proc.stdin.close()
            while True:  # every text delta as it comes; stop at the result, not when the process ends (_let_go)
                line = await asyncio.wait_for(proc.stdout.readline(), timeout)
                if not line:
                    break
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "stream_event":
                    delta = (event.get("event") or {}).get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        sent = True
                        yield chunk(ChoiceDelta(role="assistant", content=delta["text"]))
                elif event.get("type") == "result":
                    result = event
                    break
            if not result:  # ended with no result: what it said is the reason
                handed = True
                _, err = await self._ended(proc, gate, cwd)
                raise self._failed(result, err)
        except asyncio.TimeoutError:
            raise ClaudeCodeError(f"claude -p went silent for {int(timeout)} s") from None
        finally:
            if not handed:
                if not result:
                    self._stop(proc)  # cut short (a timeout, the caller went away): nothing more to read
                handed = True
                self._let_go(proc, gate, cwd)
        if result.get("is_error"):
            raise self._failed(result, b"")
        if not sent and result.get("result"):  # an answer that came whole
            yield chunk(ChoiceDelta(role="assistant", content=result["result"]))
        yield chunk(ChoiceDelta(), finish="stop")
        yield chunk(None, usage=_usage(result))
