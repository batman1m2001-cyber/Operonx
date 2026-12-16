"""Storage config dựa trên YAML."""

import os
import re
import warnings
from pathlib import Path
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Tuple

import yaml

from operonx.core.loggings import LOGGER

from ..errors import BOOTSTRAP_ENV_PATHS, EnvVarUnsetError, ResourceHubWarning
from .base import ConfigStorage

# A reference's name: everything up to its ``:`` or its ``}``
_ENV_NAME = re.compile(r"[^}:]+")


class EnvRef(NamedTuple):
    """One ``${VAR}`` or ``${VAR:default}`` in a string: ``text[start:end]`` is all of it."""

    start: int
    end: int
    name: str
    default: Optional[str]  # None: no colon, the variable must be set


def env_refs(text: str) -> Iterator[EnvRef]:
    """Every outermost ``${VAR}`` and ``${VAR:default}`` in *text*, in order.

    A default may hold references of its own, ``${MF_STATE:${MF_DATA:data}/state.db}``: a
    ``${`` inside it opens one more level, so the reference ends at its own ``}``, and its
    default is the text between (``${MF_DATA:data}/state.db``), expanded only when it is used.
    A lone ``{`` or ``}`` is text, as before; there is no escape (``${`` always starts a
    reference). A ``${`` never closed is not a reference: it stays as written, and a
    reference inside it is still found.
    """
    i = 0
    while True:
        start = text.find("${", i)
        if start < 0:
            return
        name = _ENV_NAME.match(text, start + 2)
        at = name.end() if name else len(text)
        if name is None or at >= len(text):
            i = start + 1
            continue
        if text[at] == "}":
            yield EnvRef(start, at + 1, name.group(), None)
            i = at + 1
            continue
        depth, k = 1, at + 1  # text[at] is the ':'
        while k < len(text):
            if text.startswith("${", k):
                depth, k = depth + 1, k + 2
            elif text[k] == "}":
                depth -= 1
                if depth == 0:
                    break
                k += 1
            else:
                k += 1
        if depth:  # never closed
            i = start + 1
            continue
        yield EnvRef(start, k + 1, name.group(), text[at + 1 : k])
        i = k + 1


def _expand(text: str, missing: Optional[List[Tuple[str, str]]], path: str) -> str:
    """*text* with its references replaced. A variable's value is used as it is, never
    expanded again (so nothing can loop); a default is expanded when it is used, so a
    reference inside it counts (missing, unset) only when the outer variable is unset."""
    out, last = [], 0
    for ref in env_refs(text):
        out.append(text[last : ref.start])
        value = os.environ.get(ref.name)
        if value is not None:
            out.append(value)
        elif ref.default is not None:
            out.append(_expand(ref.default, missing, path))
        else:
            if missing is not None:
                missing.append((ref.name, path))
            out.append(text[ref.start : ref.end])  # keep literal; caller will raise
        last = ref.end
    out.append(text[last:])
    return "".join(out)


def _interpolate_env_vars(
    value: Any, missing: Optional[List[Tuple[str, str]]] = None, path: str = ""
) -> Any:
    """Recursively interpolate environment variables in config values.

    Supports:
        ${VAR}          - Required env var (collected into *missing* if not set)
        ${VAR:default}  - Optional env var with default value
        ${A:${B:x}/y}   - A default holding references of its own (:func:`env_refs`)

    Args:
        value: The value to interpolate.
        missing: If provided, a list that collects tuples of
            ``(var_name, full_path)`` for required vars that aren't set.
        path: Current config path, used in error messages.
    """
    if isinstance(value, str):
        return _expand(value, missing, path)

    elif isinstance(value, dict):
        return {
            k: _interpolate_env_vars(v, missing, f"{path}.{k}" if path else k)
            for k, v in value.items()
        }

    elif isinstance(value, list):
        return [
            _interpolate_env_vars(item, missing, f"{path}[{i}]") for i, item in enumerate(value)
        ]

    return value


