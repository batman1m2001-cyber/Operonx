"""``operonx check``: one command that says whether the project works.

    operonx check [DIR]          lint, the tests, every graph built, every route reached
    operonx check --call         also call each POST/PUT/PATCH route once, models faked
    operonx check --no-tests     skip pytest (the rest takes a few seconds)
    operonx check --hook         a coding tool's after-edit hook: the fast checks, quiet when fine

One line per check, then a verdict; it exits 1 when a check fails. It runs
in this process and binds no port, so run it in the project's environment
(``uv run operonx check``).

* **gen**: when the project has a ``gen.yaml``, ``operonx gen --check``: the spec is
  sound and the generated files are what it makes, none edited by hand.
* **lint**: ``operonx lint`` (its baseline held), errors only.
* **tests**: ``pytest -q -x`` when ``tests/`` holds a test.
* **build**: every graph the application names, built with the network
  blocked (``operonx lint --build``): an import error, a resource key that
  ``resources.yaml`` lacks, a provider whose extra is not installed.
* **routes**: every route of every listener is resolved through the
  listener's own router, so a request that another app answers (a full path
  under an ``asgi(path)`` prefix, a route listed after the ``/`` mount) fails
  with the name of what answers it. Every ``llm:`` resource is swapped for
  ``api_type: fake`` first, so a call costs nothing and needs no key.
  ``GET`` routes are called. Others are only resolved, because calling them
  writes what they write; ``--call`` calls them once with placeholder
  values.

A project whose ``operonx.toml`` names no ``app`` (a command-line program: ``[project]``
and its ``name``, nothing more) has no route to reach. Its graphs are what its code
defines (:mod:`operonx.app.program`): its entry file is imported under its own name, so
its ``__main__`` block never runs, and so is every module under ``src/``; every
module-level ``@graph`` and job graph is built as an application's is. A wiring error is
one line each, ``path:line: graph <name>: what is wrong and the fix``, so run it after
every wiring change rather than finding them when the batch runs.

When ``.operonx/guide/`` is stale (an operonx package was added, removed or
upgraded), one more line says so and names ``operonx guide``; check itself
never writes it.

``--hook`` is the command of Claude Code's ``PostToolUse`` hook that ``operonx init`` and
``operonx gen`` put in ``.claude/settings.json``. It reads the hook's JSON on stdin and,
when the edited file is the project's code or declarations, runs gen, lint and the build
only (no tests, no route, no network), within ``--timeout`` seconds. Fine: no output,
exit 0. Wrong: at most :data:`HOOK_LINES` lines on stderr, the edited file's problems
first, and exit 2, which hands them to the model. Its own failure, or the time running
out, is silent (``OPERONX_HOOK_DEBUG=1`` prints the traceback).
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

__all__ = ["Line", "main", "run_check"]

#: methods a route may be called with by default: they change nothing
SAFE = ("GET",)
#: methods ``--call`` calls; DELETE never
CALLED = ("POST", "PUT", "PATCH")
#: shown in full up to this many route lines; past it only the ones not ok
ROUTE_LINES = 10
PREFIX_HINT = (
    "asgi(path) mounts a prefix: it answers /x/, not /x. Make the route a ServiceOp with "
    "http(...) (operonx know open an http endpoint)"
)
ROOT_HINT = "a mount at / answers every path: list it last in the root @operon"


def _hint(leaf: Any) -> str:
    from starlette.routing import Mount

    return ROOT_HINT if isinstance(leaf, Mount) and leaf.path == "" else PREFIX_HINT


@dataclass
class Line:
    """One printed check: ``ok``, ``FAIL`` or ``--`` (skipped), and the lines under it
    (``more``: a build's wiring errors, one each)."""

    state: str
    what: str
    detail: str = ""
    more: Tuple[str, ...] = ()

    def __str__(self) -> str:
        head = f"  {self.state:5} {self.what:22} {self.detail}".rstrip()
        return "\n".join([head, *(f"        {x}" for x in self.more)])


def _reason(text: str, limit: int) -> str:
    """The first line of an error; when that line only announces what follows (it ends
    with a colon), the lines under it too: an error without its reason cannot be fixed."""
    lines = [" ".join(x.split()) for x in str(text).splitlines() if x.strip()]
    if not lines:
        return ""
    line = lines[0]
    if line.endswith(":") and len(lines) > 1:
        line = f"{line} {'; '.join(lines[1:6])}"
        limit = max(limit, 400)
    return line if len(line) <= limit else line[: limit - 3] + "..."


def _first(text: str) -> str:
    return _reason(text, 160)


def _error(exc: BaseException) -> str:
    return _first(f"{type(exc).__name__}: {exc}")


# -- lint -------------------------------------------------------------------


def _lint_errors(root: Path) -> Tuple[List[str], int]:
    """Every lint error past the baseline, ``path:line: [rule] message``, and the warnings'
    count."""
    from operonx.cli.lint import _baseline, _hold, _manifest
    from operonx.lint.rules import lint_path

    problems = _manifest(root)
    if problems:
        return problems, 0
    findings, _ = _hold(lint_path(root), _baseline(root))
    errors = [f for f in findings if f.severity == "error"]
    out = []
    for f in errors:
        try:
            where = f.file.resolve().relative_to(root).as_posix()
        except ValueError:
            where = str(f.file)
        out.append(f"{where}:{f.line}: [{f.rule}] {f.message}")
    return out, len(findings) - len(errors)


def _lint(root: Path) -> Line:
    errors, warnings = _lint_errors(root)
    if not errors:
        return Line("ok", "lint", "clean" + (f" ({warnings} warning(s))" if warnings else ""))
    more = f"; `operonx lint` for all {len(errors)}" if len(errors) > 1 else ""
    return Line("FAIL", "lint", errors[0] + more)


# -- tests ------------------------------------------------------------------

_SUMMARY = re.compile(r"\d+ (passed|failed|error|errors|skipped)\b")


def _tests(root: Path) -> Line:
    tests = root / "tests"
    if not tests.is_dir() or not any(tests.rglob("test_*.py")):
        return Line("--", "tests", "no tests/test_*.py")
    try:
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", str(tests)],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=900,
        )
    except subprocess.TimeoutExpired:
        return Line("FAIL", "tests", "pytest ran over 15 minutes")
    lines = done.stdout.splitlines()
    summary = next((x.strip(" =") for x in reversed(lines) if _SUMMARY.search(x)), "")
    if done.returncode == 0:
        return Line("ok", "tests", summary)
    if "No module named pytest" in done.stderr:
        return Line("--", "tests", "pytest is not installed in this environment")
    failed = next((x for x in lines if x.startswith(("FAILED ", "ERROR "))), "")
    return Line("FAIL", "tests", _first(failed or summary or done.stderr or "pytest failed"))


