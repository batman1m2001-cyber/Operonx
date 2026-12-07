"""``operonx edit``: a typed edit of a project's Python source, previewed as a diff.

    operonx edit [DIR] < edit.json            the edit's diff, as JSON; nothing written
    operonx edit [DIR] --apply < edit.json    write it, when the file is still the one previewed

The edit is one JSON object on stdin. A graph's op, addressed by the graph's
manifest label::

    {"action": "rename",         "graph": "chat.reply", "old": "draft", "new": "answer"}
    {"action": "set_param",      "graph": "chat.reply", "op_name": "draft", "param": "temperature", "value": 0.2}
    {"action": "set_resource",   "graph": "chat.reply", "op_name": "draft", "resource": "gpt-4o"}
    {"action": "delete",         "graph": "chat.reply", "name": "draft"}
    {"action": "insert_after",   "graph": "chat.reply", "after": "draft", "name": "check", "call": "..."}
    {"action": "insert_between", "graph": "chat.reply", "src": "a", "dst": "b", "name": "c", "call": "..."}

One keyword of an op function's ``@op(...)`` (``show_keys``, ``bound``, ``transient``)::

    {"action": "set_decorator", "file": "src/chat/ops.py", "func": "draft", "key": "transient", "value": true}

What a tool may edit of one op (reads only)::

    {"action": "describe_op", "graph": "chat.reply", "op": "draft", "file": "src/chat/ops.py", "line": 12}

The answer: ``file``, ``changed``, ``diff``, ``base`` (sha-256 of the file before),
``after`` (its text after), ``scope`` (the lines the edit may change, 1-based) and
``applied``. ``--apply`` needs the request's ``base`` to be the file's hash now
(the file previewed is the file written). On a refusal it prints
``{"error": "..."}`` and exits 1. Nothing is imported from the project.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

__all__ = ["main"]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="operonx edit",
        description="A typed edit of the project's Python source (JSON on stdin), previewed as a diff.",
    )
    parser.add_argument("path", nargs="?", default=".", help="the project (default: here)")
    parser.add_argument("--apply", action="store_true", help="write the edit")
    args = parser.parse_args(argv)

    from operonx.ir._stdout import reserved_stdout
    from operonx.ir.apply import PlanError, run_request
    from operonx.ir.manifest import ManifestError
    from operonx.ir.pyedit import PyEditError

    raw = sys.stdin.buffer.read().decode("utf-8")
    with reserved_stdout() as out:
        try:
            request = json.loads(raw)
            if not isinstance(request, dict):
                raise ValueError("the edit is one JSON object")
            answer, code = run_request(Path(args.path), request, apply=args.apply), 0
        except (PlanError, ManifestError, PyEditError, ValueError) as exc:
            answer, code = {"error": str(exc)}, 1
        except TypeError as exc:
            answer, code = {"error": f"bad arguments for {request.get('action')!r}: {exc}"}, 1
        except OSError as exc:
            answer, code = {"error": f"could not read or write the file: {exc}"}, 1
        out.write(json.dumps(answer, sort_keys=True) + "\n")
    return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
