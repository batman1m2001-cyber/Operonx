"""``operonx blocks``: the kinds of block, from the registry (``operonx.core.kinds``).

    operonx blocks            one line per kind
    operonx blocks --json     every kind with its verbs, resource categories and
                              classes, each class with its ports, as JSON

A class's ports are its ``static_ports()``: the ports every instance has. A class
whose ports are set per instance (``FuncOp``, ``GraphOp``, ...), or that cannot be
imported here (its package is not installed), has ``"ports": null``.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Sequence

__all__ = ["main", "blocks", "ports_of"]

#: The version of the JSON's shape.
BLOCKS_VERSION = 1


def _type_name(t: Any) -> str:
    if isinstance(t, tuple):
        return " | ".join(_type_name(x) for x in t)
    if t is Any or t is None:
        return "any"
    return getattr(t, "__name__", None) or str(t)


def _port_list(params: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        {
            "name": name,
            "type": _type_name(p.type),
            "required": bool(p.required),
            "description": p.description or "",
        }
        for name, p in params.items()
    ]


def ports_of(cls: Optional[type]) -> Optional[Dict[str, List[Dict[str, Any]]]]:
    """A class's ``static_ports()`` as JSON; ``None`` when they are set per instance."""
    static = getattr(cls, "static_ports", None)
    ports = static() if static is not None else None
    if ports is None:
        return None
    return {"in": _port_list(ports["in"]), "out": _port_list(ports["out"])}


def blocks() -> Dict[str, Any]:
    """The registry as the JSON ``operonx blocks --json`` prints."""
    from operonx.core.kinds import KINDS, REMOVED_OP_TYPES, resolve_class

    kinds = []
    for kind in KINDS:
        classes = [
            {
                "name": c.name,
                "verbs": list(kind.class_verbs(c)),
                "ports": ports_of(resolve_class(c.name)),
            }
            for c in kind.classes
        ]
        kinds.append(
            {
                "name": kind.name,
                "tier": kind.tier,
                "verbs": list(kind.verbs),
                "description": kind.description,
                "resource_category": kind.resource_category,
                "category_1x": list(kind.category_1x),
                "built_on": list(kind.built_on),
                "status": kind.status,
                "classes": classes,
            }
        )
    return {"version": BLOCKS_VERSION, "kinds": kinds, "removed": list(REMOVED_OP_TYPES)}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="operonx blocks",
        description="The kinds of block: verbs, resource categories, classes and their ports.",
    )
    parser.add_argument("--json", action="store_true", help="the whole registry as JSON")
    args = parser.parse_args(argv)

    data = blocks()
    if args.json:
        sys.stdout.write(json.dumps(data, indent=2) + "\n")
        return 0
    for kind in data["kinds"]:
        verbs = ", ".join(kind["verbs"]) or "-"
        print(f"{kind['name']:<10} {kind['tier']:<10} {kind['status']:<8} {verbs}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