# -- build ------------------------------------------------------------------


def _build(root: Path, program: bool = False) -> Tuple[Line, bool]:
    """The build line, and whether the application loaded at all. A graph's errors
    that have a place are listed under it, one each (``BuildReport.issues``)."""
    from operonx.core.loggings import LOGGER
    from operonx.lint.build import check_build

    level = LOGGER.level
    LOGGER.setLevel(logging.CRITICAL)  # a failed build's log says what its line says
    try:
        reports = check_build(root)
    finally:
        LOGGER.setLevel(level)
    what = "the program" if program else "the application"
    if len(reports) == 1 and reports[0].graph == "application" and not reports[0].ok:
        r = reports[0]
        return Line("FAIL", "build", f"{what}: {_first(r.error or '')}", tuple(r.issues)), False
    bad = [r for r in reports if not r.clean]
    if not bad:
        if program and not reports:
            return Line("ok", "build", "the program defines no graph"), True
        return Line("ok", "build", f"{len(reports)} graph(s) build offline"), True
    issues = tuple(x for r in bad if not r.network for x in r.issues)
    if issues:
        built = len(reports) - len(bad)
        return (
            Line("FAIL", "build", f"{built} of {len(reports)} graph(s) build; fix:", issues),
            True,
        )
    r = bad[0]
    why = f"reached the network: {r.network[0]}" if r.network else _first(r.error or "")
    more = f" (+{len(bad) - 1} more)" if len(bad) > 1 else ""
    return Line("FAIL", "build", f"graph {r.graph}: {why}{more}"), True


