"""What this machine lacks to run a project: `operonx doctor`.

Run with the project's own interpreter. Each check answers one question and says
what to do when the answer is no:

* ``python``: is this the project's interpreter, and does its version satisfy
  ``requires-python``?
* ``manifest``: does ``operonx.toml`` load?
* ``packages``: is every declared dependency installed, at a version it allows?
* ``env``: is every variable ``resources.yaml`` needs (``${NAME}`` without a
  default) set, in the environment or in ``.env``?
* ``reachable``: does every resource with an address (``url``, ``base_url``,
  ``host``/``port``) accept a connection? Skipped with ``offline``.

**Only names are reported, never a value**: the answer may be shown or shared, and
a printed secret is a leaked one.
"""

from __future__ import annotations

import os
import re
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

__all__ = ["DOCTOR_VERSION", "diagnose"]

#: The answer's shape; a change a reader could notice bumps it.
DOCTOR_VERSION = 1

_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::([^}]*))?\}")
_VENVS = (".venv", "venv")
_DEFAULT_PORTS = {
    "http": 80,
    "https": 443,
    "ws": 80,
    "wss": 443,
    "redis": 6379,
    "rediss": 6379,
    "postgres": 5432,
    "postgresql": 5432,
    "mongodb": 27017,
    "clickhouse": 8123,
}


def _dotenv(path: Path) -> Dict[str, str]:
    """``NAME=value`` lines of a ``.env`` (quotes stripped). Values stay in memory."""
    out: Dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        m = _ASSIGNMENT.match(line)
        if m:
            value = m.group(2).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            out[m.group(1)] = value
    return out


def _check(
    name: str, ok: Optional[bool], summary: str, fix: str = "", **extra: Any
) -> Dict[str, Any]:
    """One check's answer. ``ok`` is None when it was skipped."""
    return {"check": name, "ok": ok, "summary": summary, "fix": fix if ok is False else "", **extra}


def _python(root: Path, requires: Optional[str]) -> Dict[str, Any]:
    # sys.prefix, not the executable's path: a venv's python is a symlink on Ubuntu
    exe = Path(sys.executable)
    venv = next((root / v for v in _VENVS if (root / v).is_dir()), None)
    in_project = venv is not None and Path(sys.prefix).resolve() == venv.resolve()
    version = ".".join(map(str, sys.version_info[:3]))
    fits = True
    if requires:
        try:
            from packaging.specifiers import SpecifierSet

            fits = version in SpecifierSet(requires)
        except Exception:  # noqa: BLE001 — no packaging, or a spec it cannot read: not judged
            fits = True
    if not fits:
        return _check(
            "python",
            False,
            f"Python {version} does not satisfy requires-python {requires}",
            "recreate the environment with a Python it allows (uv sync --python X.Y)",
            executable=str(exe),
            version=version,
            in_project=in_project,
        )
    if venv is None:
        return _check(
            "python",
            False,
            f"the project has no .venv; running Python {version} from {exe}",
            "create it: uv sync (or python -m venv .venv and install the project)",
            executable=str(exe),
            version=version,
            in_project=False,
        )
    if not in_project:
        return _check(
            "python",
            False,
            f"this is not the project's interpreter ({exe})",
            f"run it with {venv / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')}",
            executable=str(exe),
            version=version,
            in_project=False,
        )
    return _check(
        "python",
        True,
        f"Python {version}, the project's .venv",
        executable=str(exe),
        version=version,
        in_project=True,
    )


def _requirement(spec: str) -> Tuple[str, str, Optional[str]]:
    """(name, version spec, marker) of a PEP 508 line, without packaging if need be."""
    try:
        from packaging.requirements import Requirement

        r = Requirement(spec)
        return r.name, str(r.specifier), str(r.marker) if r.marker else None
    except Exception:  # noqa: BLE001
        head, _, marker = spec.partition(";")
        m = re.match(r"\s*([A-Za-z0-9_.\-]+)\s*(?:\[[^\]]*\])?\s*(.*)", head)
        return (
            (m.group(1), m.group(2).strip(), marker.strip() or None)
            if m
            else (spec.strip(), "", None)
        )


def _packages(dependencies: List[str]) -> Dict[str, Any]:
    from importlib import metadata

    missing: List[str] = []
    wrong: List[str] = []
    for spec in dependencies:
        name, version_spec, marker = _requirement(spec)
        if marker:
            try:
                from packaging.markers import Marker

                if not Marker(marker).evaluate():
                    continue
            except Exception:  # noqa: BLE001 — a marker not judged: the package is checked anyway
                pass
        try:
            have = metadata.version(name)
        except metadata.PackageNotFoundError:
            missing.append(name)
            continue
        if version_spec:
            try:
                from packaging.specifiers import SpecifierSet

                if have not in SpecifierSet(version_spec, prereleases=True):
                    wrong.append(f"{name} {have} (needs {version_spec})")
            except Exception:  # noqa: BLE001
                pass
    if missing or wrong:
        parts = ([f"missing: {', '.join(missing)}"] if missing else []) + (
            [f"wrong version: {', '.join(wrong)}"] if wrong else []
        )
        return _check(
            "packages",
            False,
            "; ".join(parts),
            "install them: uv sync",
            missing=missing,
            wrong=wrong,
            declared=len(dependencies),
        )
    return _check(
        "packages",
        True,
        f"all {len(dependencies)} declared dependencies installed",
        missing=[],
        wrong=[],
        declared=len(dependencies),
    )