def _raise_missing_env_vars(missing: List[Tuple[str, str]], source: str) -> None:
    """Raise a consolidated error listing every unresolved ${VAR} reference.

    Raises ``EnvVarUnsetError`` (a ``RuntimeError`` subclass, so existing
    ``except RuntimeError`` callers continue to work). The message also
    includes any ``.env`` paths that ``operonx.bootstrap()`` searched, so
    the user knows where to add the missing variable.
    """
    # Dedupe vars, keep insertion order of first occurrence for grouping
    var_refs: Dict[str, List[str]] = {}
    for var, path in missing:
        var_refs.setdefault(var, []).append(path)

    lines = ["Missing environment variables referenced in " + source, ""]
    lines.append("  Missing:")
    for var in var_refs:
        lines.append(f"    - {var}")
    lines.append("")
    lines.append("  Referenced by:")
    for var, paths in var_refs.items():
        for p in paths:
            lines.append(f"    {p:40s} = ${{{var}}}")
    lines.append("")
    if BOOTSTRAP_ENV_PATHS:
        lines.append("  .env paths searched by operonx.bootstrap():")
        for p in BOOTSTRAP_ENV_PATHS:
            lines.append(f"    - {p}")
        lines.append("")
    lines.append("  Tips:")
    lines.append("    - Add them to .env (auto-loaded from CWD)")
    lines.append("    - Or set them in your shell environment")
    lines.append("    - For optional vars, use ${VAR:default} syntax")
    raise EnvVarUnsetError("\n".join(lines))


def _scan_unset_env_vars(data: Dict[str, Any]) -> List[Tuple[str, str]]:
    """Walk the loaded config and collect ``(var, key_path)`` for every
    ``${VAR}`` reference whose env var is currently unset.

    Used at construction time to emit warning W2 — does not raise. A reference
    with a default never warns; one inside a default warns only when that
    default is used (its outer variable unset), as interpolation reads it.
    """
    findings: List[Tuple[str, str]] = []

    def visit(value: Any, path: str) -> None:
        if isinstance(value, str):
            _expand(value, findings, path)
        elif isinstance(value, dict):
            for k, v in value.items():
                visit(v, f"{path}.{k}" if path else k)
        elif isinstance(value, list):
            for i, item in enumerate(value):
                visit(item, f"{path}[{i}]")

    visit(data, "")
    return findings


def flatten_resources(raw: Dict[str, Any]) -> Dict[str, Any]:
    """A resources file's top level as ``{"category:name": config}``.

    Both forms a file may use resolve to the same key::

        llm:                    llm:gpt-4o:
          gpt-4o: {...}           api_type: openai

    A top-level key without a colon whose values are all mappings is a
    category; one with any scalar value is a legacy flat config, kept
    under its own key."""
    flat: Dict[str, Any] = {}
    for key, value in (raw or {}).items():
        if isinstance(value, dict) and ":" not in key:
            if value and all(isinstance(v, dict) for v in value.values()):
                for name, config in value.items():
                    flat[f"{key}:{name}"] = config
            else:
                flat[key] = value
        else:
            flat[key] = value
    return flat