# -- routes -----------------------------------------------------------------


@dataclass
class _Target:
    method: str
    path: str
    leaf: Any  # the Route, or the Mount of an app with no routes (static files)
    label: str


#: (method, path) -> the service an http door or webhook route belongs to
_SERVICES: Dict[Tuple[str, str], str] = {}


def _label(leaf: Any) -> str:
    from starlette.routing import Mount

    if isinstance(leaf, Mount):
        return f"{type(leaf.app).__name__} at {leaf.path or '/'}"
    for method in sorted(getattr(leaf, "methods", None) or ()):
        if (method, leaf.path) in _SERVICES:
            return f"service {_SERVICES[method, leaf.path]}"
    endpoint = getattr(leaf, "endpoint", None)
    name = getattr(endpoint, "__qualname__", None) or getattr(endpoint, "__name__", None)
    if name and "<locals>" not in name:
        return name
    return f"route {leaf.path}"


def _targets(routes: Sequence[Any], prefix: str = "") -> Iterator[_Target]:
    from starlette.routing import Mount, Route

    for r in routes:
        if isinstance(r, Mount):
            inner = getattr(r.app, "routes", None)
            if inner is not None:
                yield from _targets(inner, prefix + r.path)
            else:
                yield _Target("GET", (prefix + r.path) + "/", r, _label(r))
        elif isinstance(r, Route):
            if r.path == "/healthz" and not prefix:
                continue  # operonx's own
            methods = sorted(r.methods or {"GET"})
            method = "GET" if "GET" in methods else next(iter(methods), "GET")
            yield _Target(method, prefix + r.path, r, _label(r))


def _resolve(routes: Sequence[Any], scope: Dict[str, Any]) -> Tuple[Any, str]:
    """What the router does with *scope*: the leaf that answers it and how
    (``full``), the route whose path matched but not its method (``partial``,
    a 405), or nothing (a 404)."""
    from starlette.routing import Match, Mount

    partial = None
    for r in routes:
        match, child = r.matches(scope)
        if match == Match.FULL:
            inner = getattr(r.app, "routes", None) if isinstance(r, Mount) else None
            if inner is not None:
                return _resolve(inner, {**scope, **child})
            return r, "full"
        if match == Match.PARTIAL and partial is None:
            partial = r
    return (partial, "partial") if partial is not None else (None, "none")


_PARAM = re.compile(r"\{(\w+)(?::(\w+))?\}")


def _concrete(path: str) -> str:
    return _PARAM.sub(lambda m: "1" if m[2] in ("int", "float") else "check", path) or "/"


def _fake_models() -> None:
    """Every ``llm:`` resource answers from a script, in this process only."""
    from operonx.core.registry.resource_hub import ResourceHub
    from operonx.providers.llms.config import FakeConfig

    hub = ResourceHub._instance
    if hub is None:
        return
    for key in hub.keys():
        if key.startswith("llm:"):
            fake = FakeConfig.model_validate({"api_type": "fake", "script": [{"echo": "check: "}]})
            hub.register(fake, key, persist=False)


def _body_for(client: Any, t: _Target, path: str) -> Tuple[Any, Dict[str, Any]]:
    """Call *t* with ``{}``; while the door names a missing parameter, add
    it as ``"check"`` and call again."""
    body: Dict[str, Any] = {}
    for _ in range(12):
        resp = client.request(t.method, path, json=body)
        if resp.status_code != 400:
            return resp, body
        try:
            msg = resp.json()
        except ValueError:
            return resp, body
        field = msg.get("field") if isinstance(msg, dict) else None
        if not field or "missing" not in str(msg.get("error", "")) or field in body:
            return resp, body
        body[field] = "check"
    return resp, body


