"""Plan and apply a typed edit to a project, addressed the way the UI sees it.

The UI knows a graph by its **manifest label** (``callbot.ahamove_hr``) and a
node by its short name. The editors in :mod:`pyedit` work on source text and
a ``@graph`` name. This module is the bridge, and it exists so the studio
never has to know where a graph lives on disk.

Nothing is written until :func:`apply_plan` is called. A plan carries the
unified diff, so the change can be shown before it happens — which is what
"code is the source of truth" has to mean in practice: the file changes only
after someone has seen exactly how.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from operonx.ir.manifest import Manifest, ManifestError
from operonx.ir.pyedit import (
    delete_op,
    insert_op_after,
    insert_op_between,
    rename_op,
    set_op_param,
    set_op_resource,
)

__all__ = [
    "EditPlan",
    "plan_edit",
    "apply_plan",
    "ACTIONS",
    "PlanError",
    "DECORATOR_KEYS",
    "plan_request",
    "run_request",
    "describe_op",
    "sha",
]


class PlanError(Exception):
    """The edit cannot be addressed to a file, or is not a known action."""


@dataclass(frozen=True)
class EditPlan:
    """A pending edit: what file, what it becomes, and how it differs."""

    file: Path
    graph: str
    action: str
    before: str
    after: str

    @property
    def changed(self) -> bool:
        return self.before != self.after

    @property
    def diff(self) -> str:
        """Unified diff, empty when the edit is a no-op."""
        if not self.changed:
            return ""
        return "".join(
            difflib.unified_diff(
                self.before.splitlines(keepends=True),
                self.after.splitlines(keepends=True),
                fromfile=str(self.file),
                tofile=str(self.file),
            )
        )


# The typed vocabulary. Anything outside it is an assistant diff, not a
# structural edit — a UI must not invent an action the tools cannot verify.
ACTIONS: Dict[str, Callable[..., str]] = {
    "rename": rename_op,
    "set_resource": set_op_resource,
    "set_param": set_op_param,
    "delete": delete_op,
    "insert_after": insert_op_after,
    "insert_between": insert_op_between,
}


def _module_file(manifest: Manifest, module: str) -> Path:
    """Locate a module's source file under the project's declared roots."""
    relative = Path(*module.split(".")).with_suffix(".py")
    for entry in manifest.src or (".",):
        candidate = (manifest.root / entry / relative).resolve()
        if candidate.exists():
            return candidate
    package = (manifest.root / relative.with_suffix("") / "__init__.py").resolve()
    if package.exists():
        return package
    raise PlanError(f"cannot locate source for module {module!r} under {list(manifest.src)}")


def plan_edit(manifest: Manifest, graph_label: str, action: str, **kwargs: Any) -> EditPlan:
    """Work out what an edit would do, without touching the file.

    Raises:
        PlanError: unknown action, or the graph cannot be located.
        PyEditError: the edit does not apply — the op is missing, a name
            collides, a resource is computed rather than literal.
    """
    if action not in ACTIONS:
        raise PlanError(f"unknown action {action!r}; known: {', '.join(sorted(ACTIONS))}")
    try:
        spec = manifest.graph(graph_label)
    except ManifestError as exc:
        raise PlanError(str(exc)) from exc

    module, attr = spec.entry.split(":")
    path = _module_file(manifest, module)
    before = path.read_text(encoding="utf-8")
    after = ACTIONS[action](before, attr, **kwargs)
    return EditPlan(file=path, graph=graph_label, action=action, before=before, after=after)


def apply_plan(plan: EditPlan, expected: Optional[str] = None) -> bool:
    """Write a plan to disk. Returns False when nothing changed.

    ``expected`` guards against the file having moved under us between
    planning and applying — the daemon reloads on every save, and a user
    editing in their editor at the same time is normal, not exotic.

    Raises:
        PlanError: the file changed since the plan was made.
    """
    if not plan.changed:
        return False
    current = plan.file.read_text(encoding="utf-8")
    baseline = expected if expected is not None else plan.before
    if current != baseline:
        raise PlanError(
            f"{plan.file} changed since this edit was planned; re-plan against "
            f"the current file rather than overwriting someone else's work"
        )
    plan.file.write_text(plan.after, encoding="utf-8")
    return True


# ── one edit, as JSON: what `operonx edit` reads and prints ──────────────

#: The ``@op(...)`` keywords a tool may set; any other is edited in the code.
DECORATOR_KEYS = frozenset({"show_keys", "bound", "transient"})


def sha(text: str) -> str:
    """The hash an edit names its file by (``base``): sha-256 of the UTF-8 text."""
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _scope(
    before: str, manifest: Manifest, graph_label: str, action: str, args: Dict[str, Any]
) -> Dict[str, int]:
    """The lines a typed edit may change: the op's own statement for a parameter
    or a resource, the graph's body for a structural edit."""
    import ast

    from operonx.ir.pyedit import _assignment_for, find_graph

    attr = manifest.graph(graph_label).entry.split(":")[1]
    node = body = find_graph(ast.parse(before), attr)
    op = args.get("op_name") or args.get("op")
    if action in ("set_param", "set_resource") and op:
        node = _assignment_for(body, str(op))
    return {"start": node.lineno, "end": node.end_lineno or node.lineno}


def _project_file(root: Path, rel: str) -> Path:
    path = (root / rel).resolve()
    if root.resolve() not in path.parents:
        raise PlanError(f"{rel!r} is not a file of the project")
    return path