class YamlConfigStorage(ConfigStorage):
    """Storage file YAML cho config resource.

    Tất cả config được lưu trong một file YAML duy nhất.
    Hỗ trợ interpolation biến môi trường với syntax ${VAR} hoặc ${VAR:default}.

    Supports both nested and flat YAML formats:

    Nested (preferred)::

        llm:
          gpt-4o:
            api_type: openai
            api_key: ${OPENAI_API_KEY}
          claude-haiku:
            api_type: anthropic

        embedding:
          bge-m3:
            api_type: tei
            base_url: ${TEI_URL:http://localhost:8080}

    Flat (legacy)::

        llm:gpt-4o:
          api_type: openai

    Both resolve to key "llm:gpt-4o".

    Environment variable syntax:
        ${VAR}          - Required, warning if not set
        ${VAR:default}  - Optional with default value
    """

    def __init__(self, file_path: Path | str):
        self._file_path = Path(file_path)
        self._file_path.parent.mkdir(parents=True, exist_ok=True)
        self._warn_on_unset_env_vars()

    def _warn_on_unset_env_vars(self) -> None:
        """Scan the YAML once at construction and warn for unset ``${VAR}``.

        Emits one ``ResourceHubWarning`` summarising every unset variable
        and which resource keys reference them. Failing to load (file
        missing, malformed YAML) is silent — that's not this scan's job.
        """
        if not self._file_path.exists():
            return
        try:
            data = self._load_file()
        except Exception:
            return  # malformed file — let load_one/load_all surface it
        findings = _scan_unset_env_vars(data)
        if not findings:
            return
        var_keys: Dict[str, List[str]] = {}
        for var, key_path in findings:
            top = key_path.split(".", 1)[0] if "." in key_path else key_path
            var_keys.setdefault(var, [])
            if top not in var_keys[var]:
                var_keys[var].append(top)
        lines = [
            f"resources.yaml at {self._file_path} references unset environment "
            f"variable(s); resources will fail at resolution unless set before then:"
        ]
        for var, keys in var_keys.items():
            lines.append(f"  - ${{{var}}} (used by: {', '.join(keys)})")
        warnings.warn("\n".join(lines), ResourceHubWarning, stacklevel=3)

    def _load_file(self) -> Dict[str, Any]:
        """Load and flatten YAML. Nested dicts become 'category:name' keys."""
        if not self._file_path.exists():
            return {}

        with open(self._file_path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}

        return flatten_resources(raw)

    def _save_file(self, data: Dict[str, Any]):
        """Ghi dữ liệu vào file YAML."""
        with open(self._file_path, "w", encoding="utf-8") as f:
            yaml.dump(data, f, default_flow_style=False, sort_keys=False)

    def load_one(self, key: str) -> Optional[Dict[str, Any]]:
        """Load one config by key.

        Env vars in ``${VAR}`` or ``${VAR:default}`` form are interpolated.
        Any required ``${VAR}`` references whose env var is unset raise.
        """
        data = self._load_file()
        if key not in data:
            return None
        # An entry with every field at its default is written `default: {}`
        # (or left blank) — present, and empty is its config, not "missing".
        config_data = data[key] if data[key] is not None else {}
        if not isinstance(config_data, dict):
            return None

        missing: List[Tuple[str, str]] = []
        resolved = _interpolate_env_vars(config_data, missing, path=key)
        if missing:
            _raise_missing_env_vars(missing, source=str(self._file_path))
        return resolved

    def load_all(self) -> Dict[str, Dict[str, Any]]:
        """Load all configs from the YAML file.

        Env vars in ``${VAR}`` or ``${VAR:default}`` form are interpolated.
        Any required ``${VAR}`` references whose env var is unset raise a
        single consolidated error listing all missing vars.
        """
        configs = {}

        try:
            data = self._load_file()
        except yaml.YAMLError as e:
            LOGGER.error("File YAML không hợp lệ: %s", e)
            return configs

        missing: List[Tuple[str, str]] = []
        for key, config_data in data.items():
            if not isinstance(config_data, dict):
                continue
            configs[key] = _interpolate_env_vars(config_data, missing, path=key)

        if missing:
            _raise_missing_env_vars(missing, source=str(self._file_path))

        return configs

    def save(self, key: str, config_dict: Dict[str, Any]) -> bool:
        """Lưu config vào file."""
        try:
            data = self._load_file()
            data[key] = config_dict
            self._save_file(data)
            LOGGER.debug("Đã lưu config: %s", key)
            return True
        except Exception as e:
            LOGGER.error("Không thể lưu config '%s': %s", key, e)
            return False

    def remove(self, key: str) -> bool:
        """Xóa config khỏi file."""
        try:
            data = self._load_file()
            if key in data:
                del data[key]
                self._save_file(data)
                LOGGER.debug("Đã xóa config: %s", key)
                return True
            return False
        except Exception as e:
            LOGGER.error("Không thể xóa config '%s': %s", key, e)
            return False

    def close(self):
        """Không làm gì cho file storage."""
        pass