def _probe(client: Any, routes: Sequence[Any], t: _Target, call: bool) -> Line:
    from starlette.routing import Mount

    shown = f"{t.method:4} {t.path}"
    path = _concrete(t.path)
    scope = {"type": "http", "path": path, "root_path": "", "method": t.method, "headers": []}
    leaf, how = _resolve(routes, scope)
    if leaf is not t.leaf:
        if how == "none":
            return Line("FAIL", shown, f"404: nothing answers it. {PREFIX_HINT}")
        status = "405" if how == "partial" else "answered"
        return Line("FAIL", shown, f"{status} by {_label(leaf)}, not {t.label}. {_hint(leaf)}")
    # an app with no routes of its own (raw asgi) is reached under its
    # prefix (/x/...); nobody calls the bare prefix, so it is not checked
    bare = "" if isinstance(t.leaf, Mount) else _slash_twin(routes, t, path)
    if bare:
        return Line("FAIL", shown, bare)
    has_params = path != t.path
    if t.method not in SAFE and not (call and t.method in CALLED):
        why = "never called" if t.method not in CALLED else "--call calls it"
        return Line("ok", shown, f"reaches {t.label} ({why})")
    try:
        if t.method in SAFE:
            resp, sent = client.request(t.method, path), None
        else:
            resp, sent = _body_for(client, t, path)
    except Exception as exc:  # the app raised: what a 500 hides
        return Line("FAIL", shown, f"500: {_error(exc)}")
    code = resp.status_code
    sent_note = f" with {sent}" if sent else ""
    if code == 404 and isinstance(t.leaf, Mount):
        return Line("ok", shown, "404: no index page here")
    if code >= 500 or code == 405 or (code == 404 and not has_params):
        return Line("FAIL", shown, f"{code}{sent_note}: {_first(resp.text)}")
    errors = _run_errors(resp)
    if errors:
        return Line("FAIL", shown, f"{code}{sent_note}, but the run failed: {errors}")
    return Line("ok", shown, f"{code}{sent_note}")


def _slash_twin(routes: Sequence[Any], t: _Target, path: str) -> str:
    """A route reached only with a trailing slash (``Route("/")`` under
    ``asgi("/tickets")``) while something else answers the path without it:
    the client calling ``/tickets`` never reaches it."""
    if path == "/" or not path.endswith("/"):
        return ""
    bare = path.rstrip("/")
    scope = {"type": "http", "path": bare, "root_path": "", "method": t.method, "headers": []}
    leaf, how = _resolve(routes, scope)
    if leaf is None or leaf is t.leaf:
        return ""
    status = "405" if how == "partial" else "answered"
    return f"only {path} reaches {t.label}; {bare} is {status} by {_label(leaf)}. {PREFIX_HINT}"


def _run_errors(resp: Any) -> str:
    if "json" not in resp.headers.get("content-type", ""):
        return ""
    try:
        data = resp.json()
    except ValueError:
        return ""
    errs = data.get("$errors") if isinstance(data, dict) else None
    if not errs:
        return ""
    first = errs[0] if isinstance(errs, list) else errs
    if isinstance(first, dict):
        first = first.get("error") or first.get("message") or first
    return _first(str(first))


def _routes(root: Path, call: bool) -> List[Line]:
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # starlette's notice about httpx: not the project's
        from starlette.testclient import TestClient

    from operonx.app import Application
    from operonx.lint.build import _env_contract

    lines: List[Line] = []
    with _env_contract(root):
        app = Application.find(root)
        app.bootstrap()
        _fake_models()  # a GET may reach a model too
        served = [s for s in app.services if s.kind != "schedule" and (s.kind != "asgi" or s.app)]
        _SERVICES.clear()
        _SERVICES.update({(s.method or "POST", s.path): s.name for s in served if s.kind != "asgi"})
        for port in sorted({s.port for s in served}, key=str):
            names = [s.name for s in served if s.port == port]
            try:
                asgi = app.asgi(port=port, only=names)
            except Exception as exc:
                lines.append(Line("FAIL", f"listener :{port}", _error(exc)))
                continue
            try:
                with TestClient(asgi, raise_server_exceptions=True) as client:
                    for t in _targets(asgi.routes):
                        lines.append(_probe(client, asgi.routes, t, call))
            except Exception as exc:  # its startup failed
                lines.append(Line("FAIL", f"listener :{port}", f"startup: {_error(exc)}"))
    return lines


# -- the command ------------------------------------------------------------