def describe_op(manifest: Manifest, request: Dict[str, Any]) -> Dict[str, Any]:
    """What a tool may edit of one op, read from the source (nothing imported):
    its ``@op(...)`` keywords (``file`` and ``line`` of its definition, from the
    IR's ``source.defined_at``) and whether its ``resource=`` is a literal."""
    import ast

    from operonx.ir.pyedit import (
        PyEditError,
        _assignment_for,
        decorator_kwargs,
        find_graph,
        function_at,
    )

    out: Dict[str, Any] = {"decorator": None, "resource_literal": False}
    rel, line = request.get("file"), request.get("line")
    if rel and line:
        path = _project_file(manifest.root, str(rel))
        text = path.read_text(encoding="utf-8")
        try:
            func = function_at(text, int(line))
            kwargs = decorator_kwargs(text, func)
        except (PyEditError, SyntaxError):
            pass
        else:
            out["decorator"] = {
                "file": str(rel),
                "func": func,
                "base": sha(text),
                "kwargs": {
                    k: {**v, "editable": k in DECORATOR_KEYS and v["literal"]}
                    for k, v in kwargs.items()
                },
                "editable": sorted(DECORATOR_KEYS),
            }
    graph, op = request.get("graph"), request.get("op")
    if graph and op:
        try:
            module, attr = manifest.graph(str(graph)).entry.split(":")
            tree = ast.parse(_module_file(manifest, module).read_text(encoding="utf-8"))
            call = _assignment_for(find_graph(tree, attr), str(op)).value
            out["resource_literal"] = any(
                k.arg == "resource" and isinstance(k.value, ast.Constant)
                for k in getattr(call, "keywords", [])
            )
        except Exception:  # noqa: BLE001 — not repointable: shown, not edited
            out["resource_literal"] = False
    return out


def plan_request(manifest: Manifest, request: Dict[str, Any]) -> Tuple[EditPlan, Dict[str, int]]:
    """An edit as a tool sends it, planned: the plan and the lines it may change.

    ``{"action": "set_decorator", "file", "func", "key", "value"}`` sets one
    ``@op(...)`` keyword; any other action is one of :data:`ACTIONS`, addressed
    by ``graph`` (the manifest label) with that action's own arguments.

    Raises:
        PlanError: an unknown action, a graph or file that cannot be located.
        PyEditError: the edit does not apply to the source.
        TypeError: arguments the action does not take.
    """
    from operonx.ir.pyedit import decorator_span, set_decorator_kwarg

    action = str(request.get("action") or "")
    if action == "set_decorator":
        key = str(request.get("key") or "")
        if key not in DECORATOR_KEYS:
            raise PlanError(f"@op({key}=...) is not edited here; edit it in the code")
        path = _project_file(manifest.root, str(request.get("file") or ""))
        func = str(request.get("func") or "")
        before = path.read_text(encoding="utf-8")
        after = set_decorator_kwarg(before, func, key, request.get("value"))
        start, end = decorator_span(before, func)
        return (
            EditPlan(file=path, graph="", action=action, before=before, after=after),
            {"start": start, "end": end},
        )
    graph = request.get("graph")
    if not graph or not action:
        raise PlanError("graph and action are required")
    arguments = {k: v for k, v in request.items() if k not in {"graph", "action", "base"}}
    plan = plan_edit(manifest, str(graph), action, **arguments)
    return plan, _scope(plan.before, manifest, str(graph), action, arguments)


def _diff(plan: EditPlan, name: str) -> str:
    """The plan's unified diff, its files named relative to the project."""
    if not plan.changed:
        return ""
    return "".join(
        difflib.unified_diff(
            plan.before.splitlines(keepends=True),
            plan.after.splitlines(keepends=True),
            fromfile=f"a/{name}",
            tofile=f"b/{name}",
        )
    )


def run_request(root: Path, request: Dict[str, Any], apply: bool = False) -> Dict[str, Any]:
    """`operonx edit`: plan one edit; with *apply*, write it.

    The answer: ``file`` (relative to the project), ``changed``, ``diff``,
    ``base`` (the file's hash before), ``after`` (its text after), ``scope``
    (the 1-based lines the edit may change) and ``applied``. Writing needs the
    request's ``base`` to match the file as it is now, and the result to parse;
    otherwise it raises :class:`PlanError` and writes nothing.
    """
    import ast

    manifest = Manifest.load(root)
    if request.get("action") == "describe_op":
        return describe_op(manifest, request)
    plan, scope = plan_request(manifest, request)
    try:
        rel = plan.file.relative_to(manifest.root.resolve()).as_posix()
    except ValueError:
        rel = str(plan.file)
    out: Dict[str, Any] = {
        "file": rel,
        "graph": plan.graph,
        "action": plan.action,
        "changed": plan.changed,
        "diff": _diff(plan, rel),
        "base": sha(plan.before),
        "after": plan.after,
        "scope": scope,
        "applied": False,
    }
    if not apply or not plan.changed:
        return out
    base = request.get("base")
    if not base:
        raise PlanError("an edit is applied against the file it was previewed on: send its base")
    current = plan.file.read_text(encoding="utf-8")
    if sha(current) != base:
        raise PlanError(f"{rel} changed since this edit was previewed; preview it again")
    try:
        ast.parse(plan.after)
    except SyntaxError as exc:  # pragma: no cover - the editors splice valid Python
        raise PlanError(f"the result does not parse: {exc}") from exc
    plan.file.write_text(plan.after, encoding="utf-8", newline="")
    out["applied"] = True
    return out