def _resolve(value: str, env: Dict[str, str]) -> Optional[str]:
    """``${NAME:default}`` filled in from *env*; None when a name is unset with no default."""
    unset = False

    def sub(m: "re.Match[str]") -> str:
        nonlocal unset
        if m.group(1) in env:
            return env[m.group(1)]
        if m.group(2) is not None:
            return m.group(2)
        unset = True
        return ""

    out = _ENV_REF.sub(sub, value)
    return None if unset else out


def _address(fields: Dict[str, Any], env: Dict[str, str]) -> Optional[Tuple[str, int]]:
    for key in ("url", "base_url", "endpoint", "uri", "dsn"):
        raw = fields.get(key)
        if isinstance(raw, str) and raw:
            value = _resolve(raw, env)
            if not value:
                return None
            parts = urlsplit(value if "//" in value else f"//{value}")
            if not parts.hostname:
                return None
            try:
                port = parts.port
            except ValueError:
                return None
            return parts.hostname, port or _DEFAULT_PORTS.get(parts.scheme.lower(), 80)
    host = fields.get("host")
    if isinstance(host, str) and host:
        h = _resolve(host, env)
        p = _resolve(str(fields.get("port", "")), env) if fields.get("port") is not None else None
        if h and p and str(p).isdigit():
            return h, int(p)
    return None


def _reachable(details: Dict[str, Any], env: Dict[str, str], timeout: float) -> Dict[str, Any]:
    targets: Dict[str, Tuple[str, int]] = {}
    for name, fields in details.items():
        if isinstance(fields, dict):
            addr = _address(fields, env)
            if addr:
                targets[name] = addr

    def knock(item: Tuple[str, Tuple[str, int]]) -> Tuple[str, str, Optional[str]]:
        name, (host, port) = item
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return name, f"{host}:{port}", None
        except OSError as exc:
            return name, f"{host}:{port}", type(exc).__name__ if not str(exc) else str(exc)

    if not targets:
        return _check("reachable", None, "no resource has an address to try", resources=[])
    with ThreadPoolExecutor(max_workers=min(16, len(targets))) as pool:
        answers = sorted(pool.map(knock, targets.items()))
    resources = [
        {"name": n, "address": a, "ok": e is None, **({"error": e} if e else {})}
        for n, a, e in answers
    ]
    down = [r for r in resources if not r["ok"]]
    if down:
        return _check(
            "reachable",
            False,
            f"{len(down)} of {len(resources)} not reachable: "
            + ", ".join(f"{r['name']} ({r['address']})" for r in down),
            "start them, or connect to the network they are on (VPN)",
            resources=resources,
        )
    return _check(
        "reachable",
        True,
        f"all {len(resources)} resources with an address answer",
        resources=resources,
    )


def diagnose(root: str | Path, offline: bool = False, timeout: float = 2.0) -> Dict[str, Any]:
    """Every check, for the project at *root*. Never raises on the project's state:
    a check that cannot run says so."""
    import operonx

    root = Path(root).resolve()
    checks: List[Dict[str, Any]] = []

    from operonx.ir.extract import extract_dependencies, extract_resources

    deps = extract_dependencies(root)
    checks.append(_python(root, deps.get("requires_python") if deps.get("declared") else None))

    manifest = None
    try:
        from operonx.ir.manifest import Manifest

        manifest = Manifest.load(root)
        checks.append(_check("manifest", True, f"operonx.toml loads ({manifest.name})"))
    except Exception as exc:  # noqa: BLE001 — the manifest's own error is the answer
        checks.append(
            _check(
                "manifest",
                False,
                f"operonx.toml does not load: {exc}",
                "fix operonx.toml (operonx lint says where)",
            )
        )

    if deps.get("declared"):
        checks.append(_packages(list(deps.get("dependencies") or [])))
    else:
        checks.append(
            _check("packages", None, deps.get("error") or "no pyproject.toml: nothing declared")
        )

    env = {**_dotenv(root / ".env"), **os.environ}
    resources: Dict[str, Any] = {}
    if manifest is not None:
        try:
            resources = extract_resources(manifest)
        except Exception as exc:  # noqa: BLE001
            checks.append(
                _check("env", False, f"resources.yaml cannot be read: {exc}", "fix resources.yaml")
            )
    if manifest is not None and resources:
        required = list(resources.get("env", {}).get("required") or [])
        unset = sorted(n for n in required if not env.get(n))
        if unset:
            checks.append(
                _check(
                    "env",
                    False,
                    f"{len(unset)} of {len(required)} required variables unset: "
                    + ", ".join(unset),
                    "set them in .env (see .env.example)",
                    unset=unset,
                )
            )
        else:
            checks.append(
                _check(
                    "env",
                    True,
                    f"all {len(required)} required variables set"
                    if required
                    else "resources.yaml needs no variable",
                    unset=[],
                )
            )
        if offline:
            checks.append(_check("reachable", None, "not tried (offline)", resources=[]))
        else:
            checks.append(_reachable(resources.get("details") or {}, env, timeout))

    failed = [c["check"] for c in checks if c["ok"] is False]
    return {
        "doctor_version": DOCTOR_VERSION,
        "project": str(root),
        "operonx": operonx.__version__,
        "ok": not failed,
        "failed": failed,
        "checks": checks,
    }