def run_check(root: Path, *, tests: bool = True, call: bool = False) -> Tuple[List[Line], int]:
    """Every check's line, and the exit code (1 when one failed)."""
    root = Path(root).resolve()
    lines = [_gen(root)] if (root / "gen.yaml").is_file() else []
    lines.append(_lint(root))
    lines.append(_tests(root) if tests else Line("--", "tests", "--no-tests"))
    if not _has_app(root):
        lines.append(_build(root, program=True)[0])
        lines.append(Line("--", "routes", "no service: a command-line program"))
        return lines, 1 if any(x.state == "FAIL" for x in lines) else 0
    build, loaded = _build(root)
    lines.append(build)
    if loaded:
        cwd = os.getcwd()
        os.chdir(root)  # resources.yaml and .env are read from here
        try:
            lines.extend(_routes(root, call))
        except Exception as exc:
            lines.append(Line("FAIL", "routes", _error(exc)))
        finally:
            os.chdir(cwd)
    failed = sum(1 for x in lines if x.state == "FAIL")
    return lines, 1 if failed else 0


def _gen(root: Path) -> Line:
    """``operonx gen --check``: the spec and the files it makes agree."""
    from operonx.cli.gen import check_lines

    found = check_lines(root)
    if not found:
        return Line("ok", "gen", "gen.yaml and the generated files agree")
    return Line("FAIL", "gen", found[0], tuple(found[1:6]))


def _has_app(root: Path) -> bool:
    """Does the project's ``operonx.toml`` name an application (``[project] app``)? One it
    cannot read does, so the build line says what is wrong with it."""
    from operonx.app.manifest import Manifest

    try:
        return Manifest.from_file(root / "operonx.toml").app_entry is not None
    except Exception:  # noqa: BLE001 — the lint line names the problem
        return True


def _print(name: str, lines: List[Line]) -> None:
    print(f"operonx check: {name}")
    routes = [x for x in lines if x.what.split()[0] in ("GET", "POST", "PUT", "PATCH", "DELETE")]
    hidden = 0
    for x in lines:
        if x in routes and len(routes) > ROUTE_LINES and x.state == "ok":
            hidden += 1
            continue
        print(x)
    if hidden:
        print(f"  ok    {hidden} more route(s)")
    failed = sum(1 for x in lines if x.state == "FAIL")
    checked = sum(1 for x in lines if x.state != "--")
    print(f"FAIL: {failed} of {checked} checks" if failed else f"ok: {checked} checks passed")


def guide_note(root: Path) -> str:
    """One line when *root*'s guide copy is stale, else ``""``; reads only."""
    from operonx import __version__, guide

    if not (Path(root) / guide.COPY_DIR).is_dir():
        return ""
    try:
        stale = guide.changes(root)
    except Exception:  # a broken install: the checks still report
        return ""
    if not stale:
        return ""
    return (
        f"note: .operonx/guide/ is stale ({', '.join(stale)}); "
        f"operonx {__version__} is installed: run `operonx guide`"
    )


# -- the hook ---------------------------------------------------------------

#: the most lines ``--hook`` writes: the count, the problems, then "… N more"
HOOK_LINES = 12
#: a file larger than this is not read whole (``--read-hook``)
READ_CHARS = 12000
#: the same problems this many times in a row: said once more with advice, then one line only
HOOK_REPEATS = 3
#: lint rules about the project's layout, not about the code just edited
HOOK_QUIET = ("C12", "C16")
#: what ``--hook`` reacts to besides a ``.py``: the project's declarations, at its root
HOOK_DECLARED = ("resources.yaml", "operonx.toml", "gen.yaml")
#: folders whose files are never the project's own (and any folder named with a dot)
HOOK_SKIPPED = frozenset(
    ("venv", "__pycache__", "node_modules", "site-packages", "out", "scratch", "tmp", "temp")
)


def _project_of(start: Path) -> Optional[Path]:
    return next((p for p in (start, *start.parents) if (p / "operonx.toml").is_file()), None)


def _hook_event() -> Dict[str, Any]:
    """The hook's JSON from stdin; ``{}`` when there is none."""
    import json

    stream = sys.stdin
    if stream is None or stream.isatty():
        return {}
    text = stream.read()
    try:
        event = json.loads(text) if text.strip() else {}
    except ValueError:
        return {}
    return event if isinstance(event, dict) else {}


def _hook_target(event: Dict[str, Any]) -> Tuple[Optional[Path], str]:
    """The project to check and the edited file in it (posix, relative to it); no project
    when the file is not the project's own code or declarations. No file named: the
    project at the hook's ``cwd``, as a whole."""
    cwd = Path(event.get("cwd") or os.getcwd())
    given = event.get("tool_input")
    given = given if isinstance(given, dict) else {}
    raw = given.get("file_path") or given.get("notebook_path")
    if not raw or not isinstance(raw, str):
        return _project_of(cwd.resolve()), ""
    path = Path(raw) if Path(raw).is_absolute() else cwd / raw
    path = path.resolve()
    root = _project_of(path.parent)
    if root is None:
        return None, ""
    rel = path.relative_to(root)
    if any(p in HOOK_SKIPPED or p.startswith(".") for p in rel.parts[:-1]):
        return None, ""
    if path.suffix != ".py" and rel.as_posix() not in HOOK_DECLARED:
        return None, ""
    return root, rel.as_posix()


def _fast_problems(root: Path, edited: str = "") -> List[str]:
    """What gen, lint and the build find, one line each: the checks that need no test, no
    route and no network."""
    from operonx.cli.gen import check_lines

    out = check_lines(root) if (root / "gen.yaml").is_file() else []
    # the layout rules (which folders and files the project holds) are `operonx lint`'s to
    # say, once: after every edit they are noise the edit did not cause
    out += [
        x
        for x in _lint_errors(root)[0]
        if not any(f"[{c}]" in x for c in HOOK_QUIET)
        and (not edited or x.startswith(edited + ":"))
    ]
    build, _ = _build(root, program=not _has_app(root))
    if build.state == "FAIL":
        out += list(build.more) or [build.detail]
    return out


def _hook_report(problems: List[str], edited: str) -> str:
    def one(text: str) -> str:
        return _reason(text, 600)

    mine = [p for p in problems if edited and p.startswith(edited + ":")]
    ordered = [one(p) for p in mine + [p for p in problems if p not in mine]]
    if len(ordered) > HOOK_LINES - 1:
        keep = HOOK_LINES - 2
        ordered = ordered[:keep] + [f"… {len(ordered) - keep} more"]
    where = f" after editing {edited}" if edited else ""
    return "\n".join([f"operonx check{where}: {len(problems)} problem(s)", *ordered]) + "\n"


def _hook_repeats(root: Path, problems: List[str]) -> int:
    """How many times in a row the hook has now found these same problems (line numbers
    aside); the count is kept in ``.operonx/hook.json`` and forgotten when the check passes."""
    import hashlib
    import json
    import re

    state = root / ".operonx" / "hook.json"
    if not problems:
        state.unlink(missing_ok=True)
        return 0
    text = "\n".join(sorted(re.sub(r":\d+", "", p) for p in problems))
    key = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    try:
        last = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        last = {}
    count = last.get("count", 0) + 1 if last.get("key") == key else 1
    try:
        state.parent.mkdir(exist_ok=True)
        state.write_text(json.dumps({"key": key, "count": count}), encoding="utf-8")
    except OSError:
        pass
    return count


def hook(timeout: float = 20.0) -> int:
    """``operonx check --hook``: 0 and silent when fine, 2 and the problems on stderr when
    not. Never raises: a broken hook must not stop the agent."""
    try:
        return _hook(timeout)
    except BaseException:  # noqa: BLE001 — silent unless asked
        if os.environ.get("OPERONX_HOOK_DEBUG") == "1":
            import traceback

            traceback.print_exc()
            return 1
        return 0


def _hook(timeout: float) -> int:
    import io
    import threading

    root, edited = _hook_target(_hook_event())
    if root is None:
        return 0
    # out of time: leave at once, saying nothing (the project's import may hang)
    watchdog = threading.Timer(timeout, os._exit, (0,))
    watchdog.daemon = True
    watchdog.start()
    # the project's modules may print while imported: only the report is written
    sys.stdout.flush()
    sys.stderr.flush()
    saved = os.dup(1), os.dup(2)
    null = os.open(os.devnull, os.O_WRONLY)
    streams = sys.stdout, sys.stderr
    try:
        os.dup2(null, 1)
        os.dup2(null, 2)
        sys.stdout = sys.stderr = io.StringIO()
        problems = _fast_problems(root, edited)
    finally:
        watchdog.cancel()
        sys.stdout, sys.stderr = streams
        os.dup2(saved[0], 1)
        os.dup2(saved[1], 2)
        for fd in (*saved, null):
            os.close(fd)
    repeats = _hook_repeats(root, problems)
    if not problems:
        return 0
    report = _hook_report(problems, edited)
    if repeats == HOOK_REPEATS:
        # the same finding again and again is an agent guessing: say so once, plainly
        report += (
            f"The same problem {repeats} times in a row: stop re-editing. Read its reason above, "
            "or look the block up once (`operonx know <Name>`), then fix it in one edit.\n"
        )
    elif repeats > HOOK_REPEATS:
        report = f"operonx check: the same {len(problems)} problem(s) as before (x{repeats})\n"
    if hasattr(sys.stderr, "buffer"):  # utf-8 whatever the console's code page
        sys.stderr.flush()
        sys.stderr.buffer.write(report.encode("utf-8"))
    else:
        sys.stderr.write(report)
    sys.stderr.flush()
    return 2


def read_hook() -> int:
    """``operonx check --read-hook``: the command of a ``PreToolUse`` hook on ``Read``. A
    whole file of more than :data:`READ_CHARS` characters, asked for without ``offset`` or
    ``limit``, is refused (exit 2) with its size and how to find the part wanted: what is
    read stays in the context and is paid again by every later step. Never raises."""
    try:
        given = _hook_event().get("tool_input")
        given = given if isinstance(given, dict) else {}
        raw = given.get("file_path")
        if not isinstance(raw, str) or given.get("offset") or given.get("limit"):
            return 0
        path = Path(raw)
        if not path.is_file() or path.stat().st_size <= READ_CHARS:
            return 0
        with path.open("rb") as fh:
            lines = sum(chunk.count(b"\n") for chunk in iter(lambda: fh.read(1 << 16), b""))
        how = (
            "`operonx map` lists every graph, op and function with its line range"
            if path.suffix == ".py"
            else "Grep its headings or the words you need (with line numbers)"
        )
        sys.stderr.write(
            f"{path.name} is {lines} lines ({path.stat().st_size} characters): do not read it "
            f"whole. {how}; then Read only that range with `offset` and `limit`.\n"
        )
        return 2
    except BaseException:  # noqa: BLE001 — a broken hook must not stop the agent
        return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="operonx check",
        description="Lint, the tests, every graph built, every route reached: one verdict.",
    )
    parser.add_argument("dir", nargs="?", default=None, help="the project (default: here or above)")
    parser.add_argument(
        "--call",
        action="store_true",
        help="also call each POST/PUT/PATCH route once, with placeholder values "
        "(what the route writes is written); models are always faked",
    )
    parser.add_argument("--no-tests", action="store_true", help="skip pytest")
    parser.add_argument(
        "--hook",
        action="store_true",
        help="a PostToolUse hook's command: the hook's JSON on stdin; gen, lint and the build "
        "of the edited project; silent when fine, else the problems on stderr and exit 2",
    )
    parser.add_argument(
        "--read-hook",
        action="store_true",
        help="a PreToolUse hook's command for Read: a large file asked for whole is refused "
        "(exit 2) with how to find the part wanted",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        metavar="SECONDS",
        help="with --hook: say nothing past this (default 20)",
    )
    args = parser.parse_args(argv)
    if args.read_hook:
        return read_hook()
    if args.hook:
        return hook(args.timeout)

    start = Path(args.dir) if args.dir else Path.cwd()
    root = next(
        (p for p in (start, *start.resolve().parents) if (p / "operonx.toml").is_file()), None
    )
    if root is None:
        print(
            f"operonx check: no operonx.toml at or above {start}. A command-line program "
            'declares itself with one holding `[project]` and `name = "..."`; no app '
            "(`@operon`) until it has a service or a job",
            file=sys.stderr,
        )
        return 2
    lines, rc = run_check(root, tests=not args.no_tests, call=args.call)
    _print(root.resolve().name, lines)
    note = guide_note(root)
    if note:
        print(note)
    return rc
